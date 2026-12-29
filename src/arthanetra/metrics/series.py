"""Reading observations as they were known at a cutoff."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from ..models import Observation
from ..timeutil import as_cutoff, from_storage, iso_utc


@dataclass(frozen=True)
class Point:
    entity_id: str
    period_end: date
    value: Decimal
    unit: str
    scope: str
    basis: str
    quality: str
    document_id: int
    title: str
    url: str
    locator: str
    published_on: date | None
    release_at: datetime
    raw: str
    raw_unit: str
    checksum: str
    release_rule: str
    revisions: int = 1
    frequency: str = "monthly"

    def source(self) -> dict:
        return {
            "document_id": self.document_id,
            "title": self.title,
            "url": self.url,
            "locator": self.locator,
            "published_on": self.published_on.isoformat() if self.published_on else None,
            "released_at_ist": from_storage(self.release_at).strftime("%d %b %Y %H:%M IST"),
            "release_rule": self.release_rule,
            "raw_value": self.raw,
            "raw_unit": self.raw_unit,
            "scope": self.scope,
            "basis": self.basis,
            "quality": self.quality,
            "checksum": self.checksum,
            "revisions_seen": self.revisions,
        }


def points(
    session: Session,
    metric: str,
    entity_ids: list[str] | None = None,
    geography: str = "All India",
    as_of: date | datetime | None = None,
) -> dict[str, dict[date, Point]]:
    """entity -> period -> the latest value released by the cutoff."""
    query = (
        select(Observation)
        .options(joinedload(Observation.document))
        .where(Observation.metric == metric, Observation.geography == geography)
        .order_by(Observation.release_at, Observation.id)
    )
    if entity_ids is not None:
        query = query.where(Observation.entity_id.in_(entity_ids))
    if as_of is not None:
        query = query.where(Observation.release_at <= iso_utc(as_cutoff(as_of)))
    values: dict[tuple[str, date], list[Observation]] = defaultdict(list)
    for item in session.scalars(query):
        values[(item.entity_id, item.period_end)].append(item)
    out: dict[str, dict[date, Point]] = defaultdict(dict)
    for (entity_id, period), items in values.items():
        # A filing or regulator outranks a press report, and a printed figure outranks one worked out.
        o = max(
            items, key=lambda i: (i.quality != "secondary", i.basis in {"reported", "corrected"}, i.release_at, i.id)
        )
        out[entity_id][period] = Point(
            entity_id,
            period,
            o.value,
            o.unit,
            o.scope,
            o.basis,
            o.quality,
            o.document_id,
            o.document.title,
            o.document.url,
            o.locator,
            o.document.published_on,
            o.release_at,
            o.raw_value,
            o.raw_unit,
            o.document.checksum,
            o.document.release_rule,
            len({i.value for i in items}),
            o.frequency,
        )
    return dict(out)


def vintages(
    session: Session, metric: str, entity_ids: list[str], geography: str = "All India"
) -> dict[str, dict[date, list[tuple[datetime, float]]]]:
    """entity -> period -> every (release time, value), oldest first. Used by backtests."""
    out: dict[str, dict[date, list[tuple[datetime, float]]]] = {}
    for entity_id, period, release, value in session.execute(
        select(Observation.entity_id, Observation.period_end, Observation.release_at, Observation.value)
        .where(Observation.metric == metric, Observation.geography == geography, Observation.entity_id.in_(entity_ids))
        .order_by(Observation.release_at, Observation.id)
    ):
        out.setdefault(entity_id, {}).setdefault(period, []).append((release, float(value)))
    return out
