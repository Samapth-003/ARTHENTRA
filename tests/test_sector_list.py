"""The sector list: complete, evidenced, and never placed or matched by a guess."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from arthanetra.catalogue import sectors
from arthanetra.catalogue.service import participants
from arthanetra.ingestion.sectors import NameIndex, import_results, place_companies
from arthanetra.metrics.compare import compare
from arthanetra.models import Entity, Membership, Observation, ReviewItem
from arthanetra.research.ask import ask

from .conftest import needs_private

ASKED = """\
Waste Management|Batteries|Packaging|Distributors|Paper|Real Estate Investment Trusts|Power|Apparel and Clothes
Plastic and Polymers|Chemicals|Metals & Mining|Healthcare|Banks|Bearings|Media & Entertainment|Gas Distribution|Oil
Insurance|Sugar|Hospitality|Logistics|Footwear|Tyre|Pharmaceuticals|E-Commerce/App based Aggregator|Ceramic Products
Telecom Equipment & Infra Services|Agriculture & Allied Industries|Financial Services|Cement|Railways|Retail Chains
Refractories|Electrical Equipment|Electronic Manufacturers|Professional Services|Textiles|Electrical Appliances
Auto Retail|Maritime Industries|Infrastructure|Rubber Products|Auto Manufacturers|Jewellery|Engineering|Telecom
Aviation|Building Materials|Water Distribution|Rating Agencies|Defence|Food & Beverages|Real Estate
Information Technology|Auto Ancillary|Paints|FMCG|Furniture|Education|Leather""".replace("\n", "|").split("|")


def test_every_requested_sector_exists_once():
    names = [s["name"] for s in sectors.config()["sectors"]]
    assert len(ASKED) == 60 and sorted(names) == sorted(ASKED)
    codes = [s["code"] for s in sectors.config()["sectors"]]
    assert len(set(codes)) == len(codes)


@needs_private
def test_every_sector_has_companies_and_figures(db):
    listed = sectors.overview(db)
    thin = [s["name"] for s in listed if s["companies"] < 3 or s["with_headline_figure"] < 2]
    assert len(listed) == 60 and thin == []


@needs_private
def test_verified_placement_always_names_a_fitting_exchange_industry(db):
    rows = db.scalars(select(Membership).where(Membership.node_code.startswith("sector.")))
    for m in rows:
        _, _, url = m.evidence.partition(" | ")
        if m.status == "verified":
            assert url.startswith("https://"), (m.entity_id, m.node_code)


@needs_private
def test_a_name_never_overrides_the_official_industry(db):
    metals = {p.entity.name: p for p in participants(db, "sector.metals_mining")}
    official = {p.entity.id for p in participants(db, "IN0103")}
    by_name = [p for p in metals.values() if "word in the registered name" in p.evidence and p.status == "verified"]
    assert all(p.entity.id in official for p in by_name)


@needs_private
def test_placing_twice_changes_nothing(db):
    count = lambda: db.scalar(select(func.count(Membership.id)))  # noqa: E731
    before = count()
    place_companies(db)
    assert count() == before


@needs_private
def test_press_names_resolve_to_the_right_company(db):
    index = NameIndex(db)
    assert index.find("Raymond") != index.find("Raymond Realty")
    assert index.find("Siemens") != index.find("Siemens Energy India")
    assert index.find("Tata Motors") != index.find("Tata Motors Passenger Vehicles")
    assert index.find("GIC Re") == index.find("General Insurance Corporation of India")
    assert index.find("Not A Real Company") is None


def result(**changes):
    base = dict(name="Fictional Alpha", revenue="200", growth="10", net_profit="-20", scope="consolidated")
    base |= dict(kind="revenue", source="Fictional Gazette", url="https://example.com/q", published_on="2026-11-01")
    return base | changes


def test_results_import_derives_margin_and_reviews_unknown_names(fictional):
    rows = [result(), result(name="Nobody"), result(name="Fictional Beta", kind="nii", net_profit="")]
    report = import_results(fictional, rows, date(2026, 9, 30))
    assert report["companies"] == 2 and len(report["errors"]) == 1
    found = {
        (o.entity_id, o.metric): o.value for o in fictional.scalars(select(Observation)) if o.quality == "secondary"
    }
    assert found[("alpha", "net_margin")] == Decimal(-10) and found[("beta", "net_interest_income")] == 200
    assert ("beta", "revenue") not in found and ("beta", "net_margin") not in found
    assert fictional.scalar(select(ReviewItem.id).where(ReviewItem.subject.contains("Nobody")))


def test_results_published_before_the_period_ended_are_refused(fictional):
    report = import_results(fictional, [result(published_on="2026-09-01")], date(2026, 9, 30))
    assert report["observations"] == 0 and report["errors"]


@needs_private
def test_growth_above_100_percent_is_shown_but_does_not_lead(db):
    table = compare(db, "sector.real_estate", "revenue_yoy")
    high = {r["name"] for r in table["rows"] if Decimal(r["value"]) > 100}
    assert high and not high & {x["name"] for x in table["leaders"]}
    assert any("above 100%" in c for c in table["caveats"])


@needs_private
@pytest.mark.parametrize(
    ("question", "code", "expected"),
    [
        ("Compare MRF and CEAT revenue", "sector.tyre", "8,660.19"),
        ("Largest cement companies by revenue", "sector.cement", "UltraTech"),
        ("Revenue of Bharti Airtel", "sector.telecom", "60,877.5"),
        ("Net profit of insurers", "sector.insurance", "12,114.8"),
    ],
)
def test_questions_reach_the_new_sectors(db, question, code, expected):
    answer = ask(db, question)
    assert (answer["status"], answer["industry"]) == ("answered", code) and expected in answer["answer"]


def test_public_sources_fill_oil_and_aviation(db):
    oil = {r["entity_id"]: r["value"] for r in compare(db, "sector.oil", "crude_processed")["rows"]}
    assert Decimal(oil["indian-oil"]) == 6500000 and len(oil) == 9
    air = compare(db, "sector.aviation")
    assert air["rows"][0]["entity_id"] == "indigo" and air["period"] == "Oct 2026"


def test_ebitda_question_never_gets_net_profit(db):
    assert ask(db, "EBITDA profit of cement companies")["status"] == "unverified"


def test_stock_questions_are_declined_in_new_sectors(db):
    assert ask(db, "Best tyre stocks to buy")["status"] == "declined"


def test_unnamed_refresh_leaves_the_exchange_alone(empty, monkeypatch):
    from arthanetra.ingestion import refresh as module

    called = []
    for name in list(module.ADAPTERS):
        monkeypatch.setitem(module.ADAPTERS, name, lambda *_, n=name: called.append(n) or {})
    module.refresh(empty, fetcher=object())
    assert "nse-issuers" not in called and "trai-tsd" in called


@needs_private
def test_exchange_lists_never_replace_a_curated_name(db):
    names = dict(db.execute(select(Entity.id, Entity.name)).all())
    assert names["bharti-airtel"] == "Bharti Airtel"
    assert not [n for n in names.values() if n.endswith("Ltd.")]


@needs_private
@pytest.mark.parametrize(
    ("question", "names"),
    [
        ("Compare Sun Pharma, Cipla and Dr Reddy's revenue", ["Sun Pharmaceutical", "Cipla", "Dr. Reddy's"]),
        ("Compare Sun Pharma, Cipla and Lupin revenue in 2025 and 2026", ["Sun Pharmaceutical", "Cipla", "Lupin"]),
        ("Pharma net profit of Zydus and Aurobindo", ["Zydus", "Aurobindo"]),
    ],
)
def test_everyday_pharma_names_are_understood(db, question, names):
    reply = ask(db, question)
    lines = [x for x in reply["answer"].splitlines() if x.startswith("- ")]
    assert reply["industry"] == "sector.pharma" and len(lines) == len(names)
    assert all(any(n in line for line in lines) for n in names)
    assert "not a participant" not in reply["answer"]
