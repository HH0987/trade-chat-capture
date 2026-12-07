"""Alembic environment. Every table is registered on tradechat.store.meta."""

from alembic import context
from sqlalchemy import create_engine

import tradechat.jobs  # noqa: F401  (registers tables)
import tradechat.physical.store  # noqa: F401
from tradechat.settings import settings
from tradechat.store import meta

config = context.config


def _url() -> str:
    return config.attributes.get("url") or settings().db_url


def run_offline() -> None:
    context.configure(url=_url(), target_metadata=meta, literal_binds=True, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        context.configure(connection=connection, target_metadata=meta, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = create_engine(_url())
    with engine.connect() as cx:
        context.configure(connection=cx, target_metadata=meta, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_offline()
else:
    run_online()
