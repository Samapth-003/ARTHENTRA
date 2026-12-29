"""What must keep working later: new quarters, new versions, long-running refreshes, busy ports."""

import shutil
import socket
import subprocess
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from arthanetra import cli
from arthanetra.db import session_scope
from arthanetra.ingestion import corrections, loader, refresh
from arthanetra.metrics.compare import compare
from arthanetra.metrics.years import _start, compare_sectors, compare_years
from arthanetra.models import Observation
from arthanetra.settings import ROOT

from .conftest import needs_private


@needs_private
def test_the_first_company_of_a_new_quarter_does_not_empty_the_pages(db):
    for metric in ("revenue", "revenue_yoy"):
        old = db.scalar(
            select(Observation).where(
                Observation.metric == metric,
                Observation.entity_id == "sun-pharma",
                Observation.period_end == date(2026, 9, 30),
            )
        )
        copy = {c.name: getattr(old, c.name) for c in Observation.__table__.columns if c.name != "id"}
        db.add(Observation(**copy | {"period_end": date(2026, 12, 31)}))
    db.flush()
    years = compare_years(db, "sector.pharma")
    assert years["month"] == 9 and len(years["rows"]) > 70
    # The new quarter can still be chosen.
    assert len(compare_years(db, "sector.pharma", month=12)["rows"]) == 1
    assert compare_sectors(db)["period"] == "July to September"
    assert len(compare(db, "sector.pharma")["rows"]) > 70


def test_the_newest_pair_opens_once_half_the_companies_have_it():
    assert _start({9: {2025: 80, 2026: 80}, 12: {2025: 39, 2026: 39}}) == (9, 2026)
    assert _start({9: {2025: 80, 2026: 80}, 12: {2025: 40, 2026: 40}}) == (12, 2026)
    assert _start({9: {2025: 80, 2026: 80, 2027: 1}}) == (9, 2026)


def test_a_new_version_updates_the_data_and_keeps_corrections(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'old.db'}")
    monkeypatch.setattr(refresh, "issue_all", lambda session: 0)
    cli.setup()
    with session_scope() as session:
        before = session.scalar(select(func.count(Observation.id)))
        corrections.correct(
            session,
            entity_id="bsnl",
            metric="mobile_subscribers",
            period_end=date(2026, 11, 30),
            value=Decimal(90000000),
            reason="test",
            evidence_url="https://example.org/evidence",
        )
    cli.setup()
    assert "Database ready" in capsys.readouterr().out
    monkeypatch.setattr(loader, "bundled_version", lambda: "newer")
    cli.setup()
    assert "Updating to the data of this version" in capsys.readouterr().out
    with session_scope() as session:
        assert session.scalar(select(func.count(Observation.id))) == before + 1
        rows = {r["entity_id"]: r["value"] for r in compare(session, "telecom.mobile_access")["rows"]}
        assert Decimal(rows["bsnl"]) == 90000000


def test_a_busy_port_is_explained(capsys):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        assert cli.serve("127.0.0.1", port, port) == 1
    assert "already in use" in capsys.readouterr().err


def test_a_failed_round_does_not_end_a_repeating_refresh(monkeypatch):
    calls = []

    def once(only):
        calls.append(only)
        raise RuntimeError("the database is locked")

    def sleep(seconds):
        if len(calls) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(cli, "setup", lambda *_: None)
    monkeypatch.setattr(cli, "_refresh_once", once)
    monkeypatch.setattr(cli.time, "sleep", sleep)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["refresh", "--every-hours", "1"])
    assert len(calls) == 2
    with pytest.raises(RuntimeError):
        cli.main(["refresh"])


def test_powershell_passes_the_start_word_whole():
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if not shell:
        pytest.skip("PowerShell is not installed")
    script = (ROOT / "run.ps1").read_text(encoding="utf-8")
    line = next(x for x in script.splitlines() if x.startswith("[string[]]$command"))
    shown = subprocess.run(  # noqa: S603
        [shell, "-NoProfile", "-Command", f"{line}; $command -join '|'"], capture_output=True, text=True, check=True
    )
    assert shown.stdout.strip() == "serve"
