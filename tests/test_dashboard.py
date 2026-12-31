"""Every dashboard page renders for a sector with data and one without."""

import pytest
from streamlit.testing.v1 import AppTest

from arthanetra.settings import ROOT

from .conftest import PRIVATE

PAGES = [
    "overview",
    "new",
    "about",
    "compare",
    "company",
    "listed",
    "developments",
    "forecast",
    "ask",
    "coverage",
    "brief",
    "admin",
]
SCRIPT = """
import runpy, streamlit as st
st.navigation = lambda pages, **k: type("Nav", (), {{"run": lambda self: None}})()
ns = runpy.run_path({path!r})
with ns["session_scope"]() as session:
    ns["page_{page}"](session, ns["sidebar"](session))
"""


def run(page):
    at = AppTest.from_string(SCRIPT.format(path=str(ROOT / "src/arthanetra/ui/app.py"), page=page), default_timeout=90)
    return at.run()


@pytest.mark.parametrize("page", PAGES)
def test_page_renders(snapshot, page):
    at = run(page)
    assert not at.exception, at.exception
    assert at.title


@pytest.mark.parametrize(
    "sector",
    ["Banks", "Food & Beverages", "Real Estate Investment Trusts", "Maritime Industries", "Oil", "Aviation"],
)
def test_other_sectors(snapshot, sector):
    at = run("overview")
    at.sidebar.selectbox[0].select(sector).run()
    assert not at.exception, at.exception


def test_sector_menu_offers_detailed_groups(snapshot):
    at = run("overview")
    assert len(at.sidebar.selectbox[0].options) >= (60 if PRIVATE.exists() else 12)
    at.sidebar.selectbox[0].select("Maritime Industries").run()
    at.sidebar.selectbox[1].select("ports.major").run()
    assert not at.exception and at.title[0].value == "Major ports"


def test_past_date_hides_the_november_report(snapshot):
    at = run("overview")
    at.sidebar.toggle[0].set_value(True).run()
    assert not at.exception and any("No mobile subscriptions figure" in i.value for i in at.info)


def test_official_industry_without_companies(snapshot):
    at = run("overview")
    at.sidebar.radio[0].set_value("Official industry list").run()
    assert not at.exception, at.exception


def test_chat_answers_and_declines(snapshot):
    at = run("ask")
    at.chat_input[0].set_value("Compare Jio and Vi subscribers").run()
    at.chat_input[0].set_value("Which stock should I buy?").run()
    text = " ".join(m.value for m in at.markdown)
    assert "487,039,424" in text and "does not give share-price targets" in text


def test_company_search_understands_a_misspelling(snapshot):
    at = run("company")
    at.text_input[0].set_value("BSENL").run()
    assert not at.exception and "Bharat Sanchar Nigam Limited" in [h.value for h in at.header]


def test_banking_opens_on_public_sector_banks(snapshot):
    at = run("overview")
    at.sidebar.selectbox[0].select("Banks").run()
    assert at.title[0].value == "Public sector banks"


@pytest.mark.parametrize("sector", ["Telecom", "Maritime Industries", "Banks"])
def test_year_to_year_offers_years_and_a_table(snapshot, sector):
    at = run("compare")
    at.sidebar.selectbox[0].select(sector).run()
    if sector == "Maritime Industries":
        at.sidebar.selectbox[1].select("ports.major").run()
    at.segmented_control[0].set_value("Year to year").run()
    assert not at.exception, at.exception
    labels = [s.label for s in at.main.selectbox]
    assert {"Measure", "Period", "From year", "To year"} <= set(labels)
    assert at.dataframe


def test_all_sectors_side_by_side(snapshot):
    at = run("compare")
    at.segmented_control[0].set_value("All sectors").run()
    assert not at.exception, at.exception
    assert at.dataframe or at.info


def test_example_questions_fit_the_sector(snapshot):
    at = run("ask")
    at.sidebar.selectbox[0].select("Banks").run()
    labels = [b.label for b in at.main.button]
    assert labels and all("bank" in x.lower() for x in labels), labels
    at.main.button[0].click().run()
    assert not at.exception and "[1]" in " ".join(m.value for m in at.markdown)


def test_a_public_site_offers_no_way_to_save(snapshot, monkeypatch):
    at = run("overview")
    at.sidebar.selectbox[2].select("Choose my own").run()
    assert "Name" in [t.label for t in at.sidebar.text_input]
    monkeypatch.setenv("ARTHANETRA_PUBLIC", "1")
    at.run()
    assert not at.exception and "Name" not in [t.label for t in at.sidebar.text_input]


def test_no_page_leads_to_github(db):
    """Neither the host's source-code button nor a source link of our own."""
    from arthanetra.catalogue.overview import sources
    from arthanetra.settings import ROOT

    page = (ROOT / "src/arthanetra/ui/app.py").read_text(encoding="utf-8")
    assert "[data-testid=stToolbarActions]" in page and "github.com" not in page
    assert not [s["name"] for s in sources(db) if "github" in (s["url"] or "")]


def test_whats_new_and_about_show_only_what_is_on_file(db):
    from datetime import date

    from arthanetra.research import about, developments

    found = developments.whats_new(db, 7, date(2026, 12, 24))
    assert [d["day"] for d in found["days"]] == sorted((d["day"] for d in found["days"]), reverse=True)
    assert found["days"][0]["day"] == "2026-12-24"
    (report,) = found["days"][0]["releases"]
    assert "November, 2026" in report["title"] and "Reliance Jio Infocomm" in report["companies"]
    before = developments.whats_new(db, 7, date(2026, 12, 23))
    assert before["to"] == "2026-12-23" and before["days"][0]["day"] < "2026-12-24"
    banks = developments.whats_new(db, 7, date(2026, 12, 24), "banking.psu")
    assert not any(d["releases"] for d in banks["days"]) and banks["newest"]

    facts = about.facts(db)
    assert facts["counts"]["Figures"] > 30_000
    measures = {(f["Measure"], f["Ahead"]): f["Companies or ports"] for f in facts["forecasts"]}
    assert measures[("Cargo handled", "1 month")] == 12
    assert measures[("Mobile plus M2M subscriptions", "3 months")] == 4  # MTNL has only this one


def test_source_text_cannot_act_as_formatting():
    from arthanetra.ui.text import plain

    assert plain("[x](http://bad) <b>$1$") == r"\[x\](http\://bad) \<b\>\$1\$"
