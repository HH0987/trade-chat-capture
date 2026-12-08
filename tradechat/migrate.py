"""Database migrations (Alembic). Production schema changes go through here, never create_all.

TRADECHAT_DB_URL=postgresql+psycopg://... python -m tradechat.migrate          # upgrade to head
python -m tradechat.migrate --check                                             # exit 1 if behind
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Engine

ROOT = Path(__file__).resolve().parent.parent


def _config(url: str | None = None) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    if url:
        cfg.attributes["url"] = url
    return cfg


def head_revision() -> str | None:
    return ScriptDirectory.from_config(_config()).get_current_head()


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as cx:
        return MigrationContext.configure(cx).get_current_revision()


def upgrade(url: str | None = None) -> None:
    command.upgrade(_config(url), "head")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    if a.check:
        from tradechat.store import TradeStore

        cur, head = current_revision(TradeStore().engine), head_revision()
        print(f"current {cur}, head {head}")
        sys.exit(0 if cur == head else 1)
    upgrade()
    print("database at", head_revision())
