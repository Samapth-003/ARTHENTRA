"""Engine, sessions and the audit helper."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from .models import AuditEntry, Base
from .settings import get_settings
from .timeutil import UTC


def utcnow() -> datetime:
    return datetime.now(tz=UTC).replace(tzinfo=None)


def get_engine(url: str | None = None) -> Engine:
    return _engine(url or get_settings().database_url)


@lru_cache(maxsize=8)
def _engine(url: str) -> Engine:
    kwargs: dict = {}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        if ":///" in url and ":memory:" not in url:
            Path(url.split(":///", 1)[1]).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _pragmas(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA journal_mode=WAL")

    return engine


def create_schema(engine: Engine | None = None) -> None:
    """For tests and the portable demo. Shared databases use ``alembic upgrade head``."""
    Base.metadata.create_all(engine or get_engine())


@contextmanager
def session_scope(engine: Engine | None = None) -> Iterator[Session]:
    session = sessionmaker(engine or get_engine(), expire_on_commit=False)()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def audit(session: Session, actor: str, action: str, subject: str, **detail) -> None:
    session.add(AuditEntry(at=utcnow(), actor=actor, action=action, subject=subject[:300], detail=detail))
