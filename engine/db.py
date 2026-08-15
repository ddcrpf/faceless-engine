"""Database access. No ORM, no session magic -- Core only.

DATABASE_URL=sqlite:///local.db          local dev / tests
DATABASE_URL=postgresql+psycopg://...    prod (Supabase)
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import Connection

from engine.schema import metadata

_engine: Engine | None = None


def url() -> str:
    u = os.environ.get("DATABASE_URL", "sqlite:///local.db")
    # Northflank addon credentials use postgresql://, psycopg3 needs postgresql+psycopg://
    if u.startswith("postgresql://"):
        u = u.replace("postgresql://", "postgresql+psycopg://", 1)
    return u


def engine() -> Engine:
    global _engine
    if _engine is None:
        u = url()
        kw: dict = {"future": True}
        if u.startswith("postgresql"):
            kw |= {"pool_pre_ping": True, "pool_size": 3, "max_overflow": 2}
        _engine = create_engine(u, **kw)
    return _engine


def reset_engine() -> None:
    """Test hook."""
    global _engine
    if _engine is not None:
        _engine.dispose()
    _engine = None


@contextmanager
def tx() -> Iterator[Connection]:
    """One transaction. Commits on clean exit, rolls back on exception."""
    with engine().begin() as conn:
        yield conn


def create_all() -> None:
    """Create tables directly from the metadata.

    Local dev and tests only. Production schema is owned by Alembic -- see
    `alembic/versions/`. create_all() is create-if-not-exists, so it silently
    does nothing about a column that needs adding; calling it in prod hides
    missing migrations instead of surfacing them.
    """
    metadata.create_all(engine())


class SchemaNotReady(RuntimeError):
    pass


def assert_schema_ready() -> None:
    """Fail loudly at boot if migrations have not been applied.

    Without this the first missing table surfaces hours later as a worker
    exception on one video, which reads as a bug in that video.
    """
    from sqlalchemy import inspect

    present = set(inspect(engine()).get_table_names())
    missing = sorted(set(metadata.tables) - present)
    if missing:
        raise SchemaNotReady(
            f"database at {url()} is missing {len(missing)} table(s): "
            f"{', '.join(missing[:5])}{'...' if len(missing) > 5 else ''}. "
            "Run `alembic upgrade head` (new database) or `alembic stamp head` "
            "(existing database already at this schema)."
        )


def is_postgres() -> bool:
    return url().startswith("postgresql")
