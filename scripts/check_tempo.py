"""Send one real request and its job to Grafana Tempo, then read the trace back.

Run with OTEL_EXPORTER_OTLP_ENDPOINT pointing at Tempo's OTLP port and TEMPO_URL at its API:

    export OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318 TEMPO_URL=http://localhost:3200
    python scripts/check_tempo.py

Exits non-zero unless the trace has the API request, the job, and database spans, all in one trace.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
WAIT_S = 60
EXPECTED = ("POST /v1/jobs/futures-extract", "job futures_extract", "document.embed")


def span_names(trace: dict) -> list[str]:
    """Every span name in a Tempo trace response (OTLP JSON)."""
    batches = trace.get("batches") or trace.get("resourceSpans") or trace.get("trace", {}).get("resourceSpans", [])
    names = []
    for b in batches:
        for scope in b.get("scopeSpans") or b.get("instrumentationLibrarySpans") or []:
            names += [s["name"] for s in scope.get("spans", [])]
    return names


def main() -> None:
    """Make the request, flush the spans, and poll Tempo until the trace is complete."""
    secret = "s" * 40
    os.environ.update(
        TRADECHAT_AUTH_MODE="hs256",
        TRADECHAT_JWT_SECRET=secret,
        TRADECHAT_JOB_MODE="inline",
        TRADECHAT_EMBED_MODEL="hash",
        TRADECHAT_TAG_ENGINE="keywords",
        OTEL_SERVICE_NAME="tradechat-ci",
    )
    from fastapi.testclient import TestClient

    import api.app as appmod
    from scripts.mint_token import mint
    from tradechat import telemetry
    from tradechat.migrate import upgrade
    from tradechat.store import TradeStore

    url = f"sqlite:///{tempfile.mkdtemp()}/ci.db"
    upgrade(url)
    store = TradeStore(url)
    appmod.app.dependency_overrides[appmod.get_store] = lambda: store
    chat = json.loads((ROOT / "examples" / "chat.json").read_text())
    r = TestClient(appmod.app).post(
        "/v1/jobs/futures-extract",
        json={"chat": chat, "engine": "baseline"},
        headers={"Authorization": f"Bearer {mint('ci', ['trader'], None, secret=secret)}"},
    )
    trace_id = r.headers["x-trace-id"]
    telemetry.flush()
    print(f"request {r.status_code}, trace {trace_id}")

    tempo = os.environ["TEMPO_URL"].rstrip("/")
    names: list[str] = []
    deadline = time.time() + WAIT_S
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{tempo}/api/traces/{trace_id}") as resp:
                names = span_names(json.load(resp))
        except Exception as e:  # noqa: BLE001  not ingested yet
            print("waiting:", str(e)[:80])
        if all(any(n.startswith(x) for n in names) for x in EXPECTED):
            break
        time.sleep(2)
    print(f"Tempo returned {len(names)} spans: {sorted(set(names))}")
    missing = [x for x in EXPECTED if not any(n.startswith(x) for n in names)]
    has_sql = any(n.split()[0] in ("SELECT", "INSERT", "UPDATE", "connect") for n in names)
    if missing or not has_sql:
        sys.exit(f"trace incomplete: missing {missing}, sql spans: {has_sql}")
    print("OK: API request, job, embedding and SQL spans are one trace in Tempo")


if __name__ == "__main__":
    main()
