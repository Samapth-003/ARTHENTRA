"""One shared read-only database holds the real snapshot. Tests that write get an empty one."""

import os
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

os.environ["ARTHANETRA_ADMIN_TOKEN"] = "test-token-0123456789"
os.environ["ARTHANETRA_REQUEST_GAP"] = "0"

PRIVATE = Path(__file__).resolve().parents[1] / "data/private/exchange/NSE_main.csv"
needs_private = pytest.mark.skipif(not PRIVATE.exists(), reason="data/private is not published, see docs/STATUS.md")


@pytest.fixture(scope="session", autouse=True)
def _database(tmp_path_factory):
    os.environ["DATABASE_URL"] = f"sqlite:///{tmp_path_factory.mktemp('db') / 'snapshot.db'}"
    yield


@pytest.fixture(scope="session")
def snapshot(_database):
    from arthanetra.cli import migrate
    from arthanetra.db import get_engine, session_scope
    from arthanetra.ingestion.loader import load_snapshot

    migrate()
    with session_scope() as session:
        assert load_snapshot(session)["errors"] == []
    return get_engine()


@pytest.fixture
def db(snapshot):
    """The real snapshot. Anything a test writes is rolled back."""
    connection = snapshot.connect()
    outer = connection.begin()
    session = Session(connection, expire_on_commit=False, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    outer.rollback()
    connection.close()


@pytest.fixture
def empty(tmp_path):
    """An empty database for fictional data."""
    from sqlalchemy import create_engine

    from arthanetra.db import create_schema

    engine = create_engine(f"sqlite:///{tmp_path / 'empty.db'}")
    create_schema(engine)
    session = Session(engine, expire_on_commit=False)
    yield session
    session.close()
    engine.dispose()


def pack(**tables):
    """Fill the columns a test leaves out."""
    from arthanetra.ingestion.importer import TABLES

    return {name: [{c: str(row.get(c, "")) for c in TABLES[name]} for row in rows] for name, rows in tables.items()}


@pytest.fixture
def fictional(empty):
    """Three invented widget makers. Never part of the shipped data."""
    from arthanetra.ingestion.importer import PackImporter

    def observation(entity, value, period="2026-09-30", scope="consolidated", published="2026-11-01", metric="revenue"):
        return dict(
            entity_id=entity,
            metric=metric,
            scope=scope,
            geography="All India",
            frequency="quarterly",
            period_end=period,
            value=value,
            unit="inr_crore",
            source_name="Fictional Gazette",
            source_kind="user",
            doc_title=f"Fictional {entity} {period}",
            url=f"https://example.com/{entity}/{period}/{metric}",
            published_on=published,
        )

    tables = pack(
        industries=[
            dict(
                code="widgets.makers",
                name="Widget makers",
                level="peer_group",
                scheme="research",
                version="test",
                profile="generic",
            )
        ],
        entities=[
            dict(
                id=i,
                name=f"Fictional {i.title()}",
                entity_type="company",
                ownership=o,
                geography="India",
                status="active",
                node_code="widgets.makers",
                membership_status="verified",
                evidence="invented",
                evidence_url="https://example.com/list",
            )
            for i, o in (("alpha", "private"), ("beta", "government"), ("gamma", "cooperative"))
        ],
        observations=[
            observation("alpha", 100),
            observation("alpha", 80, "2026-06-30", published="2026-08-01"),
            observation("beta", 60),
            observation("beta", 40, "2026-06-30", published="2026-08-01"),
            observation("gamma", 30),
        ],
    )
    report = PackImporter(empty, "test").run(tables)
    assert report.errors == []
    empty.commit()
    empty.make_observation = observation
    return empty
