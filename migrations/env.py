"""Alembic environment. Every table is registered on tradechat.store.meta."""

from alembic import context
from sqlalchemy import create_engine

import tradechat.documents  # noqa: F401  (registers tables)
import tradechat.jobs  # noqa: F401
import tradechat.physical.store  # noqa: F401
import tradechat.tagging  # noqa: F401
from tradechat.documents import EXPRESSION_INDEXES, PG_ONLY_INDEXES
from tradechat.settings import settings
from tradechat.store import meta

config = context.config


def _url() -> str:
    return config.attributes.get("url") or settings().db_url


def include_object(obj: object, name: str | None, type_: str, reflected: bool, compare_to: object) -> bool:
    """Leave out of drift checks the indexes Alembic can't compare (see tradechat/documents.py)."""
    if type_ != "index" or name not in PG_ONLY_INDEXES:
        return True
    dialect = context.get_bind().dialect.name if not context.is_offline_mode() else "postgresql"
    return dialect == "postgresql" and name not in EXPRESSION_INDEXES


def run_offline() -> None:
    context.configure(
        url=_url(), target_metadata=meta, literal_binds=True, render_as_batch=True, include_object=include_object
    )
    with context.begin_transaction():
        context.run_migrations()


def run_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        context.configure(
            connection=connection, target_metadata=meta, render_as_batch=True, include_object=include_object
        )
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = create_engine(_url())
    with engine.connect() as cx:
        context.configure(connection=cx, target_metadata=meta, render_as_batch=True, include_object=include_object)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_offline()
else:
    run_online()
