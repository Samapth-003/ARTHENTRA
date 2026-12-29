"""Finding entities, resolving names, and listing who belongs to a sector."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..models import Alias, Entity, IndustryNode, Listing, Membership, PeerSet, Relation
from ..timeutil import as_cutoff, iso_utc


def key_of(text: str) -> str:
    """Case, accent, punctuation and company-suffix insensitive key."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    plain = plain.replace("&", " and ")
    plain = re.sub(r"[^a-z0-9]+", " ", plain)
    plain = re.sub(r"\b(limited|ltd|pvt|private limited|the)\b", " ", plain)
    return re.sub(r"\s+", " ", plain).strip()


@dataclass(frozen=True)
class Match:
    entity_id: str
    name: str
    matched: str
    kind: str


@dataclass(frozen=True)
class Resolution:
    status: str  # found, ambiguous, not_found
    matches: list[Match]
    question: str | None = None

    @property
    def entity_id(self) -> str | None:
        return self.matches[0].entity_id if self.status == "found" else None


def resolve(session: Session, text: str, context: str = "") -> Resolution:
    """Resolve a typed name to one entity, or say that it is ambiguous.

    Loose names such as "Vi" or the misspelling "Geo" carry a context and resolve only
    inside that sector. When several entities fit, the caller must ask the user.
    """
    key = key_of(text)
    if not key:
        return Resolution("not_found", [])
    from .sectors import family

    context = family(context)
    rows = session.execute(
        select(Entity, Alias.text, Alias.kind, Alias.context).join(Alias).where(Alias.key == key)
    ).all()
    found: dict[str, Match] = {}
    for entity, alias, kind, alias_context in rows:
        if alias_context and alias_context != context:
            continue
        found.setdefault(entity.id, Match(entity.id, entity.name, alias, kind))
    for entity in session.scalars(select(Entity)):
        if key_of(entity.name) == key:
            found[entity.id] = Match(entity.id, entity.name, entity.name, "name")
    matches = sorted(found.values(), key=lambda m: m.name)
    exact = [m for m in matches if m.kind == "name"]
    if len(exact) == 1:
        return Resolution("found", exact)
    if len(matches) == 1:
        return Resolution("found", matches)
    if matches:
        names = " or ".join(m.name for m in matches)
        return Resolution("ambiguous", matches, f"“{text}” could mean {names}. Which one do you mean?")
    return Resolution("not_found", [])


def search(session: Session, text: str, limit: int = 25) -> list[dict]:
    """Search names, aliases, symbols and ISINs."""
    key = key_of(text)
    if not key:
        return []
    results: dict[str, dict] = {}
    entities = {e.id: e for e in session.scalars(select(Entity))}
    for alias in session.scalars(select(Alias).where(Alias.key.contains(key))):
        entity = entities[alias.entity_id]
        rank = 0 if alias.key == key else 1 if alias.key.startswith(key) else 2
        current = results.get(entity.id)
        if current is None or rank < current["rank"]:
            results[entity.id] = {
                "entity_id": entity.id,
                "name": entity.name,
                "type": entity.entity_type,
                "matched": alias.text,
                "rank": rank,
            }
    symbol = text.strip().upper()
    for listing in session.scalars(select(Listing).where(or_(Listing.symbol == symbol, Listing.isin == symbol))):
        entity = entities[listing.entity_id]
        results[entity.id] = {
            "entity_id": entity.id,
            "name": entity.name,
            "type": entity.entity_type,
            "matched": f"{listing.exchange}:{listing.symbol}",
            "rank": 0,
        }
    ordered = sorted(results.values(), key=lambda r: (r["rank"], r["name"]))[:limit]
    return ordered


def node(session: Session, code: str) -> IndustryNode | None:
    return session.scalar(select(IndustryNode).where(IndustryNode.code == code).order_by(IndustryNode.id.desc()))


def descendants(session: Session, code: str) -> list[str]:
    """The node and everything below it, official or research."""
    children: dict[str | None, list[str]] = {}
    for item, parent in session.execute(select(IndustryNode.code, IndustryNode.parent_code)):
        children.setdefault(parent, []).append(item)
    out, stack = [], [code]
    while stack:
        current = stack.pop()
        if current not in out:
            out.append(current)
            stack += children.get(current, [])
    return out


@dataclass(frozen=True)
class Participant:
    entity: Entity
    status: str
    evidence: str
    evidence_url: str
    node_code: str


def participants(
    session: Session,
    code: str,
    as_of: date | datetime | None = None,
    include_review: bool = True,
) -> list[Participant]:
    """Members of a node on a date, using only memberships known by that date.

    ``as_of`` restricts both when a membership was in effect and when it became known.
    Participants known only from a present-day list therefore drop out of an earlier
    view, which is what exposes survivor bias.
    """
    codes = descendants(session, code)
    query = (
        select(Membership, Entity)
        .join(Entity, Entity.id == Membership.entity_id)
        .where(Membership.node_code.in_(codes))
    )
    if as_of is not None:
        moment = as_cutoff(as_of)
        day = moment.date()
        query = query.where(
            Membership.known_from <= iso_utc(moment),
            or_(Membership.effective_from.is_(None), Membership.effective_from <= day),
            or_(Membership.effective_to.is_(None), Membership.effective_to >= day),
        )
    if not include_review:
        query = query.where(Membership.status == "verified")
    seen: dict[str, Participant] = {}
    for membership, entity in session.execute(query.order_by(Entity.name)):
        text, _, url = membership.evidence.partition(" | ")
        seen.setdefault(entity.id, Participant(entity, membership.status, text, url, membership.node_code))
    return list(seen.values())


def facilities(session: Session) -> dict[str, str]:
    """Every facility and the port or company that already counts it."""
    return dict(
        session.execute(select(Relation.child_id, Relation.parent_id).where(Relation.kind == "facility_of")).all()
    )


def quote_policy(session: Session, entity_id: str) -> dict:
    """Market context for one entity. A parent's price is never offered instead."""
    from ..models import Quote

    listings = list(session.scalars(select(Listing).where(Listing.entity_id == entity_id, Listing.status == "listed")))
    owners = [
        r for r in session.scalars(select(Relation).where(Relation.child_id == entity_id, Relation.kind == "owns"))
    ]
    if not listings:
        entity = session.get(Entity, entity_id)
        known_listed = (
            "listed" in (entity.note or "").lower() and "not listed" not in entity.note.lower() and not owners
        )
        parent = session.get(Entity, owners[0].parent_id).name if owners else None
        return {
            "status": "no_direct_quote",
            "label": "Listing not verified yet" if known_listed else "No direct listed quote",
            "note": f"{parent} is a separate entity. Its share price is not shown here."
            if parent
            else "No exchange record has been imported for this entity.",
        }
    quote = session.scalar(
        select(Quote).where(Quote.listing_id.in_([x.id for x in listings])).order_by(Quote.quoted_at.desc())
    )
    base = {"listings": [{"exchange": x.exchange, "symbol": x.symbol, "isin": x.isin} for x in listings]}
    if quote is None:
        return {"status": "listed_no_quote", "label": "Listed. No licensed quote imported.", "note": "", **base}
    return {
        "status": "quote",
        "label": quote.delay_label,
        "price": str(quote.price),
        "currency": quote.currency,
        "previous_close": str(quote.previous_close) if quote.previous_close is not None else None,
        "quoted_at": quote.quoted_at.isoformat() + "Z",
        "source": quote.source_name,
        "note": "Market price is context only. It is not used in any comparison or forecast.",
        **base,
    }


def save_peer_set(
    session: Session, name: str, node_code: str, members: list[str], now: datetime, builtin: bool = False
) -> PeerSet:
    known = {p.entity.id for p in participants(session, node_code)}
    unknown = [m for m in members if m not in known]
    if unknown:
        raise ValueError(f"not participants of {node_code}: {', '.join(unknown)}")
    existing = session.scalar(select(PeerSet).where(PeerSet.name == name, PeerSet.node_code == node_code))
    if existing:
        existing.members = members
        return existing
    item = PeerSet(name=name, node_code=node_code, members=members, created_at=now, builtin=builtin)
    session.add(item)
    session.flush()
    return item
