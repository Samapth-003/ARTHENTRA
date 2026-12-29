"""Migrations match the models, on SQLite and, when an address is given, on PostgreSQL."""

import os
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from arthanetra.models import Base


def migrate(url, monkeypatch):
    from alembic import command
    from alembic.config import Config

    from arthanetra.settings import ROOT

    monkeypatch.setenv("DATABASE_URL", url)
    command.upgrade(Config(ROOT / "alembic.ini"), "head")
    command.check(Config(ROOT / "alembic.ini"))


def test_migration_matches_models(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'm.db'}"
    migrate(url, monkeypatch)
    assert set(Base.metadata.tables) <= set(inspect(create_engine(url)).get_table_names())


@pytest.mark.postgres
@pytest.mark.skipif(not os.environ.get("TEST_POSTGRES_URL"), reason="TEST_POSTGRES_URL is not set")
def test_postgres_gives_the_same_answers(monkeypatch):
    from arthanetra.ingestion.loader import load_snapshot
    from arthanetra.metrics.compare import compare

    url = os.environ["TEST_POSTGRES_URL"]
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    migrate(url, monkeypatch)
    with Session(engine) as session:
        assert load_snapshot(session)["errors"] == []
        table = compare(session, "telecom.mobile_access")
        assert table["totals"]["selected_net_change"] == "3346512"
        assert table["rows"][0]["value"] == "487039424"
        assert Decimal(compare(session, "health.hospitals")["rows"][0]["value"]) == 77
