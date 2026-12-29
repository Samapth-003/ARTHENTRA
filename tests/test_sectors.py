"""Rules that keep each sector's comparison like for like."""

from decimal import Decimal

import pytest

from arthanetra.catalogue import overview
from arthanetra.catalogue.service import participants, quote_policy
from arthanetra.metrics.compare import compare, composite, eligible
from arthanetra.metrics.registry import get_registry

from .conftest import needs_private

RESEARCH = [
    "telecom.mobile_access",
    "banking.psu",
    "food.packaged",
    "health.hospitals",
    "realty.developers",
    "ports.major",
]


def ids(session, code):
    return {p.entity.id for p in participants(session, code)}


def test_psu_banks_come_from_the_rbi_and_exclude_private_ones(db):
    public, private = ids(db, "banking.psu"), ids(db, "banking.private")
    assert len(public) == 12 and len(private) == 21 and not public & private
    assert all(p.entity.ownership == "government" for p in participants(db, "banking.psu"))
    assert "hdfc-bank" in private


def test_hospitals_exclude_drug_makers(db):
    hospitals, pharma = ids(db, "health.hospitals"), ids(db, "health.pharma")
    assert hospitals and pharma and not hospitals & pharma


def test_docks_and_terminals_are_not_added_to_their_port(db):
    table = compare(db, "ports.major")
    rows = {r["entity_id"]: Decimal(r["value"]) for r in table["rows"]}
    assert len(rows) == 12 and not {"kolkata-dock", "haldia-dock", "gti-jnpa"} & set(rows)
    docks = (
        compare(db, "ports.terminals", "cargo_total")
        if "cargo_total" in get_registry().profile("generic").metrics
        else None
    )
    assert docks is None or table["totals"]["denominator"] == str(sum(rows.values()))


def test_port_total_matches_the_two_kolkata_docks(db):
    from arthanetra.metrics.series import points

    data = points(db, "cargo_total")
    period = max(data["kolkata-dock"])
    kolkata = next(e for e in data if "mookerjee" in e or e.startswith("smp"))
    assert data["kolkata-dock"][period].value + data["haldia-dock"][period].value == data[kolkata][period].value


def test_reits_and_developers_are_separate(db):
    assert not ids(db, "realty.developers") & ids(db, "realty.reits")


def test_subsidiary_never_gets_its_parents_price(db):
    policy = quote_policy(db, "reliance-jio")
    assert policy["label"] == "No direct listed quote" and "price" not in policy


def test_bank_composite_needs_complete_peers(db):
    assert composite(db, "banking.psu")["status"] == "suppressed"
    three = composite(db, "banking.psu", peers=["state-bank-of-india", "bank-of-maharashtra", "indian-overseas-bank"])
    assert three["status"] == "ok" and three["sensitivity"]["weight_sets"] == 81
    assert all(0 <= Decimal(s["score"]) <= 100 for s in three["scores"])


@pytest.mark.parametrize("code", RESEARCH)
def test_priority_sector_has_participants_and_figures(db, code):
    assert compare(db, code)["rows"]


def test_every_industry_opens_even_without_data(db):
    for item in overview.tree(db):
        table = compare(db, item["code"])
        assert table["period"] or table["caveats"]
        assert "Unknown" in overview.coverage(db, item["code"])["total_in_india"]


def test_no_leader_when_too_few_report_a_change(db):
    table = compare(db, "realty.developers")
    assert {x["kind"] for x in table["leaders"]} == {"largest"}
    assert any("only 2 of 12" in c for c in table["caveats"])


def test_exclusions_carry_a_reason(db):
    _, left = eligible(db, get_registry().profile("telecom_mobile"), "telecom.mobile_access")
    assert left and all(x["reason"] for x in left)


@needs_private
def test_exchange_list_is_loaded_whole(db):
    everything = overview.listed(db)
    assert everything["companies"] > 5800 and 700 < everything["with_sector"] < everything["companies"]
    banks = overview.listed(db, "bank of baroda")["rows"]
    assert {(r["entity_id"], r["sector"]) for r in banks} == {("bank-of-baroda", "Financial Services")}
    symbols = {r["symbol"]: r["entity_id"] for r in everything["rows"]}
    assert symbols["DHANBANK"] == "dhanalakshmi-bank" and symbols["MEDANTA"] == "medanta"
    assert overview.listed(db, sector="Healthcare", board="main")["rows"]
