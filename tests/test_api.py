"""API end to end: real migrations, signed tokens, jobs processed in-process, review workflow."""

import json
import time
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

import api.app as appmod
from scripts.mint_token import mint
from tradechat.migrate import upgrade
from tradechat.store import TradeStore

ROOT = Path(__file__).resolve().parent.parent
SECRET = "s" * 40
CHAT = json.loads((ROOT / "examples" / "chat.json").read_text())
PHYS = next(
    json.loads(line) for line in open(ROOT / "data" / "physical_test.jsonl") if '"scenario": "recap_mismatch"' in line
)


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("TRADECHAT_AUTH_MODE", "hs256")
    monkeypatch.setenv("TRADECHAT_JWT_SECRET", SECRET)
    monkeypatch.setenv("TRADECHAT_JOB_MODE", "inline")
    url = f"sqlite:///{tmp_path}/api.db"
    upgrade(url)  # the real migration, not create_all
    store = TradeStore(url)
    appmod.app.dependency_overrides[appmod.get_store] = lambda: store
    yield TestClient(appmod.app)
    appmod.app.dependency_overrides.clear()


def auth(sub, roles, handle=None):
    return {"Authorization": f"Bearer {mint(sub, roles, handle, secret=SECRET)}"}


TRADER = auth("jane", ["trader"])
MO = auth("alice", ["middle_office"], "alice")
VIEWER = auth("vic", ["viewer"])


def test_auth_required_and_roles(client):
    assert client.get("/v1/trades").status_code == 401
    assert client.get("/v1/trades", headers={"Authorization": "Bearer nonsense"}).status_code == 401
    expired = jwt.encode({"sub": "x", "aud": "trade-chat-capture", "exp": int(time.time()) - 5}, SECRET, "HS256")
    assert client.get("/v1/trades", headers={"Authorization": f"Bearer {expired}"}).status_code == 401
    wrong_key = jwt.encode({"sub": "x", "aud": "trade-chat-capture", "exp": int(time.time()) + 60}, "k" * 40, "HS256")
    assert client.get("/v1/trades", headers={"Authorization": f"Bearer {wrong_key}"}).status_code == 401
    assert client.get("/v1/trades", headers=VIEWER).status_code == 200
    r = client.post("/v1/jobs/futures-extract", json={"chat": CHAT, "engine": "baseline"}, headers=VIEWER)
    assert r.status_code == 403


def test_futures_job_is_async_idempotent_and_reviewed(client):
    r = client.post("/v1/jobs/futures-extract", json={"chat": CHAT, "engine": "baseline"}, headers=TRADER)
    assert r.status_code == 202 and r.json()["created"] is True
    job_id = r.json()["job"]["job_id"]
    again = client.post("/v1/jobs/futures-extract", json={"chat": CHAT, "engine": "baseline"}, headers=TRADER)
    assert again.status_code == 200 and again.json()["job"]["job_id"] == job_id and again.json()["created"] is False

    job = client.get(f"/v1/jobs/{job_id}", headers=VIEWER).json()
    assert job["status"] == "succeeded" and job["attempts"] == 1
    tid = job["result"]["trade_id"]
    assert job["result"]["needs_review"]  # the baseline misses the price, so it's flagged

    # The trader on the chat can't approve it, even with the middle_office role.
    self_approve = auth("jfox-sso", ["middle_office"], CHAT["our_trader"])
    assert client.post(f"/v1/trades/{tid}/confirm", json={"version": 1}, headers=self_approve).status_code == 403
    assert client.post(f"/v1/trades/{tid}/confirm", json={"version": 1}, headers=TRADER).status_code == 403
    assert client.post(f"/v1/trades/{tid}/confirm", json={"version": 9}, headers=MO).status_code == 409
    r = client.post(f"/v1/trades/{tid}/reject", json={"version": 1, "reason": "price missing"}, headers=MO)
    assert r.status_code == 200
    events = [(e["event_type"], e["actor"]) for e in r.json()["history"]]
    assert events == [("CAPTURED", "baseline"), ("REJECTED", "alice")]
    assert client.post(f"/v1/trades/{tid}/confirm", json={"version": 2}, headers=MO).status_code == 409
    assert client.post("/v1/trades/nope/confirm", json={"version": 1}, headers=MO).status_code == 404


def test_physical_job_stored_and_flagged(client):
    r = client.post("/v1/jobs/physical-extract", json={"thread": PHYS["thread"], "engine": "recap"}, headers=TRADER)
    job = client.get(f"/v1/jobs/{r.json()['job']['job_id']}", headers=VIEWER).json()
    assert job["status"] == "succeeded"
    deal_id = job["result"]["deal_id"]
    deal = client.get(f"/v1/physical-deals/{deal_id}", headers=VIEWER).json()
    assert deal["state"] == "inferred" and deal["auto_book_eligible"] is False
    r = client.post(f"/v1/physical-deals/{deal_id}/confirm", json={"version": 1}, headers=MO)
    assert r.status_code == 200 and r.json()["history"][-1]["event_type"] == "CONFIRMED"
    assert [d["deal_id"] for d in client.get("/v1/physical-deals?state=confirmed", headers=VIEWER).json()] == [deal_id]


def test_failed_job_is_recorded_not_lost(client, monkeypatch):
    from tradechat import worker

    async def boom(store, payload):
        raise RuntimeError("model unavailable")

    monkeypatch.setitem(worker.HANDLERS, "futures_extract", boom)
    chat = {**CHAT, "chat_id": "c-fail"}
    r = client.post("/v1/jobs/futures-extract", json={"chat": chat, "engine": "agent"}, headers=TRADER)
    job = client.get(f"/v1/jobs/{r.json()['job']['job_id']}", headers=VIEWER).json()
    assert job["status"] == "failed" and job["attempts"] == 3 and "model unavailable" in job["error"]


def test_limits_and_request_id(client):
    big = {**CHAT, "messages": CHAT["messages"] * 200}
    r = client.post("/v1/jobs/futures-extract", json={"chat": big, "engine": "baseline"}, headers=TRADER)
    assert r.status_code == 413
    r = client.get("/health", headers={"x-request-id": "abc-123"})
    assert r.headers["x-request-id"] == "abc-123"


def test_ready_checks_migrations_and_model(client, monkeypatch):
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    r = client.get("/ready")
    assert r.status_code == 503 and r.json()["detail"]["migrations"] == "ok"
    monkeypatch.setenv("GOOGLE_API_KEY", "x")
    assert client.get("/ready").json()["ok"] is True


def test_prod_settings_refuse_unsafe_config(monkeypatch):
    from pydantic import ValidationError

    from tradechat.settings import Settings

    monkeypatch.setenv("TRADECHAT_ENV", "prod")
    monkeypatch.setenv("TRADECHAT_DB_URL", "postgresql+psycopg://u@h/db")
    for mode, secret in (("none", ""), ("hs256", "short")):
        monkeypatch.setenv("TRADECHAT_AUTH_MODE", mode)
        monkeypatch.setenv("TRADECHAT_JWT_SECRET", secret)
        with pytest.raises(ValidationError):
            Settings()
    monkeypatch.setenv("TRADECHAT_AUTH_MODE", "hs256")
    monkeypatch.setenv("TRADECHAT_JWT_SECRET", SECRET)
    monkeypatch.setenv("TRADECHAT_DB_URL", "sqlite:///x.db")
    with pytest.raises(ValidationError):
        Settings()


def test_bad_refdata_fails_fast(monkeypatch, tmp_path):
    from tradechat import refdata_loader

    src = refdata_loader.PACKAGED
    for f in src.glob("*.json"):
        (tmp_path / f.name).write_text(f.read_text())
    cp = json.loads((tmp_path / "counterparties.json").read_text())
    cp["trader_directory"]["ghost"] = "NOPE"
    (tmp_path / "counterparties.json").write_text(json.dumps(cp))
    monkeypatch.setenv("TRADECHAT_REFDATA_DIR", str(tmp_path))
    refdata_loader.counterparties.cache_clear()
    try:
        with pytest.raises(RuntimeError, match="unknown counterparty codes"):
            refdata_loader.counterparties()
    finally:
        refdata_loader.counterparties.cache_clear()


def test_documents_search_and_review_page(client, monkeypatch):
    job = client.post("/v1/jobs/futures-extract", json={"chat": CHAT, "engine": "baseline"}, headers=TRADER).json()
    tid = client.get(f"/v1/jobs/{job['job']['job_id']}", headers=VIEWER).json()["result"]["trade_id"]
    client.post("/v1/jobs/physical-extract", json={"thread": PHYS["thread"], "engine": "recap"}, headers=TRADER)

    # The chat is kept as received and linked to what was booked from it.
    trade = client.get(f"/v1/trades/{tid}", headers=VIEWER).json()
    doc = client.get(f"/v1/documents/{trade['chat_id']}", headers=VIEWER).json()
    assert doc["messages"] == CHAT["messages"] and doc["booked"]["id"] == tid
    assert client.get("/v1/documents/nope", headers=VIEWER).status_code == 404
    assert client.get("/v1/trades/nope", headers=VIEWER).status_code == 404

    # Both documents were indexed by the worker, so search finds them.
    r = client.get("/v1/search", params={"q": CHAT["messages"][0]["text"], "kind": "futures_chat"}, headers=VIEWER)
    assert r.status_code == 200 and r.json()["results"][0]["doc_id"] == CHAT["chat_id"]
    r = client.get("/v1/search", params={"q": "recap", "kind": "physical_thread"}, headers=VIEWER)
    assert r.json()["results"][0]["doc_id"] == PHYS["thread"]["thread_id"]
    assert client.get("/v1/search", params={"q": "x"}, headers=VIEWER).status_code == 422
    assert client.get("/v1/search", params={"q": "cargo"}).status_code == 401

    assert client.get("/v1/flags", headers=VIEWER).json()["RECAP_MISMATCH"].startswith("The recap")
    assert client.get("/v1/me", headers=MO).json() == {
        "sub": "alice",
        "roles": ["middle_office"],
        "chat_handle": "alice",
    }

    # The page itself is public (it holds no data) and locked down by its security headers.
    page = client.get("/review/")
    assert page.status_code == 200 and "Trade review" in page.text
    assert "script-src 'self'" in page.headers["content-security-policy"]
    assert page.headers["x-frame-options"] == "DENY"
    assert client.get("/review/app.js").status_code == 200
    assert client.get("/review", follow_redirects=False).status_code == 307


def test_search_unavailable_is_503_and_indexing_failure_does_not_fail_the_job(client, monkeypatch):
    from tradechat import documents

    def broken(*a, **k):
        raise RuntimeError("model 'google_genai:gemini-embedding-001' needs one of GOOGLE_API_KEY set")

    monkeypatch.setattr(documents.DocumentStore, "index", broken)
    monkeypatch.setattr(documents, "make_embedder", lambda *a: (_ for _ in ()).throw(broken()))
    r = client.post("/v1/jobs/futures-extract", json={"chat": CHAT, "engine": "baseline"}, headers=TRADER)
    job = client.get(f"/v1/jobs/{r.json()['job']['job_id']}", headers=VIEWER).json()
    assert job["status"] == "succeeded"
    assert client.get("/v1/search", params={"q": "brent"}, headers=VIEWER).status_code == 503
    assert client.get("/v1/search", params={"q": "brent", "mode": "words"}, headers=VIEWER).status_code == 200


def test_threads_are_tagged_on_arrival_and_listed_completely(client):
    client.post("/v1/jobs/physical-extract", json={"thread": PHYS["thread"], "engine": "recap"}, headers=TRADER)
    doc = client.get(f"/v1/documents/{PHYS['thread']['thread_id']}", headers=VIEWER).json()
    assert isinstance(doc["topics"], dict)  # checked by the (offline, in tests) tagger

    topics = client.get("/v1/topics", headers=VIEWER).json()
    assert topics["coverage"] == {"conversations": 1, "checked": 1, "complete": True}
    assert {t["topic"] for t in topics["topics"]} >= {"credit_approval", "no_deal", "demurrage"}
    some = next(iter(doc["topics"]), "freight")
    listing = client.get(f"/v1/topics/{some}", headers=VIEWER).json()
    assert listing["coverage"]["complete"] and listing["count"] == (1 if doc["topics"] else 0)
    assert client.get("/v1/topics/weather", headers=VIEWER).status_code == 404


def test_daily_report_download_is_middle_office_only(client):
    client.post("/v1/jobs/futures-extract", json={"chat": CHAT, "engine": "baseline"}, headers=TRADER)
    r = client.get("/v1/reports/daily.xlsx", headers=MO)
    assert r.status_code == 200 and r.content[:2] == b"PK"  # an .xlsx is a zip file
    assert r.headers["content-disposition"].startswith('attachment; filename="book_')
    assert client.get("/v1/reports/daily.xlsx", headers=TRADER).status_code == 403
