"""New companies and sectors arrive as data. Fictional names only."""

import io
import zipfile
from datetime import date
from decimal import Decimal

import pytest

from arthanetra.catalogue.service import participants
from arthanetra.ingestion import corrections, uploads
from arthanetra.ingestion.exchange import import_listing
from arthanetra.ingestion.importer import PackImporter
from arthanetra.metrics.compare import compare
from arthanetra.metrics.series import points
from arthanetra.models import Entity, Listing, ReviewItem

from .conftest import pack

NSE = """SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, ISIN NUMBER
FICTA,Fictional Alpha Limited,EQ,06-OCT-2008,INE111A01011
FICTD,Fictional Delta Limited,EQ,02-JAN-2020,INE222B01012
FICTR,Fictional Office REIT,RR,02-JAN-2021,INE333C25013
GOLDX,Fictional Gold ETF,EQ,02-JAN-2021,INF444D01014
"""
BSE = """Security Code,Issuer Name,Security Id,Status,ISIN No,Industry
500001,Fictional Delta Ltd.,FICTD,Active,INE222B01012,Widget makers
500002,Fictional Omega Ltd,OMEGA,Active,INE555E01015,
500003,Fictional Old Ltd,OLDCO,Delisted,INE666F01016,
"""


def test_new_sector_and_companies_need_no_code(fictional):
    table = compare(fictional, "widgets.makers")
    assert [r["entity_id"] for r in table["rows"]] == ["alpha", "beta", "gamma"]
    assert table["industry"]["profile"] == "General profile" and table["coverage"]["with_figure"] == 3
    assert {x["kind"]: x["entity_id"] for x in table["leaders"]}["largest"] == "alpha"


def test_import_twice_changes_nothing(fictional):
    before = fictional.query(Entity).count()
    again = PackImporter(fictional, "test").run(pack(observations=[fictional.make_observation("alpha", 100)]))
    assert not sum(again.added.values()) and fictional.query(Entity).count() == before


def test_dual_listing_is_one_company(fictional):
    import_listing(fictional, NSE, "NSE", "https://www.nseindia.com/file")
    report = import_listing(fictional, BSE, "BSE", "https://www.bseindia.com/file")
    delta = [x for x in fictional.query(Listing) if x.isin == "INE222B01012"]
    assert {x.exchange for x in delta} == {"NSE", "BSE"} and len({x.entity_id for x in delta}) == 1
    assert report["new_companies"] == 2  # Omega is on BSE only; Old is kept as delisted
    assert fictional.query(Listing).filter_by(symbol="OLDCO").one().status == "delisted"


def test_exchange_file_matches_existing_company_and_sets_funds_apart(fictional):
    report = import_listing(fictional, NSE, "NSE", "https://www.nseindia.com/file")
    assert fictional.query(Listing).filter_by(symbol="FICTA").one().entity_id == "alpha"
    assert report["not_companies"] == 1
    trust = fictional.query(Listing).filter_by(symbol="FICTR").one()
    assert trust.instrument == "reit_or_invit" and fictional.get(Entity, trust.entity_id).entity_type == "reit"


def test_wrong_file_is_refused(fictional):
    with pytest.raises(ValueError, match="symbol column"):
        import_listing(fictional, "a,b\n1,2\n", "NSE", "https://example.com")


def test_restatement_keeps_the_first_figure(fictional):
    later = fictional.make_observation("alpha", 95, published="2026-12-10") | {"url": "https://example.com/restated"}
    PackImporter(fictional, "test").run(pack(observations=[later]))
    fictional.commit()
    period = date(2026, 9, 30)
    assert points(fictional, "revenue", ["alpha"])["alpha"][period].value == 95
    assert points(fictional, "revenue", ["alpha"], as_of=date(2026, 12, 9))["alpha"][period].value == 100


def test_correction_does_not_rewrite_the_past(fictional):
    period = date(2026, 9, 30)
    corrections.correct(
        fictional,
        entity_id="beta",
        metric="revenue",
        period_end=period,
        value=Decimal("61"),
        reason="Typing error",
        evidence_url="https://example.com/fix",
    )
    assert points(fictional, "revenue", ["beta"])["beta"][period].value == 61
    assert points(fictional, "revenue", ["beta"], as_of=date(2026, 11, 2))["beta"][period].value == 60
    entry = corrections.log(fictional, action="correction")[0]
    assert (entry["detail"]["before"], entry["detail"]["after"]) == ("60", "61")
    with pytest.raises(ValueError):
        corrections.correct(
            fictional,
            entity_id="beta",
            metric="revenue",
            period_end=period,
            value=Decimal(1),
            reason=" ",
            evidence_url="https://example.com/fix",
        )


def test_different_scopes_are_not_ranked(fictional):
    row = fictional.make_observation("beta", 500, "2026-12-31", scope="standalone", published="2027-02-01")
    other = fictional.make_observation("alpha", 400, "2026-12-31", published="2027-02-01")
    PackImporter(fictional, "test").run(pack(observations=[row, other]))
    table = compare(fictional, "widgets.makers", period=date(2026, 12, 31))
    assert table["leaders"] == [] and any("scopes differ" in c for c in table["caveats"])


def test_membership_without_evidence_waits_for_review(fictional):
    PackImporter(fictional, "test").run(
        pack(
            entities=[
                dict(
                    id="delta",
                    name="Fictional Delta",
                    entity_type="company",
                    node_code="widgets.makers",
                    membership_status="verified",
                )
            ]
        )
    )
    fictional.flush()
    status = {p.entity.id: p.status for p in participants(fictional, "widgets.makers")}
    assert status["delta"] == "review"


def test_one_bad_row_rejects_the_upload(fictional):
    good = fictional.make_observation("gamma", 31, "2026-12-31", published="2027-02-01")
    bad = fictional.make_observation("nobody", 1, "2026-12-31", published="2027-02-01")
    rows = pack(observations=[good, bad])["observations"]
    text = ",".join(rows[0]) + "\n" + "\n".join(",".join(r.values()) for r in rows)
    result = uploads.import_upload(fictional, "observations.csv", text.encode(), "test")
    assert "unknown entity" in result.errors[0]
    assert date(2026, 12, 31) not in points(fictional, "revenue", ["gamma"])["gamma"]


def test_upload_checks():
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("xl/vbaProject.bin", b"x")
    for name, content in (
        ("a.exe", b"x"),
        ("a.csv", b"x"),
        ("events.csv", b""),
        ("events.csv", b"\xff\xfe\x00"),
        ("a.xlsx", b"not a zip"),
        ("a.xlsx", archive.getvalue()),
    ):
        with pytest.raises(uploads.UploadError):
            uploads.read_upload(name, content)


def test_link_schemes_are_limited(fictional):
    row = fictional.make_observation("alpha", 1, "2026-12-31", published="2027-02-01") | {"url": "javascript:alert(1)"}
    assert "http" in PackImporter(fictional, "test").run(pack(observations=[row])).errors[0]


def test_ambiguous_exchange_name_goes_to_review(fictional):
    PackImporter(fictional, "test").run(
        pack(aliases=[dict(entity_id=e, text="Fictional Twin", kind="alias") for e in ("alpha", "beta")])
    )
    fictional.flush()
    import_listing(
        fictional,
        "SYMBOL,NAME OF COMPANY,ISIN NUMBER\nTWIN,Fictional Twin Ltd,INE777G01017\n",
        "NSE",
        "https://www.nseindia.com/file",
    )
    assert fictional.query(ReviewItem).filter_by(kind="alias").count() == 1


def test_exchange_headers_dates_and_rights_as_published(fictional):
    small = (
        "SYMBOL,NAME_OF_COMPANY,SERIES,DATE_OF_LISTING,ISIN_NUMBER\n"
        "TINY,Fictional Tiny Limited,SM,05-Mar-24,INE888H01019\n"
        "TINYDVR,Fictional Tiny Voting Rights,SM,05-Mar-24,IN9888H01017\n"
        "TINY-RE,Fictional Tiny Limited,BE,05-Mar-24,INE888H20014\n"
    )
    report = import_listing(fictional, small, "NSE", "https://www.nseindia.com/file", board="sme")
    tiny = fictional.query(Listing).filter_by(board="sme").all()
    assert {x.symbol for x in tiny} == {"TINY", "TINYDVR"} and len({x.entity_id for x in tiny}) == 1
    assert tiny[0].effective_from == date(2024, 3, 5) and report["not_companies"] == 1
