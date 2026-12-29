"""Rolling-origin validation that joins data by release time.

For every past release moment the panel is rebuilt from only the documents out by then,
including the figures as they stood before later restatements.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

import numpy as np

from ..timeutil import add_months, end_of_day_ist, iso_utc, months_between
from . import models as m

STEP = {"monthly": 1, "quarterly": 3, "annual": 12}
# Shortest history a past forecast may start from: two years of months or three years of quarters.
FIRST_HISTORY = {"monthly": 24, "quarterly": 12, "annual": 8}
MODELS = ("last_value", "seasonal_naive", "smoothing", "ridge", "pooled_ridge", "boosting")
Vintages = dict[str, dict[date, list[tuple[datetime, float]]]]


@dataclass(frozen=True)
class Result:
    entity_id: str
    model: str
    horizon: int
    origin: date
    target: date
    issued: datetime
    resolved: datetime  # when the actual figure came out
    base: float
    predicted: float
    actual: float

    @property
    def error(self) -> float:
        """Signed error as a share of the last known value. Comparable across companies."""
        return (self.predicted - self.actual) / self.base


def known_history(
    vintages: dict[date, list[tuple[datetime, float]]], cutoff: datetime, step: int, breaks: list[date]
) -> tuple[date, np.ndarray] | None:
    """Last known period and the regular history since the latest definition change."""
    known = {}
    for period, items in vintages.items():
        released = [v for r, v in items if r <= cutoff]
        if released:
            known[period] = released[-1]
    if not known:
        return None
    last = max(known)
    starts = [b for b in breaks if b <= last]
    first = min(p for p in known if not starts or p >= max(starts))
    size = months_between(first, last) // step + 1
    grid = np.full(size, np.nan)
    for period, value in known.items():
        if period >= first:
            grid[months_between(first, period) // step] = value
    return last, m.fill(grid)


def longest_gap(vintages: dict[date, list], step: int) -> int:
    periods = sorted(vintages)
    return max((months_between(a, b) // step - 1 for a, b in zip(periods, periods[1:], strict=False)), default=0)


def predict_all(
    histories: dict[str, np.ndarray], h: int, season: int, seasonal: bool, hold_out: bool = False, wanted=MODELS
) -> dict[str, dict[str, float]]:
    """entity -> model -> prediction. With ``hold_out`` the pooled model never sees the company."""
    rows = {e: m.training_rows(y, h, season) for e, y in histories.items()}
    out: dict[str, dict[str, float]] = {}
    for entity_id, y in histories.items():
        now = m.features(y, h, season)
        guess: dict[str, float | None] = {
            "last_value": m.last_value(y, h, season),
            "seasonal_naive": m.seasonal_naive(y, h, season),
        }
        if "smoothing" in wanted:
            guess["smoothing"] = m.smoothing(y, h, season, seasonal)
        if now is not None:
            x, t = rows[entity_id]
            if "ridge" in wanted and len(t) >= m.RIDGE_MIN_ROWS:
                guess["ridge"] = float(y[-1] * np.exp(m.Ridge(x, t).predict(now)))
            pool = [r for e, r in rows.items() if len(r[1]) and not (hold_out and e == entity_id)]
            if len(pool) >= 2:
                px, pt = np.vstack([r[0] for r in pool]), np.concatenate([r[1] for r in pool])
                if "pooled_ridge" in wanted and len(pt) >= 2 * m.RIDGE_MIN_ROWS:
                    guess["pooled_ridge"] = float(y[-1] * np.exp(m.Ridge(px, pt).predict(now)))
                if "boosting" in wanted and len(pt) >= m.BOOSTING_MIN_ROWS:
                    guess["boosting"] = float(y[-1] * np.exp(m.boosting(px, pt, now)))
        out[entity_id] = {k: v for k, v in guess.items() if v is not None and np.isfinite(v)}
    return out


def rolling_origin(
    vintages: Vintages,
    breaks: dict[str, list[date]],
    frequency: str,
    horizons: tuple[int, ...],
    season: int,
    seasonal: bool,
    min_history: int | None = None,
    hold_out: bool = False,
    wanted=MODELS,
) -> list[Result]:
    step = STEP[frequency]
    min_history = min_history or FIRST_HISTORY[frequency]
    cutoffs = sorted({r for series in vintages.values() for items in series.values() for r, _ in items})
    results: list[Result] = []
    seen: set[tuple[str, date]] = set()
    for cutoff in cutoffs:
        histories, lasts = {}, {}
        for entity_id, series in vintages.items():
            known = known_history(series, cutoff, step, breaks.get(entity_id, []))
            if known and len(known[1]) >= min_history:
                lasts[entity_id], histories[entity_id] = known
        fresh = [e for e, last in lasts.items() if (e, last) not in seen]
        if not fresh:
            continue
        seen.update((e, lasts[e]) for e in fresh)
        for h in horizons:
            guesses = predict_all(histories, h, season, seasonal, hold_out, wanted)
            for entity_id in fresh:
                origin, target = lasts[entity_id], add_months(lasts[entity_id], h * step)
                outcome = [i for i in vintages[entity_id].get(target, ()) if i[0] > cutoff]
                if not outcome or any(origin < b <= target for b in breaks.get(entity_id, [])):
                    continue
                resolved, actual = outcome[0]
                base = float(histories[entity_id][-1])
                results += [
                    Result(entity_id, name, h, origin, target, cutoff, resolved, base, value, actual)
                    for name, value in guesses[entity_id].items()
                ]
    return results


def stored_cutoff(day: date) -> datetime:
    return iso_utc(end_of_day_ist(day))


def summary(rows: list[Result]) -> dict:
    if not rows:
        return {"n": 0}
    errors = np.array([r.error for r in rows])
    units = np.array([r.predicted - r.actual for r in rows])
    return {
        "n": len(rows),
        "mae_percent": round(float(np.abs(errors).mean()) * 100, 3),
        "signed_error_percent": round(float(errors.mean()) * 100, 3),
        "mae_units": round(float(np.abs(units).mean()), 1),
    }


def error_band(past: list[Result], issued: datetime, level: float = 0.8, minimum: int = 12) -> float | None:
    """Half-width from errors already known when the forecast was issued (split conformal)."""
    known = sorted(abs(r.error) for r in past if r.resolved <= issued)
    if len(known) < minimum:
        return None
    rank = min(int(np.ceil((len(known) + 1) * level)), len(known))
    return known[rank - 1]


def coverage(rows: list[Result], evaluated: set[date], level: float = 0.8) -> dict:
    inside = total = 0
    for r in rows:
        if r.target not in evaluated:
            continue
        band = error_band(rows, r.issued, level)
        if band is not None:
            total += 1
            inside += abs(r.error) <= band
    return {
        "n": total,
        "covered_percent": round(100 * inside / total, 1) if total else None,
        "aim_percent": round(level * 100),
    }
