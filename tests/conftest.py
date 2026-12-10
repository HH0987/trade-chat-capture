import os

import pytest

# Tests never call a paid or rate-limited embedding API.
os.environ.setdefault("TRADECHAT_EMBED_MODEL", "hash")
os.environ.setdefault("TRADECHAT_TAG_ENGINE", "keywords")


def db_urls():
    urls = ["sqlite"]
    if os.environ.get("TRADECHAT_TEST_PG"):
        urls.append(os.environ["TRADECHAT_TEST_PG"])
    return urls


@pytest.fixture(params=db_urls())
def db_url(request, tmp_path):
    """Each test runs on SQLite, and on Postgres too when TRADECHAT_TEST_PG is set."""
    if request.param == "sqlite":
        return f"sqlite:///{tmp_path}/book.db"
    return request.param


API_SECRET = "s" * 40  # tests/test_api.py signs its tokens with the same


@pytest.fixture
def client(monkeypatch, tmp_path):
    """The API on a freshly migrated SQLite database, with signed-token auth and inline jobs."""
    from fastapi.testclient import TestClient

    import api.app as appmod
    from tradechat.migrate import upgrade
    from tradechat.store import TradeStore

    monkeypatch.setenv("TRADECHAT_AUTH_MODE", "hs256")
    monkeypatch.setenv("TRADECHAT_JWT_SECRET", API_SECRET)
    monkeypatch.setenv("TRADECHAT_JOB_MODE", "inline")
    url = f"sqlite:///{tmp_path}/api.db"
    upgrade(url)  # the real migration, not create_all
    store = TradeStore(url)
    appmod.app.dependency_overrides[appmod.get_store] = lambda: store
    yield TestClient(appmod.app)
    appmod.app.dependency_overrides.clear()
