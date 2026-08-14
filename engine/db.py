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
    metadata.create_all(engine())


def is_postgres() -> bool:
    return url().startswith("postgresql")
