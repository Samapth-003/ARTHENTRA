"""The bundled data is sound. The daily job on GitHub runs this before it saves anything new."""

import csv
from collections import Counter
from datetime import date, datetime

import pytest
from sqlalchemy import select

from arthanetra.forecasting import saved, service
from arthanetra.forecasting.backtest import Result
from arthanetra.ingestion import filings, news
from arthanetra.metrics.compare import compare
from arthanetra.metrics.series import points
from arthanetra.models import Entity, Event, Observation
from arthanetra.settings import ROOT
from arthanetra.timeutil import add_months

EXTRACTED = ROOT / "data/extracted"


def rows(name):
    with (EXTRACTED / name).open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


@pytest.mark.parametrize("name", ["trai", "trai_agr", "ports"])
def test_every_figure_has_its_document(name):
    documents = rows(f"{name}_documents.csv")
    known = {d["url"] for d in documents}
    assert len(known) == len(documents)
    cells = rows(f"{name}_cells.csv")
    assert {c["url"] for c in cells} <= known  # some old releases repeat others and add no figure
    assert all(date.fromisoformat(d["period_end"]) <= date.today() for d in documents)


def test_operator_revenue_matches_across_reports(db):
    """Later reports repeat a quarter. A large difference would mean a misread table."""
    seen = {}
    for row in rows("trai_agr_cells.csv"):
        seen.setdefault((row["entity_id"], row["period_end"]), []).append(float(row["value"]))
    changed = [k for k, v in seen.items() if max(v) > 1.1 * min(v)]
    assert len(changed) <= len(seen) * 0.05, changed
    assert len(points(db, "access_agr", ["bharti-airtel"])["bharti-airtel"]) >= 40


def test_company_results(db):
    found = db.execute(
        select(Observation.entity_id, Observation.metric, Observation.period_end)
        .where(Observation.metric == "revenue", Observation.frequency == "quarterly")
        .distinct()
    ).all()
    assert len({f.entity_id for f in found}) >= 80
    table = compare(db, "sector.information_technology")["rows"]
    assert any("tata consultancy" in r["name"].lower() for r in table)


def test_companies_are_not_duplicated(db):
    names = Counter(n.lower().replace(" limited", "").strip(" .") for n in db.scalars(select(Entity.name)))
    listed = {c["company_name"].lower().replace(" limited", "").strip(" .") for c in rows("filings/companies.csv")}
    assert [n for n in listed if names[n] > 1] == []


def test_statements_and_headlines_are_linked(db):
    for row in rows("filings/statements.csv"):
        assert row["url"].startswith("https://") and int(row["page"]) > 0 and len(row["quote"]) > 30
    headlines = rows("news.csv")
    assert news.merge(headlines, [], date.today()) == headlines or not headlines
    assert db.scalar(select(Event.id).where(Event.url.like("http://%"))) is None


def test_forecasts_still_hold(db):
    for code, metric in (
        ("telecom.mobile_access", None),
        ("telecom.mobile_access", "access_agr"),
        ("ports.major", None),
    ):
        study = service.study(db, code, metric=metric)
        assert study["status"] == "ok"
        assert any(c["forecasts"] for c in study["companies"])


def test_saved_checks_equal_a_fresh_run(tmp_path, monkeypatch):
    start = date(2019, 12, 31)
    vintages = {
        e: {add_months(start, m): [(datetime(2020 + m // 12, m % 12 + 1, 28, 9), 100.0 + m * k)] for m in range(40)}
        for e, k in (("a", 1), ("b", 2))
    }
    monkeypatch.setattr(saved, "shipped_dir", lambda: tmp_path / "none")
    monkeypatch.setattr(saved, "local_dir", lambda: tmp_path)
    settings = ({}, "monthly", (1,), 12, False)
    first = saved.rolling_origin(vintages, *settings, wanted=("smoothing",))
    assert first and isinstance(first[0], Result)
    (file,) = tmp_path.glob("*.gz")
    monkeypatch.setattr(saved.backtest, "rolling_origin", lambda *a, **k: pytest.fail("not read from the file"))
    assert saved.rolling_origin(vintages, *settings, wanted=("smoothing",)) == first
    file.write_bytes(b"damaged")
    monkeypatch.undo()
    monkeypatch.setattr(saved, "shipped_dir", lambda: tmp_path / "none")
    monkeypatch.setattr(saved, "local_dir", lambda: tmp_path)
    assert saved.rolling_origin(vintages, *settings, wanted=("smoothing",)) == first
    vintages["a"][add_months(start, 39)][0] = (datetime(2023, 4, 28, 9), 999.0)
    assert saved.rolling_origin(vintages, *settings, wanted=("smoothing",)) != first  # new data, new checks


def test_shipped_checks_belong_to_this_data(db, monkeypatch):
    """If this fails, run: python -m arthanetra save-checks"""
    monkeypatch.setattr(saved, "local_dir", lambda: ROOT / "data/no-such-folder")
    monkeypatch.setattr(saved.backtest, "rolling_origin", lambda *a, **k: pytest.fail("data/validation is out of date"))
    for code, metric in (("telecom.mobile_access", "access_agr"), ("ports.major", None)):
        assert service.evaluate(db, code, metric=metric)["status"] == "ok"


def test_filing_quarters_from_totals():
    """A missing quarter follows from the half-year, and is labelled as worked out."""
    report = {
        "key": "r1", "symbol": "ABC", "filing_type": "results", "period_end": "2026-09-30", "published_at": "",
    }  # fmt: skip
    assert "derived" in {
        r["basis"] for company in filings.convert(
            {n: rows(f"filings/{n}.csv") for n in ("reports", "figures", "companies", "profiles")}
        ).values() for r in company
    }  # fmt: skip
    assert filings.convert({"reports": [report], "figures": [], "companies": [], "profiles": []}) == {}
