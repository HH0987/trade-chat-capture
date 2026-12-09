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
