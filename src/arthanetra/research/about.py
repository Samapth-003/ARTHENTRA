"""The facts on the About page. All of them are read from the database, so they cannot go out of date."""

from __future__ import annotations

from collections import defaultdict

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..catalogue.sectors import overview
from ..forecasting import service
from ..models import Document, Entity, IndustryNode, Observation, Source

KINDS = {
    "regulator": "Regulators, such as TRAI and RBI",
    "ministry": "Government ministries",
    "issuer": "Company filings and company websites",
    "exchange": "Stock exchange lists",
    "press": "Press reports and industry bodies",
}


def facts(session: Session) -> dict:
    with_figures = session.scalar(select(func.count(Observation.entity_id.distinct())))
    return {
        "counts": {
            "Sectors with companies": sum(1 for s in overview(session) if s["companies"]),
            "Companies and groups": session.scalar(select(func.count(Entity.id))),
            "With at least one figure": with_figures,
            "Figures": session.scalar(select(func.count(Observation.id))),
        },
        "sources": _sources(session),
        "forecasts": _forecasts(session),
    }


def _sources(session: Session) -> list[dict]:
    rows = session.execute(
        select(
            Source.kind,
            func.count(Document.id.distinct()),
            func.count(Observation.id),
            func.max(Document.published_on),
        )
        .join(Document, Document.source_id == Source.id)
        .join(Observation, Observation.document_id == Document.id)
        .group_by(Source.kind)
    ).all()
    return [
        {
            "Kind of source": KINDS.get(kind, kind),
            "Documents": documents,
            "Figures": figures,
            "Newest": str(newest or ""),
        }
        for kind, documents, figures, newest in sorted(rows, key=lambda r: -r[2])
    ]


def _forecasts(session: Session) -> list[dict]:
    """Published forecasts by measure: how many companies, and how far off they were."""
    errors: dict[tuple, dict[str, float]] = defaultdict(dict)
    for code in session.scalars(select(IndustryNode.code).where(IndustryNode.scheme == "research")).all():
        for metric in service.forecast_measures(session, code):
            study = service.study(session, code, metric=metric)
            unit = {"monthly": "month", "quarterly": "quarter", "annual": "year"}.get(study.get("frequency"), "period")
            for company in study["companies"]:
                shown = {str(f["horizon"]) for f in company["forecasts"]}
                for horizon, check in company.get("validation", {}).items():
                    if horizon in shown and (method := check.get("published")):
                        ahead = f"{horizon} {unit}{'s' if int(horizon) > 1 else ''}"
                        miss = check["models"][method]["final"]["mae_percent"]
                        errors[(study["metric"]["label"], ahead)][company["entity_id"]] = miss
    return [
        {
            "Measure": label,
            "Ahead": ahead,
            "Companies or ports": len(misses),
            "Smallest miss": f"{min(misses.values()):.2f}%",
            "Largest miss": f"{max(misses.values()):.2f}%",
        }
        for (label, ahead), misses in sorted(errors.items())
    ]
