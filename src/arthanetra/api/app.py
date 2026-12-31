"""REST API. Read routes are open on localhost; every write needs the admin token."""

from __future__ import annotations

import hmac
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import __version__
from ..catalogue import overview, sectors, service
from ..db import audit, session_scope, utcnow
from ..forecasting import service as forecasting
from ..ingestion import corrections, uploads
from ..metrics.compare import compare, composite
from ..metrics.years import compare_sectors, compare_years
from ..models import Observation, Source
from ..research import developments, report
from ..research.ask import ask
from ..settings import get_settings

app = FastAPI(
    title="ARTHANETRA Research AI",
    version=__version__,
    description="Sector-wise Indian industry research. No price targets, stock picks or trading signals.",
)


def get_session() -> Iterator[Session]:
    with session_scope() as session:
        yield session


def require_admin(authorization: Annotated[str, Header()] = "") -> str:
    token = get_settings().admin_token
    if len(token) < 16:
        raise HTTPException(403, "Admin routes are off. Set ARTHANETRA_ADMIN_TOKEN (16 characters or more).")
    if not hmac.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "A valid admin token is needed.", headers={"WWW-Authenticate": "Bearer"})
    return "admin"


Db = Annotated[Session, Depends(get_session)]
Admin = Annotated[str, Depends(require_admin)]
Peers = Annotated[list[str] | None, Query(description="Entity ids. Leave out for every discovered participant.")]


@app.exception_handler(KeyError)
async def _missing(_: Request, exc: KeyError):
    return JSONResponse({"detail": str(exc.args[0]) if exc.args else "not found"}, 404)


@app.exception_handler(ValueError)
async def _invalid(_: Request, exc: ValueError):
    return JSONResponse({"detail": str(exc)}, 422)


@app.get("/health")
def health(db: Db) -> dict:
    return {"status": "ok", "version": __version__, "observations": db.scalar(select(func.count(Observation.id)))}


@app.get("/v1/sectors")
def list_sectors(db: Db) -> list[dict]:
    """The sector list with its groups, companies and coverage. Use a group code in the industry routes."""
    return sectors.overview(db)


@app.get("/v1/sectors/years")
def sector_years(db: Db, as_of: date | None = None) -> dict:
    """Every sector, latest quarter against the same quarter a year before."""
    return compare_sectors(db, as_of)


@app.get("/v1/industries/{code}/years")
def industry_years(
    code: str,
    db: Db,
    metric: str | None = None,
    month: Annotated[int | None, Query(ge=1, le=12)] = None,
    earlier: int | None = None,
    later: int | None = None,
    peers: Peers = None,
    as_of: date | None = None,
) -> dict:
    """The same month or quarter in two years. Years that are not on file return no rows."""
    return compare_years(db, code, metric, month=month, earlier=earlier, later=later, peers=peers, as_of=as_of)


@app.get("/v1/industries")
def industries(db: Db) -> list[dict]:
    return overview.tree(db)


@app.get("/v1/industries/{code}/participants")
def industry_participants(code: str, db: Db, as_of: date | None = None) -> list[dict]:
    if service.node(db, code) is None:
        raise KeyError(f"unknown industry {code!r}")
    return [
        {
            "id": p.entity.id,
            "name": p.entity.name,
            "entity_type": p.entity.entity_type,
            "ownership": p.entity.ownership,
            "status": p.status,
            "evidence": p.evidence,
            "url": p.evidence_url,
        }
        for p in service.participants(db, code, as_of)
    ]


@app.get("/v1/industries/{code}/coverage")
def industry_coverage(code: str, db: Db, as_of: date | None = None) -> dict:
    return overview.coverage(db, code, as_of)


@app.get("/v1/industries/{code}/compare")
def industry_compare(
    code: str,
    db: Db,
    metric: str | None = None,
    peers: Peers = None,
    period: date | None = None,
    view: Literal["common", "latest"] = "common",
    as_of: date | None = None,
    geography: str = "All India",
) -> dict:
    return compare(db, code, metric, peers=peers, period=period, view=view, as_of=as_of, geography=geography)


@app.get("/v1/industries/{code}/composite")
def industry_composite(code: str, db: Db, peers: Peers = None, as_of: date | None = None) -> dict:
    if service.node(db, code) is None:
        raise KeyError(f"unknown industry {code!r}")
    return composite(db, code, peers=peers, as_of=as_of)


@app.get("/v1/whats-new")
def whats_new(
    db: Db, days: Annotated[int, Query(ge=1, le=365)] = 7, code: str | None = None, as_of: date | None = None
) -> dict:
    """New figures and headlines by the day they were published, for every sector or one group."""
    if code and service.node(db, code) is None:
        raise HTTPException(404, f"unknown industry {code!r}")
    return developments.whats_new(db, days, as_of, code)


@app.get("/v1/industries/{code}/developments")
def industry_developments(
    code: str, db: Db, days: Annotated[int, Query(ge=1, le=3650)] = 90, as_of: date | None = None
) -> dict:
    return {
        "events": developments.timeline(db, code, days, as_of),
        "statements": developments.statements(db, code, as_of),
        **developments.disagreements(db, code, as_of),
    }


@app.get("/v1/industries/{code}/forecast")
def industry_forecast(code: str, db: Db, as_of: date | None = None, metric: str | None = None) -> dict:
    return forecasting.study(db, code, as_of, metric)


@app.get("/v1/industries/{code}/report")
def industry_report(
    code: str,
    db: Db,
    format: Literal["json", "md", "pdf", "csv", "zip"] = "json",
    peers: Peers = None,
    as_of: date | None = None,
):
    brief = report.build(db, code, peers, as_of)
    if format == "json":
        return brief
    render, kind = {
        "md": (lambda b: report.to_markdown(b).encode(), "text/markdown; charset=utf-8"),
        "pdf": (report.to_pdf, "application/pdf"),
        "csv": (report.to_csv, "text/csv; charset=utf-8"),
        "zip": (report.to_snapshot, "application/zip"),
    }[format]
    # The code passed the lookup above, so it is a known industry and safe in a header.
    return Response(
        render(brief),
        media_type=kind,
        headers={"Content-Disposition": f'attachment; filename="arthanetra-{code}.{format}"'},
    )


@app.get("/v1/industries/{code}/peer-sets")
def list_peer_sets(code: str, db: Db) -> list[dict]:
    return overview.peer_sets(db, code)


class PeerSetIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    members: list[str] = Field(min_length=1)


@app.post("/v1/industries/{code}/peer-sets", status_code=201)
def create_peer_set(code: str, body: PeerSetIn, db: Db, admin: Admin) -> dict:
    item = service.save_peer_set(db, body.name, code, body.members, utcnow())
    audit(db, admin, "save_peer_set", body.name, members=body.members)
    return {"id": item.id, "name": item.name, "members": item.members}


@app.get("/v1/companies")
def companies(q: Annotated[str, Query(min_length=1, max_length=200)], db: Db) -> list[dict]:
    return service.search(db, q)


@app.get("/v1/listed")
def listed(
    db: Db,
    q: Annotated[str, Query(max_length=200)] = "",
    sector: str = "",
    board: str = "",
    limit: Annotated[int, Query(ge=1, le=5000)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict:
    found = overview.listed(db, q, sector, board)
    return found | {"matching": len(found["rows"]), "rows": found["rows"][offset : offset + limit]}


@app.get("/v1/companies/{entity_id}")
def company(entity_id: str, db: Db) -> dict:
    return overview.company(db, entity_id)


@app.get("/v1/resolve")
def resolve(name: Annotated[str, Query(min_length=1, max_length=200)], db: Db, context: str = "") -> dict:
    found = service.resolve(db, name, context)
    return {
        "status": found.status,
        "question": found.question,
        "matches": [{"id": m.entity_id, "name": m.name, "matched": m.matched} for m in found.matches],
    }


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=500)
    industry: str | None = None
    as_of: date | None = None


@app.post("/v1/ask")
def ask_research(body: Question, db: Db) -> dict:
    return ask(db, body.question, industry=body.industry, as_of=body.as_of)


@app.get("/v1/forecasts/issued")
def issued(db: Db, metric: str | None = None) -> list[dict]:
    return forecasting.issued(db, metric)


@app.get("/v1/sources")
def list_sources(db: Db) -> list[dict]:
    return overview.sources(db)


@app.post("/v1/admin/refresh")
def admin_refresh(db: Db, admin: Admin, source: Annotated[list[str] | None, Query()] = None) -> dict:
    from ..ingestion.refresh import refresh

    return refresh(db, source)


@app.post("/v1/admin/import")
async def admin_import(request: Request, file: UploadFile, db: Db, admin: Admin, table: str | None = None):
    limit = get_settings().max_upload_mb * 1024 * 1024
    content = await file.read(limit + 1)
    result = uploads.import_upload(db, file.filename or "", content, admin, table)
    body = {"added": result.added, "unchanged": result.unchanged, "errors": result.errors}
    return JSONResponse(body, 422 if result.errors else 200)


@app.get("/v1/admin/review")
def admin_review(db: Db, admin: Admin, status: Literal["open", "closed"] = "open") -> list[dict]:
    return overview.review_items(db, status)


class Resolution(BaseModel):
    resolution: str = Field(min_length=1, max_length=2000)


@app.post("/v1/admin/review/{item_id}/close")
def admin_close(item_id: int, body: Resolution, db: Db, admin: Admin) -> dict:
    overview.close_review(db, item_id, body.resolution, admin)
    return {"status": "closed"}


class Correction(BaseModel):
    entity_id: str
    metric: str
    period_end: date
    value: Decimal
    reason: str = Field(min_length=3, max_length=400)
    evidence_url: str
    geography: str = "All India"


@app.post("/v1/admin/corrections", status_code=201)
def admin_correct(body: Correction, db: Db, admin: Admin) -> dict:
    return {"observation_id": corrections.correct(db, actor=admin, **body.model_dump())}


@app.get("/v1/admin/log")
def admin_log(db: Db, admin: Admin, limit: Annotated[int, Query(ge=1, le=1000)] = 100) -> list[dict]:
    return corrections.log(db, limit)


@app.post("/v1/admin/sources/{source_id}")
def admin_source(source_id: str, enabled: bool, db: Db, admin: Admin) -> dict:
    source = db.get(Source, source_id)
    if source is None:
        raise KeyError(f"unknown source {source_id!r}")
    source.enabled = enabled
    audit(db, admin, "source_enabled", source_id, enabled=enabled)
    return {"id": source_id, "enabled": enabled}
