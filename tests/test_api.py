import json
from pathlib import Path

from fastapi.testclient import TestClient

import api.app as appmod
from tradechat.store import TradeStore

ROOT = Path(__file__).resolve().parent.parent


def test_extract_store_review_flow(monkeypatch, tmp_path):
    store = TradeStore(f"sqlite:///{tmp_path}/book.db")
    store.reset()
    monkeypatch.setattr(appmod, "_store", store)
    client = TestClient(appmod.app)
    chat = json.loads((ROOT / "examples" / "chat.json").read_text())
    assert client.get("/health").json() == {"ok": True}

    body = client.post("/extract?engine=baseline&store=true", json=chat).json()
    tid = body["trade_id"]
    assert tid and body["needs_review"]  # baseline misses the price, so it is flagged
    assert [t["trade_id"] for t in client.get("/trades?state=inferred").json()] == [tid]

    assert client.post(f"/trades/{tid}/reject", json={"user": chat["our_trader"], "version": 1}).status_code == 403
    assert client.post(f"/trades/{tid}/confirm", json={"user": "harry", "version": 7}).status_code == 409
    r = client.post(f"/trades/{tid}/reject", json={"user": "harry", "version": 1, "reason": "price missing"})
    assert r.status_code == 200 and [e["event_type"] for e in r.json()["history"]] == ["CAPTURED", "REJECTED"]
    assert client.post(f"/trades/{tid}/confirm", json={"user": "harry", "version": 2}).status_code == 409
    assert client.post("/trades/nope/confirm", json={"user": "harry", "version": 1}).status_code == 404
    assert "matched" in client.get("/reconcile").json()

    monkeypatch.setenv("API_TOKEN", "secret")
    assert client.get("/trades").status_code == 401
    assert client.get("/trades", headers={"x-api-token": "secret"}).status_code == 200


def test_physical_endpoint_recap_engine():
    import json as _j
    client = TestClient(appmod.app)
    row = next(_j.loads(l) for l in open(ROOT / "data" / "physical_test.jsonl") if '"recap_mismatch"' in l)
    body = client.post("/extract/physical?engine=recap", json=row["thread"]).json()
    assert body["deal"]["status"] == "agreed" and body["auto_book"] is False
