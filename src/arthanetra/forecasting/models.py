"""Forecast methods. Every method sees only the history it is given.

A history is a float array on a regular period grid, NaN where nothing was published.
Every method returns the predicted value ``h`` periods after the last known point.
"""

from __future__ import annotations

import itertools
import math

import numpy as np

BASELINES = ("last_value", "seasonal_naive")
LAGS = (1, 2, 3)
RIDGE_MIN_ROWS = 24
BOOSTING_MIN_ROWS = 400


def fill(history: np.ndarray) -> np.ndarray:
    """Interpolate gaps between two already published points. Never extrapolates."""
    known = np.flatnonzero(~np.isnan(history))
    trimmed = history[known[0] : known[-1] + 1]
    positions = np.arange(known[0], known[-1] + 1)
    return np.interp(positions, known, history[known]) if np.isnan(trimmed).any() else trimmed


def last_value(y: np.ndarray, h: int, season: int) -> float:
    return float(y[-1])


def seasonal_naive(y: np.ndarray, h: int, season: int) -> float | None:
    """The change seen over the same calendar stretch one year earlier."""
    if len(y) < season + 1 or h > season:
        return None
    start = y[-1 - season]
    return float(y[-1] * y[-1 - season + h] / start) if start > 0 else None


_GRID = np.array([p for p in itertools.product((0.2, 0.4, 0.6, 0.8, 0.95), (0.05, 0.2, 0.4), (0.8, 0.9, 0.98))])


def _damped(y: np.ndarray, h: int) -> float:
    """Damped-trend smoothing; parameters minimise past one-step errors."""
    alpha, beta, phi = _GRID.T
    level = np.full(len(_GRID), y[0])
    trend = np.full(len(_GRID), (y[min(3, len(y) - 1)] - y[0]) / max(min(3, len(y) - 1), 1))
    loss = np.zeros(len(_GRID))
    for value in y[1:]:
        ahead = level + phi * trend
        loss += np.abs(value - ahead)
        new = alpha * value + (1 - alpha) * ahead
        trend = beta * (new - level) + (1 - beta) * phi * trend
        level = new
    best = int(np.argmin(loss))
    return float(level[best] + trend[best] * sum(phi[best] ** k for k in range(1, h + 1)))


def smoothing(y: np.ndarray, h: int, season: int, seasonal: bool = False) -> float | None:
    """Exponential smoothing, with yearly factors only for a seasonal series and 3+ years."""
    if len(y) < 12 or (y <= 0).any():
        return None
    if not seasonal or len(y) < 3 * season:
        return _damped(y, h)
    kernel = np.ones(season + 1)
    kernel[[0, -1]] = 0.5
    centred = np.convolve(y, kernel / season, "valid")
    ratio = y[season // 2 : season // 2 + len(centred)] / centred
    slot = (np.arange(len(centred)) + season // 2) % season
    factors = np.array([np.median(ratio[slot == s]) for s in range(season)])
    factors /= factors.mean()
    return _damped(y / factors[np.arange(len(y)) % season], h) * float(factors[(len(y) - 1 + h) % season])


FEATURE_NAMES = [
    "change 1 period ago",
    "change 2 periods ago",
    "change 3 periods ago",
    "average change over the past year",
    "same-season change a year ago",
]


def features(y: np.ndarray, h: int, season: int) -> np.ndarray | None:
    """Lagged log changes known at the last point of ``y``."""
    if len(y) < season + 2 or (y[-season - 2 :] <= 0).any():
        return None
    log = np.log(y)
    step = np.diff(log)
    return np.array(
        [*(step[-k] for k in LAGS), (log[-1] - log[-1 - season]) / season, log[-1 - season + h] - log[-1 - season]]
    )


def training_rows(y: np.ndarray, h: int, season: int) -> tuple[np.ndarray, np.ndarray]:
    """All (features, realised h-step log change) pairs wholly inside ``y``."""
    xs, ts = [], []
    for end in range(season + 2, len(y) - h + 1):
        x = features(y[:end], h, season)
        if x is not None and y[end - 1 + h] > 0:
            xs.append(x)
            ts.append(math.log(y[end - 1 + h] / y[end - 1]))
    return np.array(xs).reshape(-1, len(FEATURE_NAMES)), np.array(ts)


class Ridge:
    """Ridge on standardised lags. Small enough to explain each contribution."""

    def __init__(self, x: np.ndarray, t: np.ndarray, penalty: float = 10.0):
        self.mean, self.scale = x.mean(0), x.std(0)
        self.scale[self.scale == 0] = 1
        z = (x - self.mean) / self.scale
        self.base = float(t.mean())
        self.weights = np.linalg.solve(z.T @ z + penalty * np.eye(x.shape[1]), z.T @ (t - self.base))

    def predict(self, x: np.ndarray) -> float:
        return self.base + float((x - self.mean) / self.scale @ self.weights)

    def explain(self, x: np.ndarray) -> list[dict]:
        parts = (x - self.mean) / self.scale * self.weights
        rows = [
            {"driver": n, "effect_percent": round(100 * math.expm1(p), 3)}
            for n, p in zip(FEATURE_NAMES, parts, strict=True)
        ]
        return [
            {"driver": "average past change", "effect_percent": round(100 * math.expm1(self.base), 3)},
            *sorted(rows, key=lambda r: -abs(r["effect_percent"])),
        ]


def boosting(x: np.ndarray, t: np.ndarray, now: np.ndarray) -> float:
    from sklearn.ensemble import HistGradientBoostingRegressor

    model = HistGradientBoostingRegressor(
        max_iter=60, max_depth=3, learning_rate=0.08, min_samples_leaf=20, early_stopping=False, random_state=0
    )
    return float(model.fit(x, t).predict(now.reshape(1, -1))[0])
