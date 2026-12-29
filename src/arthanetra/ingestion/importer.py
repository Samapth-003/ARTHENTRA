"""Import packs: plain tables that add sectors, entities, figures and events without code.

A pack is a folder (or an XLSX workbook) holding any of the tables in ``TABLES``.
The bundled reference data, a user's CSV files and a new sector all use this one path.
Every row is validated; a bad row is reported and skipped, never guessed at.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..catalogue.service import key_of
from ..db import audit, utcnow
from ..models import (
    Alias,
    Document,
    Entity,
    Event,
    IndustryNode,
    Listing,
    Membership,
    Observation,
    Passage,
    Relation,
    ReviewItem,
    Source,
    Statement,
)
from ..timeutil import end_of_day_ist, iso_utc
from ..units import SCALES, UnitError, convert, parse_number

RELEASE_RULE = "Only a publication date is known, so the item counts as released at 23:59:59 IST that day."

TABLES = {
    "industries": ["code", "name", "level", "parent_code", "scheme", "version", "profile", "coverage_note"],
    "entities": [
        "id",
        "name",
        "entity_type",
        "ownership",
        "geography",
        "status",
        "effective_from",
        "effective_to",
        "node_code",
        "membership_status",
        "evidence",
        "evidence_url",
        "note",
    ],
    "memberships": ["entity_id", "node_code", "status", "evidence", "evidence_url", "effective_from", "effective_to"],
    "aliases": ["entity_id", "text", "context", "kind"],
    "relations": ["parent_id", "child_id", "kind", "effective_from", "effective_to", "evidence_url"],
    "listings": [
        "entity_id",
        "exchange",
        "symbol",
        "isin",
        "board",
        "instrument",
        "status",
        "effective_from",
        "evidence_url",
    ],
    "observations": [
        "entity_id",
        "metric",
        "scope",
        "geography",
        "frequency",
        "period_end",
        "value",
        "unit",
        "basis",
        "locator",
        "source_name",
        "source_kind",
        "doc_title",
        "url",
        "published_on",
    ],
    "events": [
        "entity_id",
        "node_code",
        "title",
        "category",
        "stage",
        "event_date",
        "published_on",
        "url",
        "source_name",
        "group_key",
    ],
    "statements": [
        "entity_id",
        "speaker",
        "role",
        "quote",
        "said_on",
        "url",
        "locator",
        "metric",
        "scope",
        "target_low",
        "target_high",
        "target_period",
    ],
}
ORDER = list(TABLES)
STAGES = {"proposed", "approved", "started", "completed", "cancelled", "reported"}
CANONICAL = {"count": None, "mass": "tonnes", "money": "inr_crore", "ratio": "percent", "teu": "teu"}


@dataclass
class ImportReport:
    added: dict[str, int] = field(default_factory=dict)
    unchanged: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    def note(self, table: str, new: bool) -> None:
        bucket = self.added if new else self.unchanged
        bucket[table] = bucket.get(table, 0) + 1


def read_csv_text(text: str) -> list[dict[str, str]]:
    return [
        {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        for row in csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    ]


def read_folder(folder: Path) -> dict[str, list[dict[str, str]]]:
    return {
        name: read_csv_text((folder / f"{name}.csv").read_text(encoding="utf-8"))
        for name in ORDER
        if (folder / f"{name}.csv").exists()
    }


def read_workbook(content: bytes) -> dict[str, list[dict[str, str]]]:
    """Read an XLSX pack. Formulas are ignored; only stored values are used."""
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    tables = {}
    for sheet in book.worksheets:
        name = sheet.title.strip().lower()
        if name not in TABLES:
            continue
        rows = sheet.iter_rows(values_only=True)
        header = [str(c or "").strip() for c in next(rows, [])]
        tables[name] = [
            {
                h: ("" if v is None else v.date().isoformat() if isinstance(v, datetime) else str(v).strip())
                for h, v in zip(header, row, strict=False)
            }
            for row in rows
            if any(v is not None for v in row)
        ]
    return tables


def _date(value: str) -> date | None:
    return date.fromisoformat(value) if value else None


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", key_of(text)).strip("-")[:60] or "source"


def check_url(url: str) -> str:
    if url and urlparse(url).scheme not in {"http", "https"}:
        raise ValueError(f"only http and https links are accepted: {url!r}")
    return url


def ensure_source(session: Session, name: str, kind: str, url: str, cadence_days: int = 92) -> Source:
    source_id = _slug(name)
    source = session.get(Source, source_id)
    if source is None:
        host = urlparse(url)
        source = Source(
            id=source_id,
            name=name,
            publisher=name,
            url=f"{host.scheme}://{host.netloc}" if url else "",
            kind=kind,
            cadence_days=cadence_days,
            licence_note="Short factual figures cited with a link. The original page is not copied.",
        )
        session.add(source)
        session.flush()
    return source


def ensure_document(
    session: Session,
    source: Source,
    *,
    title: str,
    url: str,
    published: date,
    origin: str,
    period_end: date | None = None,
    checksum: str = "",
    quality: str = "verified",
    release_rule: str = RELEASE_RULE,
    retrieved_at: datetime | None = None,
) -> tuple[Document, bool]:
    """Idempotent. The same URL with a new checksum becomes a new version."""
    now = utcnow()
    versions = list(
        session.scalars(
            select(Document).where(Document.source_id == source.id, Document.url == url).order_by(Document.version)
        )
    )
    for document in versions:
        if document.checksum == checksum:
            return document, False
    document = Document(
        source_id=source.id,
        title=title[:500],
        url=url,
        period_end=period_end,
        published_on=published,
        # A silently replaced file is only known from the moment it was seen.
        release_at=iso_utc(end_of_day_ist(published)) if not versions else now,
        release_rule=release_rule if not versions else "Changed file at the same address: counted from first sight.",
        first_seen_at=retrieved_at or now,
        retrieved_at=retrieved_at or now,
        checksum=checksum,
        version=len(versions) + 1,
        supersedes_id=versions[-1].id if versions else None,
        origin=origin,
        quality=quality,
    )
    session.add(document)
    session.flush()
    return document, True


class PackImporter:
    def __init__(self, session: Session, actor: str, origin: str = "user_import"):
        self.session, self.actor, self.origin = session, actor, origin
        self.report = ImportReport()

    def run(self, tables: dict[str, list[dict[str, str]]]) -> ImportReport:
        for name in tables:
            if name not in TABLES:
                self.report.errors.append(f"{name}: unknown table; expected one of {', '.join(ORDER)}")
        for name in ORDER:
            rows = tables.get(name) or []
            required = set(TABLES[name])
            if rows and (missing := required - set(rows[0])):
                self.report.errors.append(f"{name}: missing columns {', '.join(sorted(missing))}")
                continue
            handler = getattr(self, f"_{name}")
            for number, row in enumerate(rows, start=2):
                try:
                    with self.session.begin_nested():
                        self.report.note(name, handler(row))
                except (ValueError, UnitError, KeyError) as exc:
                    self.report.errors.append(f"{name} row {number}: {exc}")
        audit(
            self.session,
            self.actor,
            "import_pack",
            self.origin,
            added=self.report.added,
            unchanged=self.report.unchanged,
            errors=self.report.errors[:50],
        )
        return self.report

    # -- helpers
    def _entity(self, entity_id: str) -> Entity:
        entity = self.session.get(Entity, entity_id)
        if entity is None:
            raise ValueError(f"unknown entity {entity_id!r}; add it to the entities table")
        return entity

    def _node(self, code: str) -> str:
        if not self.session.scalar(select(IndustryNode.id).where(IndustryNode.code == code)):
            raise ValueError(f"unknown industry {code!r}; add it to the industries table")
        return code

    # -- tables
    def _industries(self, row) -> bool:
        if not row["code"] or not row["name"]:
            raise ValueError("code and name are required")
        existing = self.session.scalar(
            select(IndustryNode).where(
                IndustryNode.scheme == row["scheme"],
                IndustryNode.version == row["version"],
                IndustryNode.code == row["code"],
            )
        )
        if existing:
            existing.profile = row["profile"] or "generic"
            existing.coverage_note = row["coverage_note"]
            return False
        self.session.add(
            IndustryNode(
                scheme=row["scheme"] or "research",
                version=row["version"] or "user",
                code=row["code"],
                name=row["name"],
                level=row["level"] or "peer_group",
                parent_code=row["parent_code"] or None,
                profile=row["profile"] or "generic",
                coverage_note=row["coverage_note"],
            )
        )
        return True

    def _entities(self, row) -> bool:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,79}", row["id"]):
            raise ValueError(f"id {row['id']!r} must be lower-case letters, digits and hyphens")
        if not row["name"]:
            raise ValueError("name is required")
        entity = self.session.get(Entity, row["id"])
        new = entity is None
        if new:
            entity = Entity(id=row["id"], name=row["name"], entity_type=row["entity_type"] or "company")
            self.session.add(entity)
        elif entity.name != row["name"]:
            self._alias(entity.id, entity.name, "", "legacy")
            entity.name = row["name"]
        entity.ownership = row["ownership"] or entity.ownership or "unknown"
        entity.geography = row["geography"] or "India"
        entity.status = row["status"] or "active"
        entity.effective_from, entity.effective_to = _date(row["effective_from"]), _date(row["effective_to"])
        entity.note = row["note"]
        self.session.flush()
        self._alias(entity.id, entity.name, "", "name")
        if row["node_code"]:
            self._memberships(
                {
                    "entity_id": entity.id,
                    "node_code": row["node_code"],
                    "status": row["membership_status"],
                    "evidence": row["evidence"],
                    "evidence_url": row["evidence_url"],
                    "effective_from": row["effective_from"],
                    "effective_to": row["effective_to"],
                }
            )
        return new

    def _memberships(self, row) -> bool:
        self._entity(row["entity_id"])
        status = row["status"] or "review"
        if status == "verified" and not row["evidence_url"]:
            status = "review"  # membership needs evidence
        check_url(row["evidence_url"])
        evidence = f"{row['evidence']} | {row['evidence_url']}" if row["evidence_url"] else row["evidence"]
        existing = self.session.scalar(
            select(Membership).where(
                Membership.entity_id == row["entity_id"], Membership.node_code == self._node(row["node_code"])
            )
        )
        if existing:
            existing.status, existing.evidence = status, evidence
            return False
        self.session.add(
            Membership(
                entity_id=row["entity_id"],
                node_code=row["node_code"],
                status=status,
                evidence=evidence,
                effective_from=_date(row["effective_from"]),
                effective_to=_date(row["effective_to"]),
                known_from=utcnow(),
            )
        )
        if status == "review":
            self.session.add(
                ReviewItem(
                    kind="membership",
                    subject=f"{row['entity_id']} in {row['node_code']}",
                    detail=row["evidence"] or "No evidence supplied.",
                    created_at=utcnow(),
                )
            )
        return True

    def _alias(self, entity_id: str, text: str, context: str, kind: str) -> bool:
        key = key_of(text)
        if not key:
            raise ValueError("alias text is empty")
        if self.session.scalar(
            select(Alias.id).where(Alias.entity_id == entity_id, Alias.key == key, Alias.context == context)
        ):
            return False
        self.session.add(Alias(entity_id=entity_id, text=text, key=key, context=context, kind=kind))
        self.session.flush()
        return True

    def _aliases(self, row) -> bool:
        self._entity(row["entity_id"])
        return self._alias(row["entity_id"], row["text"], row["context"], row["kind"] or "alias")

    def _relations(self, row) -> bool:
        self._entity(row["parent_id"]), self._entity(row["child_id"])
        if self.session.scalar(
            select(Relation.id).where(
                Relation.parent_id == row["parent_id"],
                Relation.child_id == row["child_id"],
                Relation.kind == row["kind"],
            )
        ):
            return False
        self.session.add(
            Relation(
                parent_id=row["parent_id"],
                child_id=row["child_id"],
                kind=row["kind"],
                effective_from=_date(row["effective_from"]),
                effective_to=_date(row["effective_to"]),
                evidence_url=check_url(row["evidence_url"]),
            )
        )
        return True

    def _listings(self, row) -> bool:
        self._entity(row["entity_id"])
        if row["exchange"] not in {"NSE", "BSE"}:
            raise ValueError("exchange must be NSE or BSE")
        if not row["evidence_url"]:
            raise ValueError("a listing needs an exchange record as evidence_url")
        if row["isin"] and not re.fullmatch(r"IN[A-Z0-9]{10}", row["isin"]):
            raise ValueError(f"not an Indian ISIN: {row['isin']!r}")
        existing = self.session.scalar(
            select(Listing).where(
                Listing.exchange == row["exchange"],
                Listing.symbol == row["symbol"],
                Listing.entity_id == row["entity_id"],
            )
        )
        if existing:
            existing.status = row["status"] or existing.status
            return False
        self.session.add(
            Listing(
                entity_id=row["entity_id"],
                exchange=row["exchange"],
                symbol=row["symbol"],
                isin=row["isin"] or None,
                board=row["board"] or "main",
                instrument=row["instrument"] or "equity",
                status=row["status"] or "listed",
                effective_from=_date(row["effective_from"]),
                evidence_url=check_url(row["evidence_url"]),
            )
        )
        return True

    def _document(self, row, published: date) -> Document:
        if not row["url"]:
            raise ValueError("url is required: every figure needs a source")
        kind = row.get("source_kind") or "user"
        source = ensure_source(self.session, row["source_name"], kind, check_url(row["url"]))
        quality = (
            "secondary"
            if kind == "press"
            else "verified"
            if kind in {"regulator", "issuer", "ministry"}
            else "fixture"
            if kind == "fixture"
            else "user_supplied"
        )
        document, new = ensure_document(
            self.session,
            source,
            title=row["doc_title"],
            url=row["url"],
            published=published,
            origin=self.origin,
            period_end=None,
            quality=quality,
        )
        if new:
            source.last_success_at = max(filter(None, [source.last_success_at, document.retrieved_at]))
        return document

    def _observations(self, row) -> bool:
        entity = self._entity(row["entity_id"])
        value = parse_number(row["value"])
        if value is None:
            raise ValueError("value is empty; leave the row out when a figure is not reported")
        unit = row["unit"]
        if unit not in SCALES:
            raise ValueError(f"unknown unit {unit!r}")
        family = SCALES[unit][0]
        target = CANONICAL[family] or (
            "subscriptions" if "subscriber" in row["metric"] or "m2m" in row["metric"] else "count"
        )
        if unit == "inr":
            target = "inr"
        published, period = _date(row["published_on"]), _date(row["period_end"])
        if not published or not period:
            raise ValueError("published_on and period_end are required (YYYY-MM-DD)")
        if published < period and row["basis"] != "guidance":
            raise ValueError("published before the period ended")
        document = self._document(row, published)
        return add_observation(
            self.session,
            document,
            entity.id,
            row["metric"],
            row["scope"] or "reported",
            row["geography"] or "All India",
            row["frequency"] or "quarterly",
            period,
            convert(value, unit, target),
            target,
            raw=row["value"],
            raw_unit=unit,
            basis=row["basis"] or "reported",
            locator=row["locator"],
        )

    def _events(self, row) -> bool:
        if row["stage"] not in STAGES:
            raise ValueError(f"stage must be one of {', '.join(sorted(STAGES))}")
        if row["entity_id"]:
            self._entity(row["entity_id"])
        published = _date(row["published_on"])
        if self.session.scalar(select(Event.id).where(Event.url == row["url"], Event.title == row["title"])):
            return False
        official = (urlparse(row["url"]).hostname or "").endswith((".gov.in", ".rbi.org.in"))
        self.session.add(
            Event(
                quality="official" if official else "secondary",
                entity_id=row["entity_id"] or None,
                node_code=self._node(row["node_code"]),
                title=row["title"],
                category=row["category"],
                stage=row["stage"],
                event_date=_date(row["event_date"]),
                published_on=published,
                release_at=iso_utc(end_of_day_ist(published)),
                url=check_url(row["url"]),
                source_name=row["source_name"],
                group_key=row["group_key"] or _slug(row["title"]),
            )
        )
        source = ensure_source(self.session, row["source_name"], "regulator" if official else "press", row["url"])
        document, _ = ensure_document(
            self.session,
            source,
            title=row["title"],
            url=row["url"],
            published=published,
            origin=self.origin,
            quality="verified" if official else "secondary",
        )
        self.session.add(
            Passage(
                document_id=document.id,
                entity_id=row["entity_id"] or None,
                node_code=row["node_code"],
                text=f"{row['title']}. Status: {row['stage']}.",
                heading="Development",
                voice="publisher",
                release_at=document.release_at,
            )
        )
        return True

    def _statements(self, row) -> bool:
        self._entity(row["entity_id"])
        if len(row["quote"].split()) > 40:
            raise ValueError("quotations are limited to 40 words")
        said = _date(row["said_on"])
        if self.session.scalar(
            select(Statement.id).where(Statement.entity_id == row["entity_id"], Statement.quote == row["quote"])
        ):
            return False
        low, high = parse_number(row["target_low"]), parse_number(row["target_high"])
        release = iso_utc(end_of_day_ist(said))
        self.session.add(
            Statement(
                entity_id=row["entity_id"],
                speaker=row["speaker"],
                role=row["role"],
                quote=row["quote"],
                said_on=said,
                release_at=release,
                url=check_url(row["url"]),
                locator=row["locator"],
                metric=row["metric"] or None,
                scope=row["scope"],
                target_low=low,
                target_high=high,
                target_period=_date(row["target_period"]),
            )
        )
        node = self.session.scalar(select(Membership.node_code).where(Membership.entity_id == row["entity_id"]))
        source = ensure_source(self.session, row["speaker"] + " (management)", "issuer", row["url"])
        document, _ = ensure_document(
            self.session,
            source,
            title=f"Statement by {row['speaker']}",
            url=row["url"],
            published=said,
            origin=self.origin,
        )
        self.session.add(
            Passage(
                document_id=document.id,
                entity_id=row["entity_id"],
                node_code=node or "",
                text=f"{row['speaker']}, {row['role']}: “{row['quote']}”",
                heading="Management",
                voice="management",
                release_at=release,
            )
        )
        return True


def add_observation(
    session: Session,
    document: Document,
    entity_id: str,
    metric: str,
    scope: str,
    geography: str,
    frequency: str,
    period_end: date,
    value: Decimal,
    unit: str,
    *,
    raw: str = "",
    raw_unit: str = "",
    basis: str = "reported",
    locator: str = "",
) -> bool:
    existing = session.scalar(
        select(Observation).where(
            Observation.entity_id == entity_id,
            Observation.metric == metric,
            Observation.scope == scope,
            Observation.geography == geography,
            Observation.period_end == period_end,
            Observation.document_id == document.id,
        )
    )
    if existing:
        if existing.value != value:
            raise ValueError(f"{entity_id} {metric} {period_end}: the same document already gives {existing.value}")
        return False
    session.add(
        Observation(
            entity_id=entity_id,
            metric=metric,
            scope=scope,
            geography=geography,
            frequency=frequency,
            period_end=period_end,
            value=value,
            unit=unit,
            raw_value=raw,
            raw_unit=raw_unit,
            basis=basis,
            document_id=document.id,
            locator=locator,
            release_at=document.release_at,
            quality=document.quality,
        )
    )
    return True


def import_folder(session: Session, folder: Path, actor: str, origin: str) -> ImportReport:
    return PackImporter(session, actor, origin).run(read_folder(folder))


def merge_reports(reports: Iterable[ImportReport]) -> ImportReport:
    total = ImportReport()
    for report in reports:
        for name in ("added", "unchanged"):
            for table, count in getattr(report, name).items():
                getattr(total, name)[table] = getattr(total, name).get(table, 0) + count
        total.errors += report.errors
    return total
