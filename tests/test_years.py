"""Year against year uses published figures, or the growth a company reported. Never an estimate."""

from datetime import date
from decimal import Decimal

import pytest

from arthanetra.metrics.series import Point
from arthanetra.metrics.years import PUBLISHED, WORKED_OUT, _pair, compare_sectors, compare_years
from arthanetra.research.ask import ask

from .conftest import needs_private

THEN, NOW = date(2025, 9, 30), date(2026, 9, 30)


def point(day, value, document=1, scope="consolidated"):
    fields = {n: None for n in Point.__dataclass_fields__}
    return Point(**fields | dict(period_end=day, value=Decimal(value), document_id=document, scope=scope))


def test_two_published_figures_from_one_document_come_first():
    then, now, rate = _pair({THEN: point(THEN, 90), NOW: point(NOW, 110)}, {NOW: point(NOW, 10)}, THEN, NOW)
    assert (then.value, then.how, now.value, rate) == (90, PUBLISHED, 110, None)


def test_the_earlier_figure_follows_from_the_reported_growth():
    then, _, rate = _pair({NOW: point(NOW, 110)}, {NOW: point(NOW, 10)}, THEN, NOW)
    assert (then.value, then.how, rate) == (100, WORKED_OUT, 10)


@pytest.mark.parametrize("growth", [point(NOW, 10, document=2), point(NOW, 10, scope="standalone"), point(NOW, -100)])
def test_growth_from_elsewhere_is_not_used(growth):
    then, now, _ = _pair({NOW: point(NOW, 110)}, {NOW: growth}, THEN, NOW)
    assert then is None and now.value == 110


def test_growth_over_one_year_never_fills_an_older_year():
    then, _, _ = _pair({NOW: point(NOW, 110)}, {NOW: point(NOW, 10)}, date(2024, 9, 30), NOW)
    assert then is None


def test_telecom_years_match_the_published_reports(db):
    found = compare_years(db, "telecom.mobile_access", "wireless_mobile_incl_m2m", month=11, earlier=2025, later=2026)
    rows = {r["entity_id"]: r for r in found["rows"]}
    jio = next(r for r in rows.values() if "Jio" in r["name"])
    airtel = next(r for r in rows.values() if "Airtel" in r["name"])
    assert (jio["earlier"], jio["later"], jio["percent"]) == ("486089648", "516230402", "6.20")
    # Airtel's count began to include machine connections in between.
    assert airtel["percent"] is None and "changed in December 2025" in airtel["note"]
    assert found["total"]["companies"] == len(found["rows"]) - 1


def test_a_wrong_choice_of_years_is_refused(db):
    with pytest.raises(ValueError):
        compare_years(db, "ports.major", earlier=2026, later=2025)


def test_a_measure_with_one_year_says_so(db):
    found = compare_years(db, "telecom.mobile_access", "mobile_subscribers")
    assert found["rows"] == [] and "Only one year" in found["notes"][0]


def test_annual_revenue_is_not_shown_as_a_quarter(db):
    from arthanetra.metrics.compare import compare

    periods = {r["period"] for r in compare(db, "health.diagnostics", "revenue", view="latest")["rows"]}
    assert not any(p.startswith("Q4") for p in periods)


@needs_private
def test_worked_out_figures_match_separately_published_ones(db):
    """Revenue for July to September 2025 as the companies published it at the time."""
    published = {"Tata Consultancy Services": 65799, "Adani Enterprises": Decimal("21248.51")}
    rows = {
        r["name"]: r
        for code in ("sector.information_technology", "sector.distributors")
        for r in compare_years(db, code, "revenue")["rows"]
    }
    for name, value in published.items():
        row = next(r for n, r in rows.items() if n.startswith(name))
        assert abs(Decimal(row["earlier"]) / value - 1) < Decimal("0.005"), row


@needs_private
def test_every_sector_can_be_compared_and_unusual_changes_stay_out(db):
    found = compare_sectors(db)
    assert len(found["rows"]) == 60 and (found["earlier"], found["later"]) == (2025, 2026)
    chemicals = compare_years(db, "sector.chemicals", "revenue")
    glycols = next(r for r in chemicals["rows"] if "India Glycols" in r["name"])
    assert "Unusually large" in glycols["note"]
    assert chemicals["total"]["left_out"] >= 1


def test_a_measure_that_few_companies_have_never_opens_the_page(db):
    from arthanetra.metrics.years import choices

    assert next(iter(choices(db, "telecom.mobile_access"))) == "wireless_mobile_incl_m2m"
    for code in ("sector.information_technology", "sector.pharma"):
        assert next(iter(choices(db, code))) == "revenue"


def test_ask_compares_two_years(db):
    reply = ask(db, "Compare Jio and Vi subscribers in November 2024 and 2025")
    assert reply["status"] == "answered" and "461,231,766" in reply["answer"] and "486,089,648" in reply["answer"]
    assert "not both on file" in ask(db, "Compare Jio subscribers in 2010 and 2025")["answer"]
