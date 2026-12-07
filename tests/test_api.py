import json
from pathlib import Path

from fastapi.testclient import TestClient

from api.app import app

ROOT = Path(__file__).resolve().parent.parent


def test_extract_baseline_and_auth(monkeypatch):
    client = TestClient(app)
    chat = json.loads((ROOT / "examples" / "chat.json").read_text())
    assert client.get("/health").json() == {"ok": True}

    r = client.post("/extract?engine=baseline", json=chat)
    assert r.status_code == 200
    body = r.json()
    assert body["engine"] == "baseline" and "ticket" in body and "flags" in body

    monkeypatch.setenv("API_TOKEN", "secret")
    assert client.post("/extract?engine=baseline", json=chat).status_code == 401
    assert client.post("/extract?engine=baseline", json=chat, headers={"x-api-token": "secret"}).status_code == 200
