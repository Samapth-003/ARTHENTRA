"""The daily collection adds only what is new, and never leaves half a release behind."""

import json
import shutil
from datetime import date
from decimal import Decimal

import pytest

from arthanetra.ingestion import collect, news, trai_finance
from arthanetra.ingestion.fetch import FetchError
from arthanetra.settings import ROOT


def article(title, url="https://example.in/a", day="20261228T101500Z"):
    return {"title": title, "url": url, "domain": "example.in", "seendate": day}


NAMES = {"SUNPHARMA": "Sun Pharma", "CIPLA": "Cipla"}


def test_headlines_name_one_company_and_are_not_share_tips():
    text = json.dumps(
        {
            "articles": [
                article("Sun Pharma wins approval for a new plant in Gujarat"),
                article("Sun Pharma and Cipla agree on a joint venture"),
                article("Sun Pharma shares: should you buy now ahead of results"),
                article("Cipla opens a research centre in Hyderabad", "http://example.in/b"),
                article("Cipla opens a research centre in Hyderabad", "https://example.in/c", "bad"),
            ]
        }
    )
    assert [r["title"] for r in news.read(text, NAMES)] == ["Sun Pharma wins approval for a new plant in Gujarat"]


def test_headlines_are_merged_without_repeats():
    today = date(2026, 12, 29)
    base = dict(symbol="CIPLA", site="x", published_on="2026-12-28")
    same = "Cipla opens a large research centre in Hyderabad"
    new = [
        {**base, "title": same, "url": "https://a.in/1"},
        {**base, "title": f"{same} today", "url": "https://b.in/2"},
    ]
    old = [{**base, "title": "An old story about a factory", "url": "https://c.in/3", "published_on": "2026-08-01"}]
    assert len(news.merge(old, new, today)) == 1
    many = [{**base, "title": f"plant{i} order{i} city{i}", "url": f"https://a.in/{i}"} for i in range(10)]
    assert len(news.merge([], many, today)) == news.PER_COMPANY


def test_operator_revenue_must_match_the_printed_change():
    end = date(2026, 9, 30)
    good = trai_finance._read_row("100.00 110.00 121.00 10.00% 21.00%", end)
    assert good[0][:2] == (end, Decimal("121.00"))
    assert good[2][0] == date(2025, 9, 30)
    assert trai_finance._read_row("100.00 110.00 171.00 10.00% 21.00%", end) is None


def test_a_failed_source_changes_nothing(tmp_path, monkeypatch):
    folder = tmp_path / "extracted"
    shutil.copytree(ROOT / "data/extracted", folder)
    before = {p: p.read_bytes() for p in folder.rglob("*.csv")}

    def broken(folder, fetcher, today):
        (folder / "trai_cells.csv").write_text("half")
        raise ValueError("the page changed")

    monkeypatch.setattr(collect, "SOURCES", {"bad": broken, "good": lambda *a: 3})
    assert collect.collect(date(2026, 12, 29), object(), folder) == {
        "bad": "failed: ValueError: the page changed",
        "good": "3 added",
    }
    assert {p: p.read_bytes() for p in folder.rglob("*.csv")} == before


def test_a_shorter_list_never_replaces_the_copy_on_file(tmp_path):
    folder = tmp_path / "extracted"
    shutil.copytree(ROOT / "data/extracted", folder)

    class Short:
        def get(self, url):
            name = next(n for n, path in collect.filings.FILES.items() if url.endswith(path))
            text = (ROOT / f"data/extracted/filings/{name}.csv").read_text(encoding="utf-8")
            return type("F", (), {"text": "\n".join(text.splitlines()[:5])})

    with pytest.raises(ValueError, match="shorter"):
        collect.collect_filings(folder, Short(), date(2026, 12, 29))


def test_a_busy_news_index_does_not_hold_up_the_rest(monkeypatch):
    calls = []

    class Busy:
        def sleep(self, seconds):
            pass

        def get(self, url, attempts):
            calls.append(url)
            return type("F", (), {"text": json.dumps({"articles": []})})

    companies = [{"symbol": f"S{i}", "company_name": f"Company {i}"} for i in range(40)]
    monkeypatch.setattr(news, "BUDGET", -1)
    with pytest.raises(FetchError, match="ran out"):
        news.fetch(Busy(), companies)
    assert calls == []
    monkeypatch.setattr(news, "BUDGET", 60)
    news.fetch(Busy(), companies)
    assert len(calls) == 6


def test_short_names_are_searched_without_quotation_marks():
    assert news._term("ONGC") == "ONGC" and news._term("Sun Pharma") == '"Sun Pharma"'
    with pytest.raises(FetchError, match="too short"):
        news.read("The specified phrase is too short.", NAMES)


def test_headlines_about_another_bank_are_not_mixed_up():
    text = json.dumps({"articles": [article("Union Bank of India plans infrastructure bonds of 10,000 crore")]})
    assert news.read(text, {"BANKINDIA": "Bank of India"}) == []
    text = json.dumps({"articles": [article("Bank of India raises lending rates by 25 basis points")]})
    assert len(news.read(text, {"BANKINDIA": "Bank of India"})) == 1
