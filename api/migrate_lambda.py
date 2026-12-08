"""Lambda that upgrades the database to the latest migration.

Invoked once per deploy (see docs/deploy.md); the API's /ready reports 503 until the database is at head.
"""

from __future__ import annotations

import logging
from typing import Any

from tradechat.logs import setup_logging
from tradechat.migrate import current_revision, head_revision, upgrade
from tradechat.store import TradeStore

setup_logging()
log = logging.getLogger("tradechat.migrate")


def handler(event: dict[str, Any], context: object) -> dict[str, str | None]:
    """Upgrade the database to the latest migration and report the before/after revision."""
    before = current_revision(TradeStore().engine)
    upgrade()
    after = head_revision()
    log.info("migrated %s -> %s", before, after)
    return {"before": before, "after": after}
