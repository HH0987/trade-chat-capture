"""Lambda that upgrades the database to the latest migration. Invoked once per deploy
(see docs/deploy.md); the API's /ready reports 503 until the database is at head."""

from __future__ import annotations

import logging

from tradechat.logs import setup_logging
from tradechat.migrate import current_revision, head_revision, upgrade
from tradechat.store import TradeStore

setup_logging()
log = logging.getLogger("tradechat.migrate")


def handler(event, context):
    before = current_revision(TradeStore().engine)
    upgrade()
    after = head_revision()
    log.info("migrated %s -> %s", before, after)
    return {"before": before, "after": after}
