"""What the catalogue holds, and what it does not know."""

from __future__ import annotations

from datetime import date

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import audit, utcnow
from ..metrics.compare import eligible
from ..metrics.registry import get_registry
from ..metrics.series import points
from ..models import (
    Alias,
    Document,
    Entity,
    IndustryNode,
    Listing,
    Membership,
    Observation,
    PeerSet,
    Relation,
    ReviewItem,
    Source,
)
from .service import node, participants, quote_policy

UNKNOWN_TOTAL = "Unknown. No source gives a complete count, so this is not a list of every company in India."


def tree(session: Session) -> list[dict]:
    """Every industry node with the number of discovered participants directly in it."""
    counts = dict(
        session.execute(
            select(Membership.node_code, func.count(func.distinct(Membership.entity_id))).group_by(Membership.node_code)
        ).all()
    )
    nodes = list(session.scalars(select(IndustryNode).order_by(IndustryNode.scheme, IndustryNode.code)))
    children: dict[str | None, list[IndustryNode]] = {}
    for n in nodes:
        children.setdefault(n.parent_code, []).append(n)

    def total(code: str) -> int:
        return counts.get(code, 0) + sum(total(c.code) for c in children.get(code, []))

    return [
        {
            "code": n.code,
            "name": n.name,
            "level": n.level,
            "parent": n.parent_code,
            "scheme": n.scheme,
            "version": n.version,
            "profile": n.profile,
            "participants": total(n.code),
            "note": n.coverage_note,
        }
        for n in nodes
    ]


def coverage(session: Session, code: str, as_of: date | None = None) -> dict:
    """The coverage panel for one industry. Unknown totals stay unknown."""
    item = node(session, code)
    if item is None:
        raise KeyError(f"unknown industry {code!r}")
    profile = get_registry().profile(item.profile)
    everyone = participants(session, code, as_of)
    comparable, excluded = eligible(session, profile, code, as_of)
    ids = [p.entity.id for p in everyone]
    with_reports = set(session.scalars(select(Observation.entity_id).where(Observation.entity_id.in_(ids)).distinct()))
    headline = points(session, profile.headline, ids, as_of=as_of)
    spec = profile.forecast
    series = points(session, spec.metric, ids, as_of=as_of) if spec else {}
    listed = set(session.scalars(select(Listing.entity_id).where(Listing.entity_id.in_(ids)).distinct()))
    return {
        "industry": item.name,
        "snapshot_date": str(session.scalar(select(func.max(Document.retrieved_at))) or "")[:10],
        "discovered": len(everyone),
        "verified": sum(p.status == "verified" for p in everyone),
        "in_review": sum(p.status != "verified" for p in everyone),
        "with_figures": len(with_reports),
        "comparable": len(comparable),
        "with_headline_figure": len(set(headline) & {p.entity.id for p in comparable}),
        "with_enough_history": sum(len(s) >= spec.min_history for s in series.values()) if spec else 0,
        "exchange_verified": len(listed),
        "total_in_india": UNKNOWN_TOTAL,
        "excluded": excluded,
        "ownership": {
            o: sum(p.entity.ownership == o for p in everyone) for o in sorted({p.entity.ownership for p in everyone})
        },
        "note": item.coverage_note,
    }


def company(session: Session, entity_id: str, as_of=None) -> dict:
    entity = session.get(Entity, entity_id)
    if entity is None:
        raise KeyError(f"unknown company {entity_id!r}")
    names = dict(session.execute(select(Entity.id, Entity.name)).all())
    nodes = dict(session.execute(select(IndustryNode.code, IndustryNode.name)).all())
    labels = {m.key: (m.label, m.unit) for p in get_registry().profiles.values() for m in p.metrics.values()}
    relations = [
        {
            "kind": r.kind,
            "direction": "owner" if r.child_id == entity_id else "holding",
            "other": names[r.parent_id if r.child_id == entity_id else r.child_id],
            "from": str(r.effective_from or ""),
            "url": r.evidence_url,
        }
        for r in session.scalars(
            select(Relation).where((Relation.parent_id == entity_id) | (Relation.child_id == entity_id))
        )
    ]
    memberships = []
    for m in session.scalars(select(Membership).where(Membership.entity_id == entity_id)):
        text, _, url = m.evidence.partition(" | ")
        memberships.append(
            {
                "code": m.node_code,
                "name": nodes.get(m.node_code, m.node_code),
                "status": m.status,
                "evidence": text,
                "url": url,
            }
        )
    metrics = []
    for (key,) in session.execute(
        select(Observation.metric)
        .where(Observation.entity_id == entity_id, Observation.geography == "All India")
        .distinct()
    ):
        known = points(session, key, [entity_id], as_of=as_of).get(entity_id)
        if not known:
            continue
        latest = max(known.values(), key=lambda p: p.period_end)
        label, _ = labels.get(key, (key.replace("_", " "), ""))
        metrics.append(
            {
                "metric": key,
                "label": label,
                "value": str(latest.value),
                "unit": latest.unit,
                "period_end": str(latest.period_end),
                "source": latest.source(),
            }
        )
    return {
        "id": entity.id,
        "name": entity.name,
        "entity_type": entity.entity_type,
        "ownership": entity.ownership,
        "cin": entity.cin,
        "status": entity.status,
        "geography": entity.geography,
        "note": entity.note,
        "aliases": sorted(
            {
                a.text
                for a in session.scalars(select(Alias).where(Alias.entity_id == entity_id, Alias.kind != "misspelling"))
            }
            - {entity.name}
        ),
        "listings": [
            {"exchange": x.exchange, "symbol": x.symbol, "isin": x.isin, "board": x.board, "status": x.status}
            for x in entity.listings
        ],
        "relations": relations,
        "memberships": memberships,
        "metrics": sorted(metrics, key=lambda m: m["label"]),
        "market": quote_policy(session, entity_id),
    }


def sources(session: Session) -> list[dict]:
    now = utcnow()
    out = []
    for s in session.scalars(select(Source).order_by(Source.name)):
        documents, newest = session.execute(
            select(func.count(Document.id), func.max(Document.release_at)).where(Document.source_id == s.id)
        ).one()
        age = (now - newest).days if newest else None
        out.append(
            {
                "id": s.id,
                "name": s.name,
                "publisher": s.publisher,
                "kind": s.kind,
                "url": s.url,
                "documents": documents,
                "newest_release": str(newest)[:10] if newest else None,
                "stale": age is not None and age > s.cadence_days * 1.6,
                "last_success": str(s.last_success_at or "")[:16] or None,
                "last_error": s.last_error,
            }
        )
    return out


def listed(session: Session, text: str = "", sector: str = "", board: str = "") -> dict:
    """Every listed instrument on file, with the official sector where a source states one."""
    nodes = {n.code: n for n in session.scalars(select(IndustryNode).where(IndustryNode.scheme == "official"))}

    def top(code: str) -> str:
        while nodes[code].level != "sector" and nodes[code].parent_code in nodes:
            code = nodes[code].parent_code
        return nodes[code].name

    sectors = {
        m.entity_id: top(m.node_code)
        for m in session.scalars(select(Membership).where(Membership.node_code.in_(nodes)))
    }
    wanted = text.strip().lower()
    rows = [
        {
            "entity_id": e.id,
            "name": e.name,
            "exchange": x.exchange,
            "symbol": x.symbol,
            "isin": x.isin,
            "board": x.board,
            "listed_on": str(x.effective_from or "") or None,
            "sector": sectors.get(e.id),
        }
        for x, e in session.execute(select(Listing, Entity).join(Entity, Listing.entity_id == Entity.id))
    ]
    companies = {r["entity_id"] for r in rows}
    chosen = [
        r
        for r in rows
        if (not wanted or any(wanted in str(r[k] or "").lower() for k in ("name", "symbol", "isin")))
        and (not sector or (r["sector"] or "Not stated") == sector)
        and (not board or r["board"] == board)
    ]
    return {
        "companies": len(companies),
        "with_sector": len(companies & set(sectors)),
        "sectors": sorted({r["sector"] for r in rows if r["sector"]}) + ["Not stated"],
        "boards": sorted({r["board"] for r in rows}),
        "exchanges": sorted({r["exchange"] for r in rows}),
        "rows": sorted(chosen, key=lambda r: (r["name"].lower(), r["exchange"])),
    }


def peer_sets(session: Session, code: str) -> list[dict]:
    return [
        {"id": p.id, "name": p.name, "members": p.members, "builtin": p.builtin}
        for p in session.scalars(select(PeerSet).where(PeerSet.node_code == code).order_by(PeerSet.id))
    ]


def review_items(session: Session, status: str = "open", limit: int = 200) -> list[dict]:
    return [
        {
            "id": r.id,
            "kind": r.kind,
            "subject": r.subject,
            "detail": r.detail,
            "source": r.source_id,
            "created_at": str(r.created_at)[:16],
            "resolution": r.resolution,
        }
        for r in session.scalars(
            select(ReviewItem).where(ReviewItem.status == status).order_by(ReviewItem.id.desc()).limit(limit)
        )
    ]


def close_review(session: Session, item_id: int, resolution: str, actor: str = "admin") -> None:
    item = session.get(ReviewItem, item_id)
    if item is None:
        raise KeyError(f"no review item {item_id}")
    if not resolution.strip():
        raise ValueError("say how the item was resolved")
    item.status, item.resolution, item.resolved_at = "closed", resolution.strip(), utcnow()
    audit(session, actor, "close_review", item.subject, resolution=item.resolution)
