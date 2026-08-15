"""Alembic environment.

The URL is not read from alembic.ini -- it comes from engine.db.url(), so
migrations always target the same database the engine does (including the
postgresql:// -> postgresql+psycopg:// rewrite the Northflank addon needs).
"""

from __future__ import annotations

from sqlalchemy import create_engine

from alembic import context
from engine.db import url
from engine.schema import metadata

target_metadata = metadata


def run_migrations_offline() -> None:
    context.configure(
        url=url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine = create_engine(url(), future=True)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            # SQLite cannot ALTER most things in place; batch mode rewrites the
            # table instead. No-op on Postgres.
            render_as_batch=connection.dialect.name == "sqlite",
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
