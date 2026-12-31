"""Store parsed official documents. Used by the bundled snapshot and by live refresh."""

from __future__ import annotations

import csv
import hashlib
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from ..catalogue.service import key_of, save_peer_set
from ..db import audit, utcnow
from ..models import Alias, AuditEntry, Entity, Membership, Observation, Passage, ReviewItem, Source
from ..settings import ROOT, get_settings
from . import filings, news, ports, rbi, sectors, trai, trai_finance
from .importer import (
    PackImporter,
    ensure_document,
    import_folder,
    merge_reports,
)

SOURCES = {
    "trai-tsd": dict(
        name="TRAI telecom subscription reports",
        publisher="Telecom Regulatory Authority of India",
        url=trai.LISTING_URL,
        kind="regulator",
        cadence_days=31,
    ),
    "trai-performance": dict(
        name="TRAI quarterly performance indicators",
        publisher="Telecom Regulatory Authority of India",
        url=trai_finance.LISTING_URL,
        kind="regulator",
        cadence_days=92,
    ),
    filings.SOURCE_ID: dict(
        name="Company results filed with the exchange",
        publisher="The companies, as read by the Arthanetra application",
        url="https://www.bseindia.com/corporates/ann.html",
        kind="issuer",
        cadence_days=92,
        licence_note="Figures only, each with a link to its filing. The filings are not copied.",
    ),
    news.SOURCE_ID: dict(
        name="GDELT news index",
        publisher="The GDELT Project",
        url="https://www.gdeltproject.org",
        kind="press",
        cadence_days=7,
        licence_note="Open index, credited to the GDELT Project. Headline, site and link only.",
    ),
    "shipmin-major": dict(
        name="Monthly cargo at major ports",
        publisher="Ministry of Ports, Shipping and Waterways",
        url=ports.LISTING_URL,
        kind="ministry",
        cadence_days=31,
    ),
    "rbi-trend-progress": dict(
        name="Report on Trend and Progress of Banking, appendix tables",
        publisher="Reserve Bank of India",
        url=rbi.SHAREHOLDING_URL,
        kind="regulator",
        cadence_days=366,
    ),
    "nse-issuers": dict(
        name="NSE issuer files",
        publisher="National Stock Exchange of India",
        url="https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv",
        kind="exchange",
        cadence_days=7,
    ),
}
METRICS = {
    "mobile": "mobile_subscribers",
    "m2m": "m2m_subscribers",
    "wireless_mobile_incl_m2m": "wireless_mobile_incl_m2m",
    "active_share": "active_share",
}
PORT_RULE = (
    "The ministry page shows no publication date. The file's creation date is used, "
    "counted to 23:59:59 IST. If the file has none, 45 days after the period."
)


def ensure_registered_sources(session: Session) -> None:
    for source_id, values in SOURCES.items():
        source = session.get(Source, source_id)
        if source is None:
            note = {"licence_note": "Government publication; figures cited with a link."}
            session.add(Source(id=source_id, **note | values))
        else:
            source.url = values["url"]
    session.flush()


def label_map(session: Session) -> dict[str, str]:
    """Names used inside official tables. An unknown label goes to review, not to a guess."""
    return {a.key: a.entity_id for a in session.scalars(select(Alias).where(Alias.kind.in_(["name", "source_label"])))}


def store_observations(session: Session, document, rows: list[dict]) -> int:
    existing = {
        tuple(r)
        for r in session.execute(
            select(Observation.entity_id, Observation.metric, Observation.geography, Observation.period_end).where(
                Observation.document_id == document.id
            )
        )
    }
    fresh: dict[tuple, dict] = {}
    for row in rows:
        key = (row["entity_id"], row["metric"], row["geography"], row["period_end"])
        if key not in existing:
            fresh.setdefault(key, row)
    if fresh:
        session.execute(
            insert(Observation),
            [
                {
                    "scope": "reported",
                    "frequency": "monthly",
                    "basis": "reported",
                    "raw_unit": "",
                    "locator": "",
                    "document_id": document.id,
                    "release_at": document.release_at,
                    "quality": document.quality,
                    **row,
                }
                for row in fresh.values()
            ],
        )
    return len(fresh)


def queue_review(session: Session, source_id: str, subject: str, detail: str) -> None:
    exists = session.scalar(
        select(ReviewItem.id).where(ReviewItem.subject == subject[:400], ReviewItem.detail == detail)
    )
    if not exists:
        session.add(
            ReviewItem(
                kind="extraction", subject=subject[:400], detail=detail, source_id=source_id, created_at=utcnow()
            )
        )


def store_trai(
    session: Session,
    *,
    url: str,
    title: str,
    period_end: date,
    published: date,
    checksum: str,
    cells: list[dict],
    problems: list[str],
    retrieved_at: datetime | None = None,
) -> int:
    source = session.get(Source, "trai-tsd")
    document, new = ensure_document(
        session,
        source,
        title=title,
        url=url,
        published=published,
        origin="parsed",
        period_end=period_end,
        checksum=checksum,
        retrieved_at=retrieved_at,
    )
    labels = label_map(session)
    rows = []
    for cell in cells:
        entity_id = "all-operators" if cell["operator"] == "Total" else labels.get(key_of(cell["operator"]))
        if entity_id is None:
            queue_review(session, source.id, f"Unknown operator label {cell['operator']!r}", url)
            continue
        rows.append(
            dict(
                entity_id=entity_id,
                metric=METRICS[cell["metric"]],
                geography=cell["area"],
                period_end=cell["period_end"],
                value=cell["value"],
                raw_value=cell["raw"],
                unit="percent" if cell["metric"] == "active_share" else "subscriptions",
                locator=f"PDF page {cell['page']}",
            )
        )
    rows += _bridge(session, rows, url)
    count = store_observations(session, document, rows)
    for problem in problems:
        queue_review(session, source.id, title, problem)
    if new:
        _passages(session, document, rows, period_end)
    return count


def store_agr(session: Session, *, url, title, period_end, published, checksum, cells, retrieved=None) -> int:
    """Operator revenue from one quarterly TRAI report. Cells are (entity, period, crore, printed, page)."""
    document, _ = ensure_document(
        session,
        session.get(Source, "trai-performance"),
        title=title,
        url=url,
        published=published,
        origin="parsed",
        period_end=period_end,
        checksum=checksum,
        retrieved_at=retrieved,
    )
    return store_observations(
        session,
        document,
        [
            dict(
                entity_id=entity_id,
                metric="access_agr",
                geography="All India",
                frequency="quarterly",
                period_end=end,
                value=value,
                unit="inr_crore",
                raw_value=raw,
                raw_unit="crore",
                locator=f"page {page}",
            )
            for entity_id, end, value, raw, page in cells
        ],
    )


def _bridge(session: Session, rows: list[dict], url: str) -> list[dict]:
    """Continue the combined series as mobile plus M2M, only where the overlap proves equal.

    The November 2026 report gives October again under the new split. For each
    operator and area the two parts must add to the October figure already published
    under the old definition. If they do not, nothing is derived.
    """
    parts: dict[tuple, dict[str, dict]] = defaultdict(dict)
    for row in rows:
        if row["metric"] in {"mobile_subscribers", "m2m_subscribers"}:
            parts[(row["entity_id"], row["geography"], row["period_end"])][row["metric"]] = row
    if not any("m2m_subscribers" in p for p in parts.values()):
        return []
    periods = sorted({k[2] for k in parts})
    old = {
        (o.entity_id, o.geography): o.value
        for o in session.scalars(
            select(Observation)
            .where(Observation.metric == "wireless_mobile_incl_m2m", Observation.period_end == periods[0])
            .order_by(Observation.release_at)
        )
    }
    derived = []

    def total(key):
        mobile = parts.get(key, {}).get("mobile_subscribers")
        m2m = parts.get(key, {}).get("m2m_subscribers")
        return None if mobile is None else mobile["value"] + (m2m["value"] if m2m else Decimal(0))

    for entity_id, area, period in list(parts):
        if period != periods[-1]:
            continue
        overlap = total((entity_id, area, periods[0]))
        if overlap is None or old.get((entity_id, area)) != overlap:
            if area == "All India":
                queue_review(
                    session,
                    "trai-tsd",
                    f"Series bridge for {entity_id}",
                    f"Mobile plus M2M is {overlap}; the earlier report gives {old.get((entity_id, area))}. {url}",
                )
            continue
        value = total((entity_id, area, period))
        if value is not None:
            derived.append(
                dict(
                    entity_id=entity_id,
                    metric="wireless_mobile_incl_m2m",
                    geography=area,
                    period_end=period,
                    value=value,
                    raw_value="mobile + M2M",
                    unit="subscriptions",
                    basis="derived",
                    locator="Annexures 1.2 and 1.4, added",
                )
            )
    return derived


def _passages(session: Session, document, rows: list[dict], period_end: date) -> None:
    """Short generated sentences that make official tables searchable."""
    names = dict(session.execute(select(Entity.id, Entity.name)).all())
    for row in rows:
        if row["geography"] != "All India" or row["period_end"] != period_end or row["entity_id"] == "all-operators":
            continue
        if row["metric"] not in {"mobile_subscribers", "wireless_mobile_incl_m2m", "m2m_subscribers", "cargo_total"}:
            continue
        what = {
            "mobile_subscribers": "mobile subscriptions",
            "m2m_subscribers": "M2M connections",
            "wireless_mobile_incl_m2m": "mobile plus M2M subscriptions",
            "cargo_total": "tonnes of cargo handled",
        }[row["metric"]]
        session.add(
            Passage(
                document_id=document.id,
                entity_id=row["entity_id"],
                period_end=period_end,
                release_at=document.release_at,
                node_code="ports.major" if row["metric"].startswith("cargo") else "telecom.mobile_access",
                page=int(row["locator"].split()[-1]) if row["locator"].startswith("PDF page") else None,
                heading=document.title,
                text=f"{names[row['entity_id']]}: {row['value']:,.0f} {what} in {period_end:%B %Y}.",
            )
        )


def store_ports(
    session: Session,
    *,
    url: str,
    title: str,
    period_end: date,
    created: date | None,
    checksum: str,
    rows: list[dict],
    problems: list[str],
    retrieved_at: datetime | None = None,
) -> int:
    source = session.get(Source, "shipmin-major")
    published = created if created and created > period_end else period_end + timedelta(days=45)
    document, new = ensure_document(
        session,
        source,
        title=title,
        url=url,
        published=published,
        origin="parsed",
        period_end=period_end,
        checksum=checksum,
        release_rule=PORT_RULE,
        retrieved_at=retrieved_at,
    )
    labels = label_map(session)
    values = []
    for row in rows:
        entity_id = labels.get(key_of(row["port"]))
        if entity_id is None:
            queue_review(session, source.id, f"Unknown port label {row['port']!r}", url)
            continue
        values.append(
            dict(
                entity_id=entity_id,
                metric=f"cargo_{row['kind']}",
                geography="All India",
                period_end=row["period_end"],
                value=row["tonnes"],
                raw_value=row["raw"],
                unit="tonnes",
                basis="provisional",
                locator=f"PDF page {row['page']}",
            )
        )
    count = store_observations(session, document, values)
    for problem in problems:
        queue_review(session, source.id, title, problem)
    if new:
        _passages(session, document, values, period_end)
    return count


def store_banks(
    session: Session, figures: list[dict], published: date = date(2025, 12, 29), period_end: date = date(2025, 3, 31)
) -> int:
    """Discover banks from the RBI tables. Government ownership comes with a date."""
    importer = PackImporter(session, "rbi", "parsed")
    count = 0
    source = session.get(Source, "rbi-trend-progress")
    for url in dict.fromkeys(f["url"] for f in figures):
        group = [f for f in figures if f["url"] == url]
        document, _ = ensure_document(
            session,
            source,
            title="Trend and Progress of Banking 2024-25, appendix table",
            url=url,
            published=published,
            origin="parsed",
            period_end=period_end,
        )
        rows = []
        for figure in group:
            name = rbi.clean_bank_name(figure["bank"])
            entity_id = key_of(name).replace(" ", "-")
            public = figure["group"] == "public"
            importer._entities(
                {
                    "id": entity_id,
                    "name": name,
                    "entity_type": "company",
                    "ownership": "government" if public else "private",
                    "geography": "India",
                    "status": "active",
                    "effective_from": "",
                    "effective_to": "",
                    "node_code": "banking.psu" if public else "banking.private",
                    "membership_status": "verified",
                    "evidence": f"Listed under {'Public' if public else 'Private'} Sector Banks by the RBI "
                    "at end-March 2025.",
                    "evidence_url": rbi.SHAREHOLDING_URL,
                    "note": "",
                }
            )
            rows.append(
                dict(
                    entity_id=entity_id,
                    metric=figure["metric"],
                    geography="All India",
                    period_end=period_end,
                    value=figure["value"],
                    raw_value=figure["raw"],
                    unit="percent" if figure["metric"] == "government_holding" else "count",
                    frequency="annual",
                    locator="appendix table row",
                )
            )
        count += store_observations(session, document, rows)
    return count


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def bundled_version() -> str:
    """A fingerprint of the data and settings that ship with this version."""
    digest = hashlib.sha256()
    files = [
        p
        for folder in ("config", "data/reference", "data/extracted", "data/private")
        for p in (ROOT / folder).rglob("*")
        if p.suffix in {".csv", ".yaml"}
    ]
    for path in sorted(files):
        digest.update(path.relative_to(ROOT).as_posix().encode())
        # Git on Windows can change line ends, which is not a change of data.
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return digest.hexdigest()


def loaded_version(session) -> str | None:
    entry = session.scalar(select(AuditEntry).where(AuditEntry.action == "bundle").order_by(AuditEntry.id.desc()))
    return entry.subject if entry else None


def load_snapshot(session: Session) -> dict:
    """Load the bundled snapshot. Safe to run again: nothing is duplicated."""
    data = get_settings().data_dir
    ensure_registered_sources(session)
    base = PackImporter(session, "setup", "manual_reference").run(
        {"industries": _read(data / "reference/industries.csv")}
    )
    reports = [base]
    folders = sorted(p for p in (data / "reference").iterdir() if p.is_dir())
    industries = PackImporter(session, "setup", "manual_reference")
    for folder in folders:
        if (folder / "industries.csv").exists():
            industries.run({"industries": _read(folder / "industries.csv")})
    sectors.store_nodes(session)
    retrieved = datetime(2026, 12, 27, 18, 40)
    banks = [{**r, "value": Decimal(r["value"])} for r in _read(data / "extracted/rbi_banks.csv")]
    counts = {"rbi": store_banks(session, banks)}
    reports += [import_folder(session, folder, "setup", "manual_reference") for folder in folders]
    session.flush()

    problems = defaultdict(list)
    for row in _read(data / "extracted/extraction_review.csv"):
        problems[row["url"]].append(row["problem"])
    for name, store in (("trai", _snapshot_trai), ("ports", _snapshot_ports)):
        cells = defaultdict(list)
        for row in _read(data / f"extracted/{name}_cells.csv"):
            cells[row["url"]].append(row)
        documents = sorted(_read(data / f"extracted/{name}_documents.csv"), key=lambda d: d["period_end"])
        counts[name] = sum(store(session, d, cells[d["url"]], problems[d["url"]], retrieved) for d in documents)
    counts["trai_agr"] = _snapshot_agr(session, data / "extracted", retrieved)
    problems_found = _snapshot_private(session, data / "private", retrieved, counts)
    refresh_known_from(session)
    now = utcnow()
    counts_by_source = (*SOURCES,)
    for source_id in counts_by_source:
        source = session.get(Source, source_id)
        source.last_success_at = source.last_success_at or retrieved
    save_peer_set(
        session,
        "Jio, Airtel, Vi and BSNL",
        "telecom.mobile_access",
        ["reliance-jio", "bharti-airtel", "vodafone-idea", "bsnl"],
        now,
        builtin=True,
    )
    merged = merge_reports(reports)
    audit(session, "setup", "bundle", bundled_version())
    audit(session, "setup", "load_snapshot", "bundled data", counts=counts, errors=merged.errors[:20])
    return {"observations": counts, "added": merged.added, "errors": merged.errors + problems_found}


def _snapshot_private(session: Session, folder: Path, retrieved: datetime, counts: dict) -> list[str]:
    """Exchange lists and press results. Their terms do not allow republishing, so the folder is
    kept out of Git. Without it the platform still works, with fewer companies and figures."""
    from . import exchange

    problems = []
    lists = folder / "exchange"
    for board, url in exchange.NSE_FILES.items():
        if (path := lists / f"NSE_{board}.csv").exists():
            text = path.read_text(encoding="utf-8-sig")
            problems += exchange.import_listing(session, text, "NSE", url, board, retrieved)["errors"]
    if (path := lists / "BSE_amfi_companies.csv").exists():
        text = path.read_text(encoding="utf-8-sig")
        report = exchange.import_listing(session, text, "BSE", exchange.AMFI_FILE, "not_stated", retrieved)
        problems += report["errors"]
    # After every company list, because the industries only attach to companies already on file.
    if (path := lists / "NSE_total_market_industries.csv").exists():
        text = path.read_text(encoding="utf-8-sig")
        exchange.import_industries(session, text, "NSE", exchange.NSE_INDUSTRY_FILE, retrieved)
    lists = get_settings().data_dir / "extracted/filings"
    tables = {name: _read(lists / f"{name}.csv") for name in filings.FILES}
    result = filings.store(session, tables, retrieved)  # after the exchange lists, so that symbols settle the names
    counts[filings.SOURCE_ID] = result["observations"]
    problems += result["errors"]
    counts["statements"] = filings.store_statements(session, _read(lists / "statements.csv"), result["entities"])
    sectors.place_companies(session, retrieved)
    counts["news"] = news.store(session, _read(lists.parent / "news.csv"), result["entities"])
    for path in sorted((folder / "results").glob("*.csv")):
        result = sectors.import_results(session, _read(path), date.fromisoformat(path.stem), retrieved)
        counts["results"] = counts.get("results", 0) + result["observations"]
        problems += result["errors"]
    return problems


def _snapshot_agr(session: Session, folder: Path, retrieved: datetime) -> int:
    cells = defaultdict(list)
    for r in _read(folder / "trai_agr_cells.csv"):
        cells[r["url"]].append(
            (r["entity_id"], date.fromisoformat(r["period_end"]), Decimal(r["value"]), r["raw"], int(r["page"]))
        )
    return sum(
        store_agr(
            session,
            url=d["url"],
            title=d["title"],
            period_end=date.fromisoformat(d["period_end"]),
            published=date.fromisoformat(d["published"]),
            checksum=d["checksum"],
            cells=cells[d["url"]],
            retrieved=retrieved,
        )
        for d in sorted(_read(folder / "trai_agr_documents.csv"), key=lambda d: d["published"])
    )


def _snapshot_trai(session, document, cells, problems, retrieved) -> int:
    return store_trai(
        session,
        url=document["url"],
        title=document["title"],
        period_end=date.fromisoformat(document["period_end"]),
        published=date.fromisoformat(document["published_on"]),
        checksum=document["sha256"],
        retrieved_at=retrieved,
        problems=problems,
        cells=[
            dict(
                metric=c["metric"],
                operator=c["label"],
                area=c["area"],
                raw=c["raw"],
                page=c["page"],
                period_end=date.fromisoformat(c["period_end"]),
                value=Decimal(c["value"]),
            )
            for c in cells
        ],
    )


def _snapshot_ports(session, document, cells, problems, retrieved) -> int:
    created = document["file_created_on"]
    return store_ports(
        session,
        url=document["url"],
        title=document["title"],
        period_end=date.fromisoformat(document["period_end"]),
        created=date.fromisoformat(created) if created else None,
        checksum=document["sha256"],
        problems=problems,
        retrieved_at=retrieved,
        rows=[
            dict(
                port=c["label"],
                kind=c["kind"],
                period_end=date.fromisoformat(c["period_end"]),
                tonnes=Decimal(c["tonnes"]),
                raw=c["raw"],
                page=c["page"],
            )
            for c in cells
        ],
    )


def refresh_known_from(session: Session) -> None:
    """A membership is known from the first official document that names the entity."""
    first: dict[str, datetime] = {}
    for entity_id, release in session.execute(select(Observation.entity_id, Observation.release_at)):
        if entity_id not in first or release < first[entity_id]:
            first[entity_id] = release
    for membership in session.scalars(select(Membership).where(Membership.status == "verified")):
        if membership.entity_id in first and first[membership.entity_id] < membership.known_from:
            membership.known_from = first[membership.entity_id]
