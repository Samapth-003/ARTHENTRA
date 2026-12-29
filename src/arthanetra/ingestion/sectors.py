"""The sector list in ``config/sectors.yaml``: its groups, its companies and their results.

A company is placed in three ways, and the evidence says which one applied. A placement
is ``verified`` only when an exchange file states an industry that fits the sector.
Everything else stays in review, however likely it looks.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..catalogue.sectors import config
from ..catalogue.service import descendants, key_of
from ..db import utcnow
from ..models import Alias, Entity, IndustryNode, Listing, Membership, ReviewItem
from .importer import add_observation, ensure_document, ensure_source

VERSION = "sector list v1"
# Words that press reports drop or shorten. Used only when the full name finds nothing.
_FILLER = re.compile(
    r"\b(company|corporation|corpn|co|india|of|industries|ind|services|enterprises|and|products|technologies"
    r"|laboratories|labs)\b"
)
KINDS = {"revenue": "revenue", "nii": "net_interest_income", "premium": "premium"}


def store_nodes(session: Session) -> None:
    known = set(session.scalars(select(IndustryNode.code)))
    for item in config()["sectors"]:
        if item["code"] not in known:
            session.add(
                IndustryNode(
                    scheme="research",
                    version=VERSION,
                    code=item["code"],
                    name=item["name"],
                    level="peer_group",
                    parent_code=None,  # outside the official tree, so nobody is counted twice there
                    profile=item["profile"],
                    coverage_note=item.get("note", "")
                    or "Partial list. A company can belong to more than one sector. Placements in review rest on the "
                    "company name or on its main business, not on an official record.",
                )
            )
    session.flush()


class NameIndex:
    """Finds the entity behind a short press name. An unclear name returns None."""

    def __init__(self, session: Session):
        self.exact: dict[str, set[str]] = defaultdict(set)
        self.loose: dict[str, set[str]] = defaultdict(set)
        self.symbols: dict[str, str] = {}
        for entity_id, name in session.execute(select(Entity.id, Entity.name)):
            self._add(entity_id, name)
        for entity_id, text in session.execute(select(Alias.entity_id, Alias.text).where(Alias.context == "")):
            self._add(entity_id, text)
        for entity_id, symbol in session.execute(select(Listing.entity_id, Listing.symbol)):
            self.symbols.setdefault(symbol, entity_id)

    def _add(self, entity_id: str, text: str) -> None:
        self.exact[key_of(text)].add(entity_id)
        self.loose[self._short(text)].add(entity_id)

    @staticmethod
    def _short(text: str) -> str:
        return _FILLER.sub(" ", key_of(text)).replace(" ", "")

    def find(self, text: str) -> str | None:
        if symbol := config()["symbols"].get(text):
            return self.symbols.get(symbol)
        for hits in (self.exact.get(key_of(text)), self.loose.get(self._short(text))):
            if hits:
                return next(iter(hits)) if len(hits) == 1 else None
        return None


def place_companies(session: Session, seen_at: datetime | None = None) -> dict:
    """Put companies into the sectors. Safe to run again after a new exchange list."""
    index = NameIndex(session)
    seen_at = seen_at or utcnow()
    official: dict[str, dict[str, Membership]] = defaultdict(dict)
    roots = {c: root for root in _roots(session) for c in descendants(session, root)}
    for m in session.scalars(
        select(Membership).where(Membership.node_code.in_(roots), Membership.status == "verified")
    ):
        official[m.entity_id][roots[m.node_code]] = m
    names = dict(
        session.execute(select(Entity.id, Entity.name).where(Entity.entity_type.in_(["company", "reit"]))).all()
    )
    node_names = dict(session.execute(select(IndustryNode.code, IndustryNode.name)).all())
    keys = {i: key_of(n) for i, n in names.items()}
    listed = set(session.scalars(select(Listing.entity_id)))
    detailed: dict[str, dict[str, Membership]] = defaultdict(dict)
    for m in session.scalars(select(Membership)):
        detailed[m.node_code].setdefault(m.entity_id, m)
    report = {"verified": 0, "review": 0, "not_found": []}
    _short_names(session, index)

    claimed: set[str] = set()
    for item in sorted(config()["sectors"], key=lambda i: bool(i.get("weak_words"))):
        code, fits, whole = item["code"], set(item.get("official", [])), set(item.get("all_of", []))
        chosen: dict[str, tuple[str, str]] = {}

        for group in item.get("groups", []):
            for entity_id, m in detailed[group].items():
                if entity_id in names:
                    judged = _judge(official[entity_id], fits, node_names, "main business")
                    # A group's own evidence stays, unless an official record can now settle an open placement.
                    settled = m.status != "verified" and judged[0] == "verified"
                    chosen[entity_id] = judged if settled else (m.status, m.evidence)
        for name in item.get("companies", []):
            entity_id = index.find(name)
            if entity_id is None:
                report["not_found"].append(f"{item['name']}: {name}")
                continue
            chosen.setdefault(entity_id, _judge(official[entity_id], fits, node_names, "main business"))
        if whole:
            for entity_id, found in official.items():
                if whole & set(found) and entity_id in names and entity_id in listed:
                    chosen.setdefault(entity_id, _judge(found, whole, node_names, "official industry"))
        out = {index.find(name) for name in item.get("exclude", [])}
        for entity_id in out & set(chosen):
            del chosen[entity_id]
        words, never = _words(item.get("words")), _words(item.get("not_words"))
        taken = claimed if item.get("weak_words") else set()
        for entity_id in (listed & set(names)) - set(chosen) - out - taken:
            found = official.get(entity_id)
            # An official industry that does not fit outweighs a word in the name.
            if (found and not fits & set(found)) or not (words and words.search(keys[entity_id])):
                continue
            if not (never and never.search(keys[entity_id])):
                chosen[entity_id] = _judge(found or {}, fits, node_names, "company name")

        claimed |= set(chosen)
        # A placement by name that the list no longer makes is withdrawn.
        for entity_id in [e for e, m in detailed[code].items() if e not in chosen and m.status != "verified"]:
            session.delete(detailed[code].pop(entity_id))
        for entity_id, (status, evidence) in chosen.items():
            current = detailed[code].get(entity_id)
            if current:
                current.status, current.evidence = status, evidence
            else:
                session.add(
                    Membership(
                        entity_id=entity_id, node_code=code, status=status, evidence=evidence, known_from=seen_at
                    )
                )
            report["verified" if status == "verified" else "review"] += 1
        waiting = sum(status != "verified" for status, _ in chosen.values())
        if waiting:
            _review(
                session, "membership", f"{item['name']} sector", f"{waiting} placements have no official record yet."
            )
    session.flush()
    return report


def _short_names(session: Session, index: NameIndex) -> None:
    """Everyday names such as "Sun Pharma", which no exchange list gives."""
    taken = {key: entity_id for key, entity_id in session.execute(select(Alias.key, Alias.entity_id))}
    for symbol, texts in config().get("short_names", {}).items():
        entity_id = index.symbols.get(symbol)
        for text in texts if entity_id else []:
            if key_of(text) not in taken:
                session.add(Alias(entity_id=entity_id, text=text, key=key_of(text), context=""))
                taken[key_of(text)] = entity_id
    session.flush()


def _roots(session: Session) -> list[str]:
    return list(
        session.scalars(
            select(IndustryNode.code).where(IndustryNode.scheme == "official", IndustryNode.level == "sector")
        )
    )


def _words(patterns: list[str] | None) -> re.Pattern | None:
    return re.compile(rf"\b({'|'.join(patterns)})\b") if patterns else None


def _judge(found: dict[str, Membership], fits: set[str], node_names: dict, reason: str) -> tuple[str, str]:
    """Status and evidence for one placement."""
    agreed = next((found[c] for c in sorted(fits) if c in found), None)
    placed = {
        "official industry": "It",
        "main business": "Placed by its main business. The platform's list does this, and it",
        "company name": "Placed by a word in the registered name, and it",
    }[reason]
    if agreed:
        _, _, url = agreed.evidence.partition(" | ")
        text = f"{placed} is in “{node_names[agreed.node_code]}” in an exchange file, which fits this sector."
        return "verified", f"{text} | {url}" if url else text
    if found:
        stated = ", ".join(node_names[m.node_code] for m in found.values())
        return "review", f"{placed} is in “{stated}” in an exchange file. That does not confirm this sector."
    return "review", f"{placed} has no official industry on file yet."


def _review(session: Session, kind: str, subject: str, detail: str) -> None:
    item = session.scalar(
        select(ReviewItem).where(ReviewItem.kind == kind, ReviewItem.subject == subject, ReviewItem.status == "open")
    )
    if item:
        item.detail = detail
    else:
        session.add(ReviewItem(kind=kind, subject=subject, detail=detail, created_at=utcnow()))


def import_results(
    session: Session, rows: list[dict[str, str]], period_end: date, retrieved_at: datetime | None = None
) -> dict:
    """Quarterly results as reported by the press. An unknown company goes to review, not to a guess.

    Columns: name, revenue, growth, net_profit, scope, kind, source, url, published_on.
    ``kind`` says what the top line is: revenue, nii (banks) or premium (insurers).
    """
    index = NameIndex(session)
    added, companies, errors = 0, set(), []
    documents = {}
    for number, row in enumerate(rows, start=2):
        entity_id = index.find(row["name"])
        if entity_id is None:
            _review(session, "alias", f"Results for {row['name']!r}", f"No single company fits this name. {row['url']}")
            errors.append(f"row {number}: no single company fits {row['name']!r}")
            continue
        published = date.fromisoformat(row["published_on"])
        if published < period_end or row["kind"] not in KINDS:
            errors.append(f"row {number}: check the publication date and the kind")
            continue
        if row["url"] not in documents:
            source = ensure_source(session, row["source"], "press", row["url"])
            documents[row["url"]], _ = ensure_document(
                session,
                source,
                title=f"{row['source']}: results for the quarter to {period_end:%d %B %Y}",
                url=row["url"],
                published=published,
                origin="press_table",
                period_end=period_end,
                quality="secondary",
                retrieved_at=retrieved_at,
            )
        top = KINDS[row["kind"]]
        values = [(top, row["revenue"], "inr_crore", "reported"), (f"{top}_yoy", row["growth"], "percent", "reported")]
        values.append(("net_profit", row["net_profit"], "inr_crore", "reported"))
        if top == "revenue" and row["revenue"] and row["net_profit"] and Decimal(row["revenue"]) > 0:
            margin = Decimal(row["net_profit"]) / Decimal(row["revenue"]) * 100
            values.append(("net_margin", str(round(margin, 2)), "percent", "derived"))
        for metric, value, unit, basis in values:
            if value == "":
                continue
            try:
                added += add_observation(
                    session,
                    documents[row["url"]],
                    entity_id,
                    metric,
                    row["scope"],
                    "All India",
                    "quarterly",
                    period_end,
                    Decimal(value),
                    unit,
                    raw=value,
                    raw_unit=unit,
                    basis=basis,
                    locator="Net profit divided by revenue" if basis == "derived" else row["name"],
                )
            except ValueError as exc:
                errors.append(f"row {number}: {exc}")
        companies.add(entity_id)
    session.flush()
    return {"observations": added, "companies": len(companies), "errors": errors}
