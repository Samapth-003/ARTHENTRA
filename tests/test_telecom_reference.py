"""The published TRAI November 2026 figures, checked against what the application computes."""

from datetime import date
from decimal import Decimal

from arthanetra.catalogue.service import resolve
from arthanetra.metrics.compare import compare

MOBILE = "telecom.mobile_access"
FOUR = ["reliance-jio", "bharti-airtel", "vodafone-idea", "bsnl"]
NOVEMBER = date(2026, 11, 30)
PUBLISHED = {  # share, net additions, growth
    "reliance-jio": ("41.97", 1844001, "0.38"),
    "bharti-airtel": ("35.07", 1051345, "0.26"),
    "vodafone-idea": ("15.20", 231848, "0.13"),
    "bsnl": ("7.75", 222665, "0.25"),
    "mtnl": ("0.01", -3347, "-2.30"),
}


def by_id(table):
    return {r["entity_id"]: r for r in table["rows"]}


def test_every_published_figure(db):
    rows = by_id(compare(db, MOBILE, period=NOVEMBER))
    assert set(rows) == set(PUBLISHED)
    for entity_id, (share, net, growth) in PUBLISHED.items():
        row = rows[entity_id]
        assert row["share_of_total"] == share
        assert Decimal(row["previous"]["absolute"]) == net
        assert row["previous"]["percent"] == growth


def test_group_totals_and_denominators(db):
    everyone, four = compare(db, MOBILE, period=NOVEMBER), compare(db, MOBILE, peers=FOUR, period=NOVEMBER)
    assert everyone["totals"]["selected_net_change"] == "3346512"
    assert four["totals"]["selected_net_change"] == "3349859"
    assert by_id(four)["reliance-jio"]["share_of_total"] == "41.97"
    assert four["totals"]["denominator"] == everyone["totals"]["denominator"] == "1160460029"
    selected = sum(Decimal(r["share_of_selected"]) for r in four["rows"])
    assert abs(selected - 100) <= Decimal("0.02")
    assert "share_of_selected" not in everyone["rows"][0]


def test_vi_added_more_but_bsnl_grew_faster(db):
    table = compare(db, MOBILE, peers=["vodafone-idea", "bsnl"], period=NOVEMBER)
    leaders = {x["kind"]: x["entity_id"] for x in table["leaders"]}
    assert leaders["largest_gain"] == "vodafone-idea"
    assert leaders["fastest"] == "bsnl"
    assert "smaller base" in table["explanations"][0]


def test_cutoff_day_before_release_hides_the_report(db):
    before = compare(db, MOBILE, as_of=date(2026, 12, 23))
    assert before["rows"] == [] and before["leaders"] == []
    assert len(compare(db, MOBILE, as_of=date(2026, 12, 24))["rows"]) == 5


def test_latest_view_names_no_leader(db):
    assert compare(db, MOBILE, view="latest")["leaders"] == []


def test_mobile_never_mixes_with_other_connections(db):
    mobile, combined = compare(db, MOBILE), compare(db, MOBILE, "wireless_mobile_incl_m2m")
    m2m = by_id(compare(db, MOBILE, "m2m_subscribers"))
    for entity_id in FOUR:
        assert Decimal(by_id(mobile)[entity_id]["value"]) + Decimal(m2m[entity_id]["value"]) == Decimal(
            by_id(combined)[entity_id]["value"]
        )


def test_airtel_change_across_the_definition_break_is_withheld(db):
    airtel = by_id(compare(db, MOBILE, "wireless_mobile_incl_m2m", period=date(2025, 12, 31)))["bharti-airtel"]
    assert "definition changed" in airtel["previous"]["note"] and "absolute" not in airtel["previous"]


def test_tower_companies_are_not_operators(db):
    assert not {"indus-towers"} & set(by_id(compare(db, MOBILE)))


def test_arpu_has_no_leader(db):
    table = compare(db, MOBILE, "arpu")
    assert table["rows"] and table["leaders"] == []


def test_source_is_the_printed_report(db):
    source = compare(db, MOBILE, period=NOVEMBER)["rows"][0]["source"]
    assert source["published_on"] == "2026-12-24" and source["released_at_ist"] == "24 Dec 2026 23:59 IST"
    assert "trai.gov.in" in source["url"] and "page" in source["locator"]


def test_aliases_need_their_sector(db):
    assert resolve(db, "Geo", "telecom").entity_id == "reliance-jio"
    assert resolve(db, "BSENL", "telecom").entity_id == "bsnl"
    assert resolve(db, "Geo", "banking").status == "not_found"
    unclear = resolve(db, "Reliance", "telecom")
    assert unclear.status == "ambiguous" and "Which one" in unclear.question
