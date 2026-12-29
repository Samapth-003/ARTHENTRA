"""Choose a method on past data, check it once on held-out months, then forecast or refuse."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import __version__
from ..catalogue.service import node, participants
from ..db import utcnow
from ..metrics.compare import eligible
from ..metrics.registry import get_registry
from ..metrics.series import points, vintages
from ..models import Entity, Event, Forecast, Observation
from ..settings import get_settings
from ..timeutil import add_months, as_cutoff, iso_utc, period_label
from ..units import UNIT_LABELS
from . import models as m
from .backtest import (
    MODELS,
    STEP,
    Result,
    coverage,
    error_band,
    known_history,
    longest_gap,
    predict_all,
    summary,
)
from .saved import rolling_origin

VERSION = "2026.12-2"
FINAL_PERIODS = {"monthly": 12, "quarterly": 8, "annual": 2}
MIN_IMPROVEMENT = 0.03  # an advanced method must cut the best simple method's error by 3%
MIN_CHECKS = 12
TEXT_MIN_EVENTS = 200
LABELS = {
    "last_value": "No change from the last figure",
    "seasonal_naive": "Same seasonal change as last year",
    "smoothing": "Damped exponential smoothing",
    "ridge": "Company ridge regression on past changes",
    "pooled_ridge": "Ridge regression across all companies",
    "boosting": "Gradient boosting across all companies",
}


def _breaks(metric: str, ids: list[str]) -> dict[str, list[date]]:
    return {i: [b.first_period for b in get_registry().breaks_for(metric, i)] for i in ids}


def forecast_measures(session: Session, code: str) -> dict[str, str]:
    """Measures that can be forecast for this group, the default first."""
    item = node(session, code)
    if item is None:
        raise KeyError(f"unknown industry {code!r}")
    profile = get_registry().profile(item.profile)
    return {f.metric: profile.metrics[f.metric].label for f in profile.forecasts}


def study(session: Session, code: str, as_of: date | datetime | None = None, metric: str | None = None) -> dict:
    """``evaluate`` with a disk cache keyed on the data, the code version and the cutoff."""
    stamp = session.execute(
        select(func.count(Observation.id), func.max(Observation.id), func.max(Observation.release_at))
    ).one()
    settings = get_settings()
    names = sorted((p.entity.id, p.entity.name) for p in participants(session, code, as_of))
    key = hashlib.sha256(
        repr(
            (
                settings.database_url,
                code,
                VERSION,
                __version__,
                str(as_of),
                metric,
                names,
                *stamp,
                *(r.first_period for r in get_registry().breaks),
            )
        ).encode()
    ).hexdigest()[:16]
    path = settings.data_dir / "cache" / f"{code}-{key}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    result = evaluate(session, code, as_of, metric)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result), encoding="utf-8")
    _prune(path.parent)
    return result


def _prune(folder: Path, keep: int = 300) -> None:
    """New data and past dates each add a file, so the oldest ones go."""
    files = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        old.unlink(missing_ok=True)


def evaluate(session: Session, code: str, as_of: date | datetime | None = None, metric: str | None = None) -> dict:
    """The full study for one industry: selection block, final block, suppression, forecasts."""
    item = node(session, code)
    if item is None:
        raise KeyError(f"unknown industry {code!r}")
    profile = get_registry().profile(item.profile)
    spec = next((f for f in profile.forecasts if f.metric == metric), None if metric else profile.forecast)
    if metric and spec is None:
        raise ValueError(
            f"{metric!r} has no forecast in this group; choose from {[f.metric for f in profile.forecasts]}"
        )
    if spec is None:
        return {
            "status": "unavailable",
            "industry": item.name,
            "reason": "No forecast is defined for this group.",
            "companies": [],
        }
    metric = profile.metrics[spec.metric]
    members, _ = eligible(session, profile, code, as_of)
    names = {p.entity.id: p.entity.name for p in members}
    cutoff = iso_utc(as_cutoff(as_of))
    data = vintages(session, spec.metric, list(names))
    data = {
        e: {p: kept for p, items in s.items() if (kept := [i for i in items if i[0] <= cutoff])}
        for e, s in data.items()
    }
    data = {e: s for e, s in data.items() if s}
    breaks = _breaks(spec.metric, list(names))
    step = STEP[spec.frequency]

    usable, companies = {}, []
    newest = max((max(s) for s in data.values()), default=None)
    for entity_id, name in names.items():
        reason = _suppression(data.get(entity_id), breaks[entity_id], spec, metric, step, cutoff, newest, entity_id)
        companies.append({"entity_id": entity_id, "name": name, "suppressed": reason, "withheld": {}, "forecasts": []})
        if reason is None:
            usable[entity_id] = data[entity_id]
    out = {
        "status": "ok" if usable else "suppressed",
        "industry": item.name,
        "code": code,
        "version": VERSION,
        "metric": {
            "key": spec.metric,
            "label": metric.label,
            "unit": metric.unit,
            "unit_label": UNIT_LABELS.get(metric.unit, metric.unit),
        },
        "frequency": spec.frequency,
        "horizons": list(spec.horizons),
        "as_of": str(as_of) if as_of else None,
        "companies": companies,
        "text_features": text_ablation(session, code),
        "validation": {},
        "leaders": [],
    }
    if not usable:
        return out

    seasonal = metric.key.startswith("cargo") or spec.frequency == "quarterly"
    results = rolling_origin(usable, breaks, spec.frequency, spec.horizons, spec.season, seasonal)
    targets = sorted({r.target for r in results})
    final = set(targets[-FINAL_PERIODS[spec.frequency] :])
    first_final = min(final) if final else None
    out["final_block"] = [period_label(p, spec.frequency) for p in (min(final), max(final))] if final else []
    held_out = (
        [
            r
            for r in rolling_origin(
                usable,
                breaks,
                spec.frequency,
                spec.horizons,
                spec.season,
                seasonal,
                hold_out=True,
                wanted=("pooled_ridge",),
            )
            if r.model == "pooled_ridge"
        ]
        if len(usable) >= 3
        else []
    )

    by_key: dict[tuple, list[Result]] = defaultdict(list)
    for r in results:
        by_key[(r.entity_id, r.horizon, r.model)].append(r)
    choices = {}
    for row in companies:
        entity_id = row["entity_id"]
        if entity_id not in usable:
            continue
        row["validation"] = {}
        for h in spec.horizons:
            study = _study(by_key, held_out, entity_id, h, final, first_final)
            row["validation"][str(h)] = study
            choices[(entity_id, h)] = study.get("published")
    compared = {
        name for (_, _, name), rows in by_key.items() if sum(r.target < first_final for r in rows) >= MIN_CHECKS
    }
    out["not_compared"] = {
        LABELS[n]: "Too little history to check it on enough past months." for n in MODELS if n not in compared
    }
    out["validation"] = _pooled_table(results, held_out, final, first_final, spec.horizons, step, len(usable))
    _issue(out, usable, breaks, spec, step, cutoff, seasonal, by_key, choices)
    if len(names) > 1:
        out["leaders"] = [_leader(out, by_key, h, set(profile.default_peers) or set(names)) for h in spec.horizons]
    return out


def _suppression(series, breaks, spec, metric, step, cutoff, newest, entity_id) -> str | None:
    if not series:
        return "No figures on file for this measure."
    unit = {"monthly": "months", "quarterly": "quarters", "annual": "years"}[spec.frequency]
    last, history = known_history(series, cutoff, step, breaks)
    if last < add_months(newest, -step):
        return f"Stopped reporting: the last figure is for {period_label(last, spec.frequency)}."
    active = [b for b in breaks if b <= last]
    if active and len(history) < spec.min_history:
        why = get_registry().breaks_for(metric.key, entity_id)[-1].reason
        return (
            f"The definition changed in {period_label(max(active), spec.frequency)}, leaving {len(history)} "
            f"comparable {unit}. {spec.min_history} are needed. {why}"
        )
    count = len([p for p in series if not active or p >= max(active)])
    if count < spec.min_history:
        shown = unit if count != 1 else unit[:-1]
        return f"Only {count} {shown} of history. {spec.min_history} are needed to validate a forecast."
    if history[-1] < float(metric.min_base):
        return "The latest figure is below the minimum base for a meaningful forecast."
    if longest_gap(series, step) > 3:
        return "The history has a gap longer than three periods."
    return None


def _study(by_key, held_out, entity_id, h, final, first_final) -> dict:
    """Pick on earlier months only. The final block can only demote a method, never promote one."""
    table, scores, finals = {}, {}, {}
    # Every method is scored on the same origins. One with too few past checks is left out,
    # because it would shrink the comparison for all the others.
    rows = {name: by_key.get((entity_id, h, name), []) for name in MODELS}
    rows = {k: v for k, v in rows.items() if sum(r.target < first_final for r in v) >= MIN_CHECKS}
    shared = set.intersection(*({r.origin for r in v} for v in rows.values())) if rows else set()
    for name, items in rows.items():
        early = [r for r in items if r.origin in shared and r.target < first_final]
        late = [r for r in items if r.target in final]
        table[name] = {
            "label": LABELS[name],
            "selection": summary(early),
            "final": summary(late),
            "interval": coverage(items, final),
        }
        if early:
            scores[name] = table[name]["selection"]["mae_percent"]
        if late:
            finals[name] = table[name]["final"]["mae_percent"]
    blind = [r for r in held_out if r.entity_id == entity_id and r.horizon == h]
    if blind and "pooled_ridge" in table:
        table["pooled_ridge"]["company_held_out"] = summary([r for r in blind if r.target in final])
    baselines = [b for b in m.BASELINES if b in scores and b in finals]
    if not baselines or min(table[b]["selection"]["n"] for b in baselines) < MIN_CHECKS:
        return {
            "models": table,
            "published": None,
            "reason": f"Fewer than {MIN_CHECKS} past forecasts could be checked.",
        }
    best_base = min(baselines, key=scores.get)
    advanced = [a for a in scores if a not in m.BASELINES and a in finals]
    selected = min(advanced, key=scores.get) if advanced else best_base
    note = f"{LABELS[selected]} had the lowest error in earlier months."
    if selected not in m.BASELINES and scores[selected] > scores[best_base] * (1 - MIN_IMPROVEMENT):
        selected, note = best_base, "No advanced method beat the best simple one by 3%, so the simple one is used."
    chosen = selected
    if selected not in m.BASELINES and finals[selected] >= finals[best_base]:
        chosen, note = (
            best_base,
            (
                f"{LABELS[selected]} won in earlier months but did not beat the simple method in "
                "the final held-out block, so the simple method is used."
            ),
        )
    for name in table:
        for block in ("selection", "final"):
            base = table[best_base][block].get("mae_percent")
            mine = table[name][block].get("mae_percent")
            if base and mine is not None:
                table[name][block]["versus_baseline_percent"] = round(100 * (mine / base - 1), 1)
    band = table[chosen]["interval"]
    if band["n"] >= 8 and band["covered_percent"] < 50:
        return {
            "models": table,
            "best_baseline": best_base,
            "selected_on_earlier_months": selected,
            "published": None,
            "reason": f"Past ranges were unreliable: they held the actual figure only {band['covered_percent']:.0f}% "
            f"of the time in the final block, against an aim of {band['aim_percent']}%.",
        }
    return {
        "models": table,
        "best_baseline": best_base,
        "selected_on_earlier_months": selected,
        "published": chosen,
        "reason": note,
    }


def _pooled_table(results, held_out, final, first_final, horizons, step, companies) -> dict:
    """Mean over companies, on the forecasts every method could make."""
    out = {}
    for h in horizons:
        keys = defaultdict(set)
        for r in results:
            if r.horizon == h:
                keys[(r.entity_id, r.origin)].add(r.model)
        early = [k for k, s in keys.items() if add_months(k[1], h * step) < first_final]
        full = {n for n in MODELS if sum(n in keys[k] for k in early) >= MIN_CHECKS * companies}
        shared = {k for k, s in keys.items() if s >= full}
        out[str(h)] = {
            name: {
                "label": LABELS[name],
                "selection": summary(
                    [
                        r
                        for r in results
                        if r.horizon == h
                        and r.model == name
                        and r.target < first_final
                        and (r.entity_id, r.origin) in shared
                    ]
                ),
                "final": summary([r for r in results if r.horizon == h and r.model == name and r.target in final]),
            }
            for name in MODELS
            if name in full
        }
        blind = [r for r in held_out if r.horizon == h and r.target in final]
        if blind and "pooled_ridge" in full:
            out[str(h)]["pooled_ridge"]["company_held_out"] = summary(blind)
    return out


def _issue(out, usable, breaks, spec, step, cutoff, seasonal, by_key, choices) -> None:
    histories, lasts = {}, {}
    for entity_id, series in usable.items():
        lasts[entity_id], histories[entity_id] = known_history(series, cutoff, step, breaks[entity_id])
    for h in spec.horizons:
        guesses = predict_all(histories, h, spec.season, seasonal)
        for row in out["companies"]:
            entity_id = row["entity_id"]
            model = choices.get((entity_id, h))
            if entity_id not in usable:
                continue
            if model is None or model not in guesses[entity_id]:
                row["withheld"][str(h)] = row["validation"][str(h)]["reason"]
                continue
            base, value = float(histories[entity_id][-1]), guesses[entity_id][model]
            band = error_band(by_key[(entity_id, h, model)], cutoff)
            target = add_months(lasts[entity_id], h * step)
            row["forecasts"].append(
                {
                    "horizon": h,
                    "origin": lasts[entity_id].isoformat(),
                    "target": target.isoformat(),
                    "target_label": period_label(target, spec.frequency),
                    "last_value": base,
                    "point": round(value),
                    "low": round(value - band * base) if band else None,
                    "high": round(value + band * base) if band else None,
                    "change_percent": round(100 * (value / base - 1), 2),
                    "model": model,
                    "model_label": LABELS[model],
                    "why": row["validation"][str(h)]["reason"],
                    "drivers": _drivers(histories, entity_id, h, spec.season, model, seasonal),
                }
            )
    for row in out["companies"]:
        if row["withheld"] and not row["forecasts"]:
            row["suppressed"] = next(iter(row["withheld"].values()))


def _drivers(histories, entity_id, h, season, model, seasonal) -> list[dict]:
    y = histories[entity_id]
    if model in {"ridge", "pooled_ridge"}:
        sets = [
            m.training_rows(v, h, season) for e, v in histories.items() if model == "pooled_ridge" or e == entity_id
        ]
        fitted = m.Ridge(np.vstack([s[0] for s in sets]), np.concatenate([s[1] for s in sets]))
        return fitted.explain(m.features(y, h, season))
    if model == "seasonal_naive":
        return [
            {
                "driver": "change over the same months last year",
                "effect_percent": round(100 * float(y[-1 - season + h] / y[-1 - season] - 1), 3),
            }
        ]
    if model == "last_value":
        return [{"driver": "last published figure carried forward", "effect_percent": 0.0}]
    return [
        {
            "driver": "recent level, fading trend" + (" and month-of-year pattern" if seasonal else ""),
            "effect_percent": round(100 * (m.smoothing(y, h, season, seasonal) / float(y[-1]) - 1), 3),
        }
    ]


def _leader(out, by_key, h, relevant) -> dict:
    """Projected largest company and largest gain, only if the gap survives paired past errors."""
    base = {"horizon": h}
    absent = [
        c["name"]
        for c in out["companies"]
        if c["entity_id"] in relevant
        and not any(f["horizon"] == h for f in c["forecasts"])
        and not (c["suppressed"] or "").startswith(("Stopped", "No figures", "The latest figure is below"))
    ]
    if absent:
        return {
            **base,
            "status": "withheld",
            "reason": f"No leader is projected because {', '.join(absent)} cannot be forecast reliably.",
        }
    rows = [
        (c, next(f for f in c["forecasts"] if f["horizon"] == h))
        for c in out["companies"]
        if c["forecasts"] and any(f["horizon"] == h for f in c["forecasts"])
    ]
    if len(rows) < 2:
        return {**base, "status": "withheld", "reason": "Fewer than two companies have a forecast."}
    answers = {}
    for kind, label, measure in (
        ("largest", "Largest", lambda f: f["point"]),
        ("largest_gain", "Largest gain", lambda f: f["point"] - f["last_value"]),
    ):
        (top, a), (second, b) = sorted(rows, key=lambda r: -measure(r[1]))[:2]
        gap = measure(a) - measure(b)
        first = {r.origin: r.predicted - r.actual for r in by_key[(top["entity_id"], h, a["model"])]}
        other = {r.origin: r.predicted - r.actual for r in by_key[(second["entity_id"], h, b["model"])]}
        paired = sorted(abs(first[o] - other[o]) for o in first.keys() & other.keys())
        if len(paired) < 12:
            answers[kind] = {"label": label, "status": "withheld", "reason": "Too few paired past errors."}
            continue
        width = paired[min(int(np.ceil((len(paired) + 1) * 0.8)), len(paired)) - 1]
        clear = gap > width
        answers[kind] = {
            "label": label,
            "status": "projected" if clear else "too_close",
            "name": top["name"] if clear else None,
            "runner_up": second["name"],
            "gap": round(gap),
            "gap_uncertainty": round(width),
            "paired_errors": len(paired),
            "reason": f"The projected gap between {top['name']} and {second['name']} is {gap:,.0f}; past errors in "
            f"such gaps were within {width:,.0f} four times in five.",
        }
    return {**base, "status": "ok", "answers": answers}


def text_ablation(session: Session, code: str) -> dict:
    count = session.scalar(
        select(func.count()).select_from(Event).where(Event.node_code.startswith(code.split(".")[0]))
    )
    return {
        "status": "unavailable",
        "events": count,
        "reason": f"Testing whether news improves forecasts needs about {TEXT_MIN_EVENTS} dated events spread over "
        f"the history. The database has {count} for this sector, so no text feature is used.",
    }


def save_issued(session: Session, study: dict, as_of: date | datetime | None = None) -> int:
    """Store forecasts exactly as issued. An existing row is never changed."""
    added = 0
    latest_known = {}
    for company in study["companies"]:
        for f in company["forecasts"]:
            origin = date.fromisoformat(f["origin"])
            key = (company["entity_id"], study["metric"]["key"], origin, f["horizon"], VERSION)
            if key in latest_known or session.scalar(
                select(Forecast.id).where(
                    Forecast.entity_id == key[0],
                    Forecast.metric == key[1],
                    Forecast.origin == origin,
                    Forecast.horizon == f["horizon"],
                    Forecast.model_version == VERSION,
                )
            ):
                continue
            latest_known[key] = True
            session.add(
                Forecast(
                    entity_id=key[0],
                    metric=key[1],
                    origin=origin,
                    horizon=f["horizon"],
                    target_period=date.fromisoformat(f["target"]),
                    cutoff=iso_utc(as_cutoff(as_of)),
                    issued_at=utcnow(),
                    point=Decimal(f["point"]),
                    low=None if f["low"] is None else Decimal(f["low"]),
                    high=None if f["high"] is None else Decimal(f["high"]),
                    model=f["model"],
                    model_version=VERSION,
                    detail={"change_percent": f["change_percent"], "drivers": f["drivers"], "why": f["why"]},
                )
            )
            added += 1
    session.flush()
    return added


def score_issued(session: Session) -> int:
    """Fill in the first published actual for forecasts whose period has now been reported."""
    scored = 0
    for item in session.scalars(select(Forecast).where(Forecast.actual.is_(None))):
        point = points(session, item.metric, [item.entity_id]).get(item.entity_id, {}).get(item.target_period)
        if point and point.release_at > item.cutoff:
            item.actual, item.actual_document_id, item.scored_at = point.value, point.document_id, utcnow()
            scored += 1
    return scored


def issued(session: Session, metric: str | None = None) -> list[dict]:
    query = select(Forecast, Entity.name).join(Entity, Entity.id == Forecast.entity_id).order_by(Forecast.id)
    if metric:
        query = query.where(Forecast.metric == metric)
    return [
        {
            "company": name,
            "metric": f.metric,
            "origin": f.origin.isoformat(),
            "target": f.target_period.isoformat(),
            "horizon": f.horizon,
            "point": str(f.point),
            "low": None if f.low is None else str(f.low),
            "high": None if f.high is None else str(f.high),
            "model": LABELS.get(f.model, f.model),
            "issued_at_utc": f.issued_at.isoformat(timespec="seconds"),
            "actual": None if f.actual is None else str(f.actual),
            "error": None if f.actual is None else str(f.point - f.actual),
        }
        for f, name in session.execute(query)
    ]
