"""Downloads, isolation between sources and the parsers' own checks. No network."""

from datetime import date
from decimal import Decimal

import httpx
import pytest

from arthanetra.ingestion import refresh as pipeline
from arthanetra.ingestion import trai
from arthanetra.ingestion.fetch import Fetcher, FetchError
from arthanetra.ingestion.refresh import parse_ports_listing
from arthanetra.models import Document, Observation, Source
from arthanetra.units import change, convert, group_indian, median, parse_number

URL = "https://www.trai.gov.in/file.pdf"


def fetcher(handler, tmp_path, monkeypatch):
    monkeypatch.setenv("ARTHANETRA_RAW_DIR", str(tmp_path))
    return Fetcher(httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda _: None)


def test_retry_then_success(tmp_path, monkeypatch):
    replies = iter([503, 429, 200])
    f = fetcher(lambda r: httpx.Response(next(replies), content=b"ok"), tmp_path, monkeypatch)
    got = f.get(URL)
    assert got.content == b"ok" and got.path.exists()


@pytest.mark.parametrize(
    "url",
    [
        "http://www.trai.gov.in/a",
        "https://evil.example/a",
        "https://www.trai.gov.in:8443/a",
        "file:///etc/passwd",
        "https://169.254.169.254/latest",
    ],
)
def test_only_allowlisted_https(url, tmp_path, monkeypatch):
    with pytest.raises(FetchError, match="allowlist"):
        fetcher(lambda r: httpx.Response(200), tmp_path, monkeypatch).get(url)


def test_redirect_cannot_leave_the_allowlist(tmp_path, monkeypatch):
    f = fetcher(lambda r: httpx.Response(302, headers={"location": "https://evil.example/"}), tmp_path, monkeypatch)
    with pytest.raises(FetchError, match="allowlist"):
        f.get(URL)


def test_refusal_is_not_retried(tmp_path, monkeypatch):
    calls = []
    f = fetcher(lambda r: calls.append(1) or httpx.Response(403), tmp_path, monkeypatch)
    with pytest.raises(FetchError, match="403"):
        f.get(URL)
    assert len(calls) == 1


def test_one_failing_source_leaves_the_rest_and_old_data(db, monkeypatch):
    before = db.query(Observation).count()

    def broken(session, fetcher):
        session.add(Source(id="half", name="h", publisher="h", url="", kind="user"))
        raise ValueError("layout changed")

    monkeypatch.setattr(
        pipeline, "ADAPTERS", {"trai-tsd": broken, "shipmin-major": lambda s, f: {"observations_added": 0}}
    )
    monkeypatch.setattr(pipeline, "issue_all", lambda s: 0)
    result = pipeline.refresh(db, fetcher=object())
    assert result["trai-tsd"]["status"] == "failed" and result["shipmin-major"]["status"] == "ok"
    source = db.get(Source, "trai-tsd")
    assert "layout changed" in source.last_error and source.last_success_at
    assert db.get(Source, "half") is None and db.query(Observation).count() == before


def test_changed_file_becomes_a_new_version(db):
    from arthanetra.ingestion.importer import ensure_document

    source = db.get(Source, "trai-tsd")
    old = db.query(Document).filter_by(source_id="trai-tsd").order_by(Document.release_at.desc()).first()
    new, added = ensure_document(
        db, source, title=old.title, url=old.url, published=old.published_on, origin="parsed", checksum="different"
    )
    assert added and new.version == old.version + 1 and new.supersedes_id == old.id and new.release_at > old.release_at


def test_listing_parser():
    block = (
        'views-view-grid__item-inner"><a href="/sites/a.pdf">x</a><div class="views-field-field-date">'
        '<div class="field-date"><div class="field-content">{day}</div></div>'
        '<div class="field-title"><div class="field-content">{title}</div></div>'
    )
    page = "".join(
        block.format(day=d, title=t)
        for d, t in (
            ("24/12/2026", "Telecom Subscription Data as on November, 2026"),
            ("01/01/2020", "Data as on November, 2026"),
        )
    )
    found = trai.parse_listing(page)
    assert [(p.period_end, p.published) for p in found] == [(date(2026, 11, 30), date(2026, 12, 24))]


def test_ports_listing_skips_non_major_and_hindi():
    page = "".join(
        f'<a href="/en/content/{i}">{t}</a>'
        for i, t in enumerate(
            (
                "Cargo handled at Major ports November, 2026",
                "Cargo handled at Non-Major ports November, 2026",
                "Cargo Hindi",
            )
        )
    )
    assert [t for t, _ in parse_ports_listing(page)] == ["Cargo handled at Major ports November, 2026"]


def test_numbers_and_units():
    assert parse_number("4,06,961,738") == Decimal(406961738) and parse_number("-") is None
    assert parse_number("(3,347)") == Decimal(-3347)
    assert convert(Decimal("1"), "inr_lakh_crore", "inr_crore") == Decimal(100000)
    assert group_indian(123456789) == "12,34,56,789"
    assert median([Decimal(3), Decimal(1), Decimal(2)]) == 2


def test_change_rules():
    assert change(Decimal(5), Decimal(0)).relative_pct is None
    assert change(Decimal(5), Decimal(-5)).relative_pct is None
    ratio = change(Decimal("2.5"), Decimal("2.0"), is_ratio=True)
    assert ratio.percentage_points == Decimal("0.5") and ratio.relative_pct is None
