"""Exchange issuer files: discover listed companies without a fixed list.

NSE and BSE rows for one company are joined through the issuer part of the ISIN
(characters 1 to 7). The ISIN itself identifies the instrument.
"""

from __future__ import annotations

import re
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..catalogue.service import key_of
from ..db import audit, utcnow
from ..models import Alias, Entity, IndustryNode, Listing, Membership, ReviewItem
from .importer import PackImporter, read_csv_text

_NSE = "https://nsearchives.nseindia.com"
NSE_FILES = {
    "main": f"{_NSE}/content/equities/EQUITY_L.csv",
    "sme": f"{_NSE}/emerge/corporates/content/SME_EQUITY_L.csv",
    "reit": f"{_NSE}/content/equities/REITS_L.csv",
    "invit": f"{_NSE}/content/equities/INVITS_L.csv",
}
# Gives a sector for each company in it. It is not used to decide who is listed.
NSE_INDUSTRY_FILE = f"{_NSE}/content/indices/ind_niftytotalmarket_list.csv"
# Lists every company with its symbol on each exchange. It is the open route to companies on BSE only.
AMFI_FILE = "https://portal.amfiindia.com/spages/AverageMarketCapitalization30Jun2026.pdf"
COLUMNS = {
    "symbol": ("symbol", "security id", "scrip id"),
    "name": ("name of company", "issuer name", "company name", "name of the company", "security name"),
    "isin": ("isin number", "isin no", "isin code", "isin"),
    "series": ("series", "group"),
    "listed_on": ("date of listing", "listing date"),
    "status": ("status",),
    "industry": ("industry", "industry new name", "basic industry"),
    "instrument": ("instrument",),
}
TRUST = re.compile(r"\b(REIT|InvIT|Investment Trust|Infrastructure Trust|Real Estate Trust|Business Parks)\b", re.I)
NOT_COMPANY = re.compile(r"\b(ETF|BeES|Mutual Fund|Index Fund|Gold Fund|Liquid Fund)\b", re.I)


def _pick(row: dict, field: str) -> str:
    lowered = {re.sub(r"[^a-z ]", "", k.lower().replace("_", " ")).strip(): v for k, v in row.items() if k}
    return next((str(lowered[c]).strip() for c in COLUMNS[field] if lowered.get(c)), "")


def _day(text: str) -> str:
    for form in ("%d-%b-%Y", "%d-%b-%y", "%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%d %b %Y"):
        try:
            return datetime.strptime(text, form).date().isoformat()
        except ValueError:
            continue
    return ""


def _issuer(isin: str) -> str:
    """Characters 1 to 7 name the issuer. Partly paid shares use IN9 in place of INE."""
    return f"INE{isin[3:7]}"


def _name_index(session: Session) -> dict[str, set[str]]:
    index: dict[str, set[str]] = {}
    for entity_id, name in session.execute(select(Entity.id, Entity.name)):
        index.setdefault(key_of(name), set()).add(entity_id)
    for entity_id, key in session.execute(select(Alias.entity_id, Alias.key).where(Alias.context == "")):
        index.setdefault(key, set()).add(entity_id)
    return index


def import_listing(
    session: Session,
    text: str,
    exchange: str,
    evidence_url: str,
    board: str = "main",
    seen_at: datetime | None = None,
) -> dict:
    """Add issuers and listings from one exchange file, and industries where it states them."""
    rows = read_csv_text(text)
    if not rows or not _pick(rows[0], "symbol") or not _pick(rows[0], "name"):
        raise ValueError("the file needs at least a symbol column and a company name column")
    importer = PackImporter(session, f"{exchange.lower()}-file", "exchange_file")
    by_issuer = {_issuer(x.isin): x.entity_id for x in session.scalars(select(Listing)) if x.isin}
    names = _name_index(session)
    report = {
        "rows": 0,
        "new_companies": 0,
        "matched": 0,
        "listings_added": 0,
        "not_companies": 0,
        "industries_added": 0,
        "to_review": 0,
    }
    errors = []
    sectors = _sectors(session)
    for number, row in enumerate(rows, start=2):
        name, symbol, isin = _pick(row, "name"), _pick(row, "symbol"), _pick(row, "isin").upper()
        if not name or not symbol:
            continue  # blank lines and footnotes
        report["rows"] += 1
        if NOT_COMPANY.search(name) or isin.startswith("INF") or symbol.endswith("-RE"):
            report["not_companies"] += 1  # funds and temporary rights entitlements
            continue
        trust = board in {"reit", "invit"} or TRUST.search(name)
        try:
            with session.begin_nested():
                entity_id = by_issuer.get(_issuer(isin)) if isin else None
                if entity_id is None:
                    entity_id = _match_or_create(
                        session, importer, names, name, symbol, isin, exchange, bool(trust), evidence_url, report
                    )
                else:
                    report["matched"] += 1
                    _nicer_name(session, entity_id, name)
                status = (_pick(row, "status") or "listed").lower()
                report["listings_added"] += importer._listings(
                    dict(
                        entity_id=entity_id,
                        exchange=exchange,
                        symbol=symbol,
                        isin=isin,
                        board=board,
                        instrument="reit_or_invit" if trust else "equity",
                        status="listed" if status in {"active", "listed"} else status,
                        effective_from=_day(_pick(row, "listed_on")),
                        evidence_url=evidence_url,
                    )
                )
                session.flush()
        except ValueError as exc:
            errors.append(f"row {number}: {exc}")
            continue
        if isin:
            by_issuer[_issuer(isin)] = entity_id
        report["industries_added"] += _classify(session, sectors, entity_id, row, exchange, evidence_url, seen_at)
    report["errors"] = errors[:20]
    audit(session, "exchange", "import_listing", exchange, **report)
    return report


def import_industries(
    session: Session, text: str, exchange: str, evidence_url: str, seen_at: datetime | None = None
) -> dict:
    """Attach the sector that an exchange file states to companies already known by ISIN."""
    by_issuer = {_issuer(x.isin): x.entity_id for x in session.scalars(select(Listing)) if x.isin}
    sectors = _sectors(session)
    added = unknown = 0
    unmapped: set[str] = set()
    for row in read_csv_text(text):
        isin = _pick(row, "isin").upper()
        entity_id = by_issuer.get(_issuer(isin)) if isin else None
        if entity_id is None:
            unknown += 1
            continue
        if key_of(_pick(row, "industry")) not in sectors:
            unmapped.add(_pick(row, "industry"))
        added += _classify(session, sectors, entity_id, row, exchange, evidence_url, seen_at)
    report = {"industries_added": added, "unknown_companies": unknown, "unmapped_industries": sorted(unmapped)}
    audit(session, "exchange", "import_industries", exchange, **report)
    return report


def _sectors(session: Session) -> dict[str, str]:
    """Official names to codes. A shared name goes to the broader node, which is always true."""
    nodes = session.scalars(select(IndustryNode).where(IndustryNode.scheme == "official"))
    return {key_of(n.name): n.code for n in sorted(nodes, key=lambda n: (-len(n.code), n.code))}


def _classify(session, sectors, entity_id, row, exchange, evidence_url, seen_at) -> int:
    code = sectors.get(key_of(_pick(row, "industry")))
    if not code or session.scalar(
        select(Membership.id).where(Membership.entity_id == entity_id, Membership.node_code == code)
    ):
        return 0
    session.add(
        Membership(
            entity_id=entity_id,
            node_code=code,
            status="verified",
            known_from=seen_at or utcnow(),
            evidence=f"Sector stated in an {exchange} file. | {evidence_url}",
        )
    )
    return 1


def _readable(name: str) -> str:
    """Exchange files print some names in capitals. Short words stay, because many are initials."""
    name = re.sub(r"\b(ltd\.?|limited)$", "LIMITED" if name.isupper() else "Limited", name.strip(), flags=re.I)
    if not name.isupper():
        return name
    return re.sub(r"[A-Z]{5,}", lambda m: m.group().capitalize(), name)


def _nicer_name(session: Session, entity_id: str, name: str) -> None:
    """Take the other list's spelling when a name came in capitals and only the case differs."""
    entity = session.get(Entity, entity_id)
    if not entity_id.startswith("issuer-"):
        return  # a curated name
    if entity.name == _readable(entity.name.upper()) and not name.isupper() and key_of(entity.name) == key_of(name):
        entity.name = _readable(name)


def _match_or_create(session, importer, names, name, symbol, isin, exchange, trust, evidence_url, report) -> str:
    found = names.get(key_of(name), set())
    if len(found) == 1:
        report["matched"] += 1
        return next(iter(found))
    if found:
        report["to_review"] += 1
        session.add(
            ReviewItem(
                kind="alias",
                subject=f"{exchange} {symbol}: {name}",
                source_id="nse-issuers",
                detail=f"The name fits {', '.join(sorted(found))}. {evidence_url}",
                created_at=utcnow(),
            )
        )
    name = _readable(name)
    entity_id = f"issuer-{_issuer(isin).lower()}" if isin else f"{exchange.lower()}-{key_of(symbol).replace(' ', '-')}"
    if session.get(Entity, entity_id) is None:
        importer._entities(
            dict(
                id=entity_id,
                name=name,
                entity_type="reit" if trust else "company",
                ownership="unknown",
                geography="India",
                status="active",
                effective_from="",
                effective_to="",
                node_code="",
                membership_status="",
                evidence="",
                evidence_url="",
                note=f"Listed on {exchange}.",
            )
        )
        names.setdefault(key_of(name), set()).add(entity_id)
        report["new_companies"] += 1
    return entity_id
