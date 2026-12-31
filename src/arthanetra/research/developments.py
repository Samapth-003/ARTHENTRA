"""What changed, what management said, and where sources disagree."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from ..catalogue.service import descendants, participants
from ..metrics.registry import get_registry
from ..metrics.series import points
from ..models import Document, Entity, Event, Observation, Source, Statement
from ..timeutil import as_cutoff, iso_utc, period_label

WINDOWS = (7, 30, 90)


def _day(as_of: date | datetime | None) -> date:
    return as_cutoff(as_of).date()


def timeline(
    session: Session, code: str, days: int = 90, as_of=None, entity_ids: list[str] | None = None
) -> list[dict]:
    """One row per real-world event. Repeat reports are grouped; the newest version is shown."""
    today = _day(as_of)
    members = [p.entity.id for p in participants(session, code, as_of)]
    query = (
        select(Event)
        .where(
            # An event is filed under one group, but its company can belong to several.
            Event.node_code.in_(descendants(session, code)) | Event.entity_id.in_(members),
            Event.release_at <= iso_utc(as_cutoff(as_of)),
            Event.published_on >= today - timedelta(days=days),
        )
        .order_by(Event.release_at)
    )
    if entity_ids is not None:
        query = query.where((Event.entity_id.in_(entity_ids)) | (Event.entity_id.is_(None)))
    groups: dict[str, list[Event]] = defaultdict(list)
    for item in session.scalars(query):
        groups[item.group_key or f"event-{item.id}"].append(item)
    names = dict(session.execute(select(Entity.id, Entity.name)).all())
    rows = []
    for items in groups.values():
        newest = items[-1]
        age = (today - newest.published_on).days
        rows.append(
            {
                "event_id": newest.id,
                "title": newest.title,
                "company": names.get(newest.entity_id, "Whole industry"),
                "entity_id": newest.entity_id,
                "category": newest.category,
                "stage": newest.stage,
                "event_date": newest.event_date.isoformat() if newest.event_date else None,
                "published_on": newest.published_on.isoformat(),
                "age_days": age,
                "window": next((w for w in WINDOWS if age <= w), days),
                "source": newest.source_name,
                "url": newest.url,
                "quality": newest.quality,
                "reports": len(items),
                "corrected": any(i.corrects_id for i in items),
            }
        )
    return sorted(rows, key=lambda r: (r["published_on"], r["event_id"]), reverse=True)


def statements(session: Session, code: str, as_of=None, entity_ids: list[str] | None = None) -> list[dict]:
    """Attributed quotations. Guidance is compared with the published actual when it exists."""
    ids = entity_ids or [p.entity.id for p in participants(session, code, as_of)]
    names = dict(session.execute(select(Entity.id, Entity.name)).all())
    out = []
    for s in session.scalars(
        select(Statement)
        .where(Statement.entity_id.in_(ids), Statement.release_at <= iso_utc(as_cutoff(as_of)))
        .order_by(Statement.said_on.desc())
    ):
        check = {"status": "no measurable target", "note": "The statement gives no figure with a deadline."}
        if s.metric and s.target_period and (s.target_low is not None or s.target_high is not None):
            point = points(session, s.metric, [s.entity_id], as_of=as_of).get(s.entity_id, {}).get(s.target_period)
            if point is None:
                check = {"status": "pending", "note": f"Actual for {s.target_period:%b %Y} is not published yet."}
            elif s.scope and point.scope != s.scope:
                check = {"status": "not comparable", "note": "The published figure uses a different scope."}
            else:
                low, high = s.target_low, s.target_high
                ok = (low is None or point.value >= low) and (high is None or point.value <= high)
                check = {
                    "status": "within guidance" if ok else "outside guidance",
                    "actual": str(point.value),
                    "source": point.source(),
                    "note": "",
                }
        out.append(
            {
                "company": names[s.entity_id],
                "entity_id": s.entity_id,
                "speaker": s.speaker,
                "role": s.role,
                "quote": s.quote,
                "said_on": s.said_on.isoformat(),
                "url": s.url,
                "locator": s.locator,
                "scope": s.scope,
                "check": check,
            }
        )
    return out


def whats_new(session: Session, days: int = 7, as_of=None, code: str | None = None) -> dict:
    """Releases with figures, and headlines, by the day they were published. ``code`` keeps one group."""
    today = _day(as_of)
    start, cutoff = today - timedelta(days=days - 1), iso_utc(as_cutoff(as_of))
    members = {p.entity.id for p in participants(session, code, as_of)} if code else None
    figures = (
        select(
            Document.title, Document.url, Document.published_on, Document.period_end, Source.publisher, Source.kind,
            Document.release_rule, Observation.entity_id, Observation.metric,
            Observation.period_end.label("figure_for"), Observation.geography,
        )
        .join(Observation, Observation.document_id == Document.id)
        .join(Source, Source.id == Document.source_id)
        .where(Document.release_at <= cutoff, Document.published_on.is_not(None))
    )  # fmt: skip
    if members is not None:
        figures = figures.where(Observation.entity_id.in_(members))
    names = dict(session.execute(select(Entity.id, Entity.name)).all())
    found = session.execute(figures.where(Document.published_on >= start)).all()
    releases: dict[tuple, dict] = {}
    for title, url, day, period, publisher, kind, rule, entity_id, *figure in found:
        # One file can be on record twice, once read by hand and once by the parser.
        row = releases.setdefault(
            (day, url),
            {"title": title, "url": url, "publisher": publisher, "kind": kind, "figures": set(), "companies": set()},
        )
        row["period_end"] = period.isoformat() if period else None
        row["day_estimated"] = "deadline" in rule
        row["figures"].add((entity_id, *figure))
        row["companies"].add(names[entity_id])
    by_day: dict[date, dict] = defaultdict(lambda: {"releases": [], "news": []})
    for (day, _), row in releases.items():
        by_day[day]["releases"].append(row | {"figures": len(row["figures"]), "companies": sorted(row["companies"])})
    events = select(Event).where(Event.release_at <= cutoff)
    if members is not None:
        events = events.where(Event.entity_id.in_(members) | Event.node_code.in_(descendants(session, code)))
    for item in session.scalars(events.where(Event.published_on >= start)):
        by_day[item.published_on]["news"].append(
            {
                "title": item.title,
                "url": item.url,
                "company": names.get(item.entity_id, "Whole industry"),
                "source": item.source_name,
                "category": item.category,
            }
        )
    newest = max(
        filter(
            None,
            (
                session.scalar(select(func.max(figures.subquery().c.published_on))),
                session.scalar(select(func.max(events.subquery().c.published_on))),
            ),
        ),
        default=None,
    )
    out = []
    for day in sorted(by_day, reverse=True):
        item = by_day[day]
        item["releases"].sort(key=lambda r: (-r["figures"], r["title"]))
        item["news"].sort(key=lambda r: (r["company"], r["title"]))
        out.append({"day": day.isoformat(), **item})
    return {
        "from": start.isoformat(),
        "to": today.isoformat(),
        "newest": newest.isoformat() if newest else None,
        "days": out,
    }


def disagreements(session: Session, code: str, as_of=None, limit: int = 50) -> dict:
    """Different sources giving different figures, kept apart from a publisher's own restatements."""
    ids = [p.entity.id for p in participants(session, code, as_of)]
    names = dict(session.execute(select(Entity.id, Entity.name)).all())
    groups: dict[tuple, list[Observation]] = defaultdict(list)
    for o in session.scalars(
        select(Observation)
        .options(joinedload(Observation.document))
        .where(
            Observation.entity_id.in_(ids),
            Observation.geography == "All India",
            Observation.release_at <= iso_utc(as_cutoff(as_of)),
        )
        .order_by(Observation.release_at, Observation.id)
    ):
        groups[(o.entity_id, o.metric, o.scope, o.period_end)].append(o)
    conflicts, restated = [], []
    for (entity_id, metric, scope, period), items in groups.items():
        if len({i.value for i in items}) < 2:
            continue
        first, last = items[0], items[-1]
        row = {
            "company": names[entity_id],
            "metric": metric,
            "scope": scope,
            "period": period.isoformat(),
            "first": str(first.value),
            "latest": str(last.value),
            "difference": str(last.value - first.value),
            "first_source": first.document.title,
            "first_url": first.document.url,
            "latest_source": last.document.title,
            "latest_url": last.document.url,
        }
        (restated if len({i.document.source_id for i in items}) == 1 else conflicts).append(row)
    key = lambda r: r["period"]  # noqa: E731
    return {
        "conflicts": sorted(conflicts, key=key, reverse=True)[:limit],
        "restatements": sorted(restated, key=key, reverse=True)[:limit],
        "restatement_count": len(restated),
    }


def freshness(session: Session, code: str, profile_key: str, as_of=None) -> list[dict]:
    """The newest figure for every measure of a group, and how old it is."""
    profile = get_registry().profile(profile_key)
    ids = [p.entity.id for p in participants(session, code, as_of)]
    today = _day(as_of)
    out = []
    for metric in profile.metrics.values():
        data = points(session, metric.key, ids, as_of=as_of)
        newest = [max(s) for s in data.values()]
        released = max((p.release_at for s in data.values() for p in s.values()), default=None)
        out.append(
            {
                "metric": metric.key,
                "label": metric.label,
                "companies": len(data),
                "participants": len(ids),
                "figures": sum(len(s) for s in data.values()),
                "latest_period": period_label(max(newest), metric.frequency) if newest else None,
                "latest_release": released.date().isoformat() if released else None,
                "days_since_release": (today - released.date()).days if released else None,
            }
        )
    return out


def documents(session: Session, limit: int = 100) -> list[dict]:
    return [
        {
            "id": d.id,
            "title": d.title,
            "url": d.url,
            "published_on": str(d.published_on or ""),
            "origin": d.origin,
            "version": d.version,
            "quality": d.quality,
            "sha256": d.checksum,
        }
        for d in session.scalars(select(Document).order_by(Document.release_at.desc()).limit(limit))
    ]
