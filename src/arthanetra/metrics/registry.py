"""Sector profiles and definition breaks, read from ``config/``.

Dropping a YAML file into ``config/profiles`` adds a profile. Nothing here knows the name
of any sector.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from functools import lru_cache

import yaml

from ..settings import get_settings


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    unit: str
    frequency: str = "quarterly"
    direction: str = "neutral"
    is_ratio: bool = False
    is_growth: bool = False
    additive: bool = False
    comparable: bool = True
    mixed_scope: str = "withhold"  # or "caveat"
    min_base: Decimal = Decimal(0)
    max_valid: Decimal | None = None
    note: str = ""


@dataclass(frozen=True)
class ForecastSpec:
    metric: str
    frequency: str
    horizons: tuple[int, ...]
    min_history: int
    season: int


@dataclass(frozen=True)
class Profile:
    key: str
    name: str
    headline: str
    metrics: dict[str, Metric]
    nodes: tuple[str, ...] = ()
    entity_types: tuple[str, ...] = ()
    ownership: tuple[str, ...] = ()
    total_entity: str | None = None
    scope_note: str = ""
    default_peers: tuple[str, ...] = ()
    composite: dict | None = None
    forecast: ForecastSpec | None = None  # the first one, shown by default
    forecasts: tuple[ForecastSpec, ...] = ()


@dataclass(frozen=True)
class Break:
    metric: str
    entity: str
    first_period: date
    reason: str
    evidence_url: str


@dataclass(frozen=True)
class Registry:
    profiles: dict[str, Profile] = field(default_factory=dict)
    breaks: tuple[Break, ...] = ()

    def profile(self, key: str) -> Profile:
        return self.profiles.get(key) or self.profiles["generic"]

    def breaks_for(self, metric: str, entity_id: str) -> list[Break]:
        return sorted(
            (b for b in self.breaks if b.metric == metric and b.entity in {entity_id, "*"}),
            key=lambda b: b.first_period,
        )


def _profile(key: str, raw: dict) -> Profile:
    metrics = {}
    for name, spec in raw["metrics"].items():
        spec = dict(spec)
        for bound in ("min_base", "max_valid"):
            if bound in spec:
                spec[bound] = Decimal(str(spec[bound]))
        if spec.get("direction", "neutral") not in {"higher", "lower", "neutral"}:
            raise ValueError(f"{key}.{name}: direction must be higher, lower or neutral")
        metrics[name] = Metric(key=name, **spec)
    if raw["headline"] not in metrics:
        raise ValueError(f"{key}: headline metric {raw['headline']!r} is not defined")
    forecasts = tuple(
        ForecastSpec(**{**item, "horizons": tuple(item["horizons"])})
        for item in (raw.get("forecast"), *raw.get("more_forecasts", ()))
        if item
    )
    for item in forecasts:
        if item.metric not in metrics:
            raise ValueError(f"{key}: forecast metric {item.metric!r} is not defined")
    return Profile(
        key=key,
        name=raw["name"],
        headline=raw["headline"],
        metrics=metrics,
        nodes=tuple(raw.get("nodes", ())),
        entity_types=tuple(raw.get("entity_types", ())),
        ownership=tuple(raw.get("ownership", ())),
        total_entity=raw.get("total_entity"),
        scope_note=raw.get("scope_note", ""),
        default_peers=tuple(raw.get("default_peers", ())),
        composite=raw.get("composite"),
        forecast=forecasts[0] if forecasts else None,
        forecasts=forecasts,
    )


@lru_cache(maxsize=1)
def get_registry() -> Registry:
    config = get_settings().config_dir
    profiles: dict[str, Profile] = {}
    for path in sorted((config / "profiles").glob("*.y*ml")):
        for key, raw in (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("profiles", {}).items():
            if key in profiles:
                raise ValueError(f"profile {key!r} is defined twice (second time in {path.name})")
            profiles[key] = _profile(key, raw)
    raw_breaks = yaml.safe_load((config / "definition_breaks.yaml").read_text(encoding="utf-8")) or []
    return Registry(profiles, tuple(Break(**b) for b in raw_breaks))
