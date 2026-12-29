"""Manual corrections. The original stays; the correction counts only from the moment it is made."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import audit, utcnow
from ..models import AuditEntry, Document, Observation
from .importer import check_url, ensure_source


def correct(
    session: Session,
    *,
    entity_id: str,
    metric: str,
    period_end: date,
    value: Decimal,
    reason: str,
    evidence_url: str,
    geography: str = "All India",
    actor: str = "admin",
) -> int:
    if not reason.strip() or not evidence_url:
        raise ValueError("a correction needs a reason and a link to the evidence")
    original = session.scalar(
        select(Observation)
        .where(
            Observation.entity_id == entity_id,
            Observation.metric == metric,
            Observation.period_end == period_end,
            Observation.geography == geography,
        )
        .order_by(Observation.release_at.desc(), Observation.id.desc())
    )
    if original is None:
        raise KeyError("there is no figure to correct")
    if original.value == value:
        raise ValueError("the new value equals the current one")
    now = utcnow()
    source = ensure_source(session, "Manual corrections", "user", "", 3650)
    document = Document(
        source_id=source.id,
        title=f"Correction: {reason.strip()}"[:500],
        url=check_url(evidence_url),
        period_end=period_end,
        published_on=now.date(),
        release_at=now,
        first_seen_at=now,
        retrieved_at=now,
        release_rule="Counted from the moment the correction was entered.",
        origin="correction",
        checksum=f"{original.id}-{now.isoformat()}"[:64],
        version=1,
        supersedes_id=original.document_id,
    )
    session.add(document)
    session.flush()
    item = Observation(
        entity_id=entity_id,
        metric=metric,
        scope=original.scope,
        geography=geography,
        frequency=original.frequency,
        period_end=period_end,
        value=value,
        unit=original.unit,
        raw_value=str(value),
        raw_unit=original.unit,
        basis="corrected",
        document_id=document.id,
        locator="correction log",
        release_at=now,
        quality="corrected",
    )
    session.add(item)
    session.flush()
    audit(
        session,
        actor,
        "correction",
        f"{entity_id} {metric} {period_end}",
        before=str(original.value),
        after=str(value),
        reason=reason.strip(),
        evidence_url=evidence_url,
    )
    return item.id


def log(session: Session, limit: int = 100, action: str | None = None) -> list[dict]:
    query = select(AuditEntry).order_by(AuditEntry.id.desc()).limit(limit)
    if action:
        query = query.where(AuditEntry.action == action)
    return [
        {"at_utc": str(a.at)[:19], "actor": a.actor, "action": a.action, "subject": a.subject, "detail": a.detail}
        for a in session.scalars(query)
    ]
