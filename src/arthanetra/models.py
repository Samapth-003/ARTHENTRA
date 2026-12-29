"""Database schema.

Design rules
------------
* An entity has a stable internal id. A stock symbol is optional.
* Company, segment, brand, facility and group are separate entities joined by
  ``Relation``. A parent's figures are never copied to a child.
* Every observation points at the document it came from and carries that document's
  release time. Research "as of" a date filters on release time.
* A restated figure is a new row. Nothing is overwritten.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class ExactDecimal(TypeDecorator):
    """NUMERIC on PostgreSQL, text on SQLite (which would store a float)."""

    impl = Numeric(38, 10)
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "sqlite":
            return dialect.type_descriptor(String(60))
        return dialect.type_descriptor(Numeric(38, 10))

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        value = Decimal(value)
        return format(value, "f") if dialect.name == "sqlite" else value

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        value = Decimal(str(value))
        # PostgreSQL pads to ten places; 77 must not come back as 77.0000000000.
        if dialect.name != "sqlite":
            value = value.quantize(Decimal(1)) if value == value.to_integral_value() else value.normalize()
        return value


class Base(DeclarativeBase):
    type_annotation_map = {Decimal: ExactDecimal, dict: JSON, list: JSON}


class Source(Base):
    """A publisher feed, such as TRAI subscription reports."""

    __tablename__ = "sources"
    id: Mapped[str] = mapped_column(String(60), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    publisher: Mapped[str] = mapped_column(String(200))
    url: Mapped[str] = mapped_column(String(600))
    kind: Mapped[str] = mapped_column(String(30))  # regulator, ministry, exchange, issuer, press, user, fixture
    cadence_days: Mapped[int] = mapped_column(Integer, default=31)
    licence_note: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str | None] = mapped_column(Text)


class Document(Base):
    """One published file or page, at one version."""

    __tablename__ = "documents"
    __table_args__ = (UniqueConstraint("source_id", "url", "checksum"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id"), index=True)
    title: Mapped[str] = mapped_column(String(500))
    url: Mapped[str] = mapped_column(String(900))
    period_end: Mapped[date | None] = mapped_column(Date)
    published_on: Mapped[date | None] = mapped_column(Date)
    release_at: Mapped[datetime] = mapped_column(DateTime, index=True)  # UTC
    release_rule: Mapped[str] = mapped_column(String(200), default="")
    first_seen_at: Mapped[datetime] = mapped_column(DateTime)
    retrieved_at: Mapped[datetime] = mapped_column(DateTime)
    checksum: Mapped[str] = mapped_column(String(64), default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    supersedes_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"))
    origin: Mapped[str] = mapped_column(String(40))  # parsed, manual_reference, user_import, fixture
    quality: Mapped[str] = mapped_column(String(30), default="verified")
    source: Mapped[Source] = relationship()


class Entity(Base):
    __tablename__ = "entities"
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    name: Mapped[str] = mapped_column(String(300), index=True)
    entity_type: Mapped[str] = mapped_column(String(40), index=True)
    ownership: Mapped[str] = mapped_column(String(40), default="unknown")
    cin: Mapped[str | None] = mapped_column(String(25))
    regulator_ids: Mapped[dict] = mapped_column(JSON, default=dict)
    geography: Mapped[str] = mapped_column(String(80), default="India")
    status: Mapped[str] = mapped_column(String(40), default="active")
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    note: Mapped[str] = mapped_column(Text, default="")
    aliases: Mapped[list[Alias]] = relationship(back_populates="entity", cascade="all, delete-orphan")
    listings: Mapped[list[Listing]] = relationship(back_populates="entity", cascade="all, delete-orphan")


class Alias(Base):
    __tablename__ = "aliases"
    __table_args__ = (UniqueConstraint("entity_id", "key", "context"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    text: Mapped[str] = mapped_column(String(300))
    key: Mapped[str] = mapped_column(String(300), index=True)
    context: Mapped[str] = mapped_column(String(80), default="")  # sector in which a loose alias is safe
    kind: Mapped[str] = mapped_column(String(30), default="alias")  # alias, legacy, misspelling, source_label
    entity: Mapped[Entity] = relationship(back_populates="aliases")


class Relation(Base):
    __tablename__ = "relations"
    __table_args__ = (UniqueConstraint("parent_id", "child_id", "kind"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    parent_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    child_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    kind: Mapped[str] = mapped_column(String(40))  # owns, operates, brand_of, facility_of, merged_into
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    evidence_url: Mapped[str] = mapped_column(String(900), default="")


class Listing(Base):
    """An instrument on an exchange. The ISIN identifies the instrument, not the company."""

    __tablename__ = "listings"
    __table_args__ = (UniqueConstraint("exchange", "symbol", "effective_from"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    exchange: Mapped[str] = mapped_column(String(10))
    symbol: Mapped[str] = mapped_column(String(40))
    isin: Mapped[str | None] = mapped_column(String(12), index=True)
    board: Mapped[str] = mapped_column(String(20), default="main")
    instrument: Mapped[str] = mapped_column(String(20), default="equity")
    status: Mapped[str] = mapped_column(String(30), default="listed")
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    evidence_url: Mapped[str] = mapped_column(String(900), default="")
    entity: Mapped[Entity] = relationship(back_populates="listings")


class IndustryNode(Base):
    """A node in a versioned classification. ``scheme`` keeps official and custom apart."""

    __tablename__ = "industry_nodes"
    __table_args__ = (UniqueConstraint("scheme", "version", "code"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    scheme: Mapped[str] = mapped_column(String(40), index=True)  # official, research
    version: Mapped[str] = mapped_column(String(80))
    code: Mapped[str] = mapped_column(String(80), index=True)
    name: Mapped[str] = mapped_column(String(200))
    level: Mapped[str] = mapped_column(String(30))
    parent_code: Mapped[str | None] = mapped_column(String(80))
    profile: Mapped[str] = mapped_column(String(60), default="generic")
    coverage_note: Mapped[str] = mapped_column(Text, default="")


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("entity_id", "node_code", "effective_from"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    node_code: Mapped[str] = mapped_column(String(80), index=True)
    status: Mapped[str] = mapped_column(String(20), default="verified")  # verified, review, inferred
    document_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"))
    evidence: Mapped[str] = mapped_column(Text, default="")
    effective_from: Mapped[date | None] = mapped_column(Date)
    effective_to: Mapped[date | None] = mapped_column(Date)
    known_from: Mapped[datetime] = mapped_column(DateTime)


class PeerSet(Base):
    __tablename__ = "peer_sets"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    node_code: Mapped[str] = mapped_column(String(80), index=True)
    members: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    builtin: Mapped[bool] = mapped_column(Boolean, default=False)


class Observation(Base):
    __tablename__ = "observations"
    __table_args__ = (
        UniqueConstraint("entity_id", "metric", "scope", "geography", "period_end", "document_id"),
        Index("ix_obs_lookup", "metric", "geography", "period_end"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    metric: Mapped[str] = mapped_column(String(80))
    scope: Mapped[str] = mapped_column(String(40), default="reported")  # consolidated, standalone, domestic...
    geography: Mapped[str] = mapped_column(String(80), default="All India")
    frequency: Mapped[str] = mapped_column(String(20))
    period_end: Mapped[date] = mapped_column(Date)
    value: Mapped[Decimal] = mapped_column(ExactDecimal)
    unit: Mapped[str] = mapped_column(String(30))
    raw_value: Mapped[str] = mapped_column(String(200), default="")
    raw_unit: Mapped[str] = mapped_column(String(60), default="")
    basis: Mapped[str] = mapped_column(String(60), default="reported")  # reported, provisional, derived
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"), index=True)
    locator: Mapped[str] = mapped_column(String(200), default="")
    release_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    quality: Mapped[str] = mapped_column(String(30), default="verified")
    document: Mapped[Document] = relationship()


class Event(Base):
    __tablename__ = "events"
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[str | None] = mapped_column(ForeignKey("entities.id"), index=True)
    node_code: Mapped[str] = mapped_column(String(80), index=True)
    title: Mapped[str] = mapped_column(String(400))
    category: Mapped[str] = mapped_column(String(40))
    stage: Mapped[str] = mapped_column(String(20))  # proposed, approved, started, completed, cancelled, reported
    event_date: Mapped[date | None] = mapped_column(Date)
    published_on: Mapped[date] = mapped_column(Date)
    release_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    url: Mapped[str] = mapped_column(String(900))
    source_name: Mapped[str] = mapped_column(String(200))
    group_key: Mapped[str] = mapped_column(String(120), index=True)
    corrects_id: Mapped[int | None] = mapped_column(ForeignKey("events.id"))
    quality: Mapped[str] = mapped_column(String(30), default="secondary")


class Statement(Base):
    """A brief attributed management quotation, or guidance with a deadline."""

    __tablename__ = "statements"
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    speaker: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(200))
    quote: Mapped[str] = mapped_column(Text)
    said_on: Mapped[date] = mapped_column(Date)
    release_at: Mapped[datetime] = mapped_column(DateTime)
    url: Mapped[str] = mapped_column(String(900))
    locator: Mapped[str] = mapped_column(String(200), default="")
    metric: Mapped[str | None] = mapped_column(String(80))
    scope: Mapped[str] = mapped_column(String(40), default="")
    target_low: Mapped[Decimal | None] = mapped_column(ExactDecimal)
    target_high: Mapped[Decimal | None] = mapped_column(ExactDecimal)
    target_period: Mapped[date | None] = mapped_column(Date)


class Quote(Base):
    """Optional, imported only for directly verified listed securities."""

    __tablename__ = "quotes"
    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"), index=True)
    price: Mapped[Decimal] = mapped_column(ExactDecimal)
    previous_close: Mapped[Decimal | None] = mapped_column(ExactDecimal)
    currency: Mapped[str] = mapped_column(String(5), default="INR")
    quoted_at: Mapped[datetime] = mapped_column(DateTime)
    delay_label: Mapped[str] = mapped_column(String(60))
    source_name: Mapped[str] = mapped_column(String(200))


class Forecast(Base):
    """A forecast exactly as issued. Later actuals fill in the score columns only."""

    __tablename__ = "forecasts"
    __table_args__ = (UniqueConstraint("entity_id", "metric", "origin", "horizon", "model_version", "cutoff"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("entities.id"), index=True)
    metric: Mapped[str] = mapped_column(String(80))
    origin: Mapped[date] = mapped_column(Date)
    horizon: Mapped[int] = mapped_column(Integer)
    target_period: Mapped[date] = mapped_column(Date)
    cutoff: Mapped[datetime] = mapped_column(DateTime)
    issued_at: Mapped[datetime] = mapped_column(DateTime)
    point: Mapped[Decimal] = mapped_column(ExactDecimal)
    low: Mapped[Decimal | None] = mapped_column(ExactDecimal)
    high: Mapped[Decimal | None] = mapped_column(ExactDecimal)
    model: Mapped[str] = mapped_column(String(60))
    model_version: Mapped[str] = mapped_column(String(60))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    actual: Mapped[Decimal | None] = mapped_column(ExactDecimal)
    actual_document_id: Mapped[int | None] = mapped_column(ForeignKey("documents.id"))
    scored_at: Mapped[datetime | None] = mapped_column(DateTime)


class Passage(Base):
    """A searchable piece of a document, stored as data and never executed."""

    __tablename__ = "passages"
    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("documents.id"), index=True)
    entity_id: Mapped[str | None] = mapped_column(ForeignKey("entities.id"), index=True)
    node_code: Mapped[str] = mapped_column(String(80), index=True)
    period_end: Mapped[date | None] = mapped_column(Date)
    page: Mapped[int | None] = mapped_column(Integer)
    heading: Mapped[str] = mapped_column(String(300), default="")
    text: Mapped[str] = mapped_column(Text)
    voice: Mapped[str] = mapped_column(String(20), default="publisher")  # publisher, management, analyst
    release_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    document: Mapped[Document] = relationship()


class ReviewItem(Base):
    __tablename__ = "review_queue"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(40))  # extraction, alias, membership, restatement
    subject: Mapped[str] = mapped_column(String(400))
    detail: Mapped[str] = mapped_column(Text)
    source_id: Mapped[str | None] = mapped_column(String(60))
    created_at: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(20), default="open")
    resolution: Mapped[str] = mapped_column(Text, default="")
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)


class AuditEntry(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime, index=True)
    actor: Mapped[str] = mapped_column(String(80))
    action: Mapped[str] = mapped_column(String(80))
    subject: Mapped[str] = mapped_column(String(300))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
