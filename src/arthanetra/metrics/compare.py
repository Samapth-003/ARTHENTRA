"""Like-for-like comparison, separate leaders, and the optional composite."""

from __future__ import annotations

import itertools
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy.orm import Session

from ..catalogue.service import facilities, node, participants
from ..timeutil import add_months, period_label
from ..units import UNIT_LABELS, change, median, quantize
from .registry import Metric, Profile, get_registry
from .series import Point, points

STEP = {"monthly": 1, "quarterly": 3, "annual": 12}


def _num(value: Decimal | None, places: int = 2) -> str | None:
    return None if value is None else str(quantize(value, places))


def eligible(session: Session, profile: Profile, code: str, as_of=None) -> tuple[list, list[dict]]:
    """Participants that fit the profile's peer rule, and those left out with the reason."""
    kept, left = [], []
    everyone = participants(session, code, as_of)
    inside, parents = {p.entity.id for p in everyone}, facilities(session)
    for p in everyone:
        parent = parents.get(p.entity.id)
        reason = None
        if profile.entity_types and p.entity.entity_type not in profile.entity_types:
            reason = (
                f"type is {p.entity.entity_type.replace('_', ' ')}; this group compares "
                f"{' and '.join(t.replace('_', ' ') for t in profile.entity_types)} records"
            )
        elif profile.ownership and p.entity.ownership not in profile.ownership:
            reason = f"ownership is {p.entity.ownership}"
        elif parent in inside:
            reason = "is part of another participant and would be counted twice"
        (left.append({"entity_id": p.entity.id, "name": p.entity.name, "reason": reason}) if reason else kept.append(p))
    return kept, left


def common_period(data: dict[str, dict[date, Point]], ids: list[str], step: int = 1) -> date | None:
    """The latest period for which every currently reporting participant has a figure.

    A participant one period late holds the comparison back. One that is later than that is
    listed as missing instead, so a defunct company cannot freeze the page.
    """
    reporting = {i: data[i] for i in ids if data.get(i)}
    if not reporting:
        return None
    newest = max(max(d) for d in reporting.values())
    active = [set(d) for d in reporting.values() if max(d) >= add_months(newest, -step)]
    shared = set.intersection(*active)
    if shared:
        return max(shared)
    counts = {p: sum(p in s for s in active) for p in set.union(*active)}
    return max(counts, key=lambda p: (counts[p], p))


def compare(
    session: Session,
    code: str,
    metric_key: str | None = None,
    *,
    peers: list[str] | None = None,
    period: date | None = None,
    view: str = "common",
    as_of: date | datetime | None = None,
    geography: str = "All India",
) -> dict:
    """Compare participants of one node on one metric.

    ``view="common"`` uses one period for everybody and names leaders.
    ``view="latest"`` shows each participant's newest figure and never names one.
    """
    registry = get_registry()
    item = node(session, code)
    if item is None:
        raise KeyError(f"unknown industry {code!r}")
    profile = registry.profile(item.profile)
    metric_key = metric_key or profile.headline
    if metric_key not in profile.metrics:
        raise KeyError(f"{metric_key!r} is not defined for {profile.name}")
    metric = profile.metrics[metric_key]
    members, left_out = eligible(session, profile, code, as_of)
    names = {p.entity.id: p.entity.name for p in members}
    unknown = [p for p in (peers or []) if p not in names]
    selected = [i for i in names if not peers or i in peers]
    wanted = [*names, *([profile.total_entity] if profile.total_entity else [])]
    data = {
        # A full-year figure must never sit next to a quarter.
        e: kept
        for e, series in points(session, metric_key, wanted, geography, as_of).items()
        if (kept := {d: p for d, p in series.items() if p.frequency == metric.frequency})
    }
    step = STEP[metric.frequency]

    target = period or common_period(data, selected, step)
    result = {
        "industry": {"code": code, "name": item.name, "profile": profile.name, "scheme": item.scheme},
        "metric": {
            "key": metric_key,
            "label": metric.label,
            "unit": metric.unit,
            "unit_label": UNIT_LABELS.get(metric.unit, metric.unit),
            "direction": metric.direction,
            "note": metric.note,
            "is_ratio": metric.is_ratio,
        },
        "view": view,
        "geography": geography,
        "scope_note": profile.scope_note,
        "period_end": target.isoformat() if target else None,
        "period": period_label(target, metric.frequency) if target else None,
        "as_of": str(as_of) if as_of else None,
        "selected": peers is not None and bool(peers),
        "rows": [],
        "leaders": [],
        "caveats": [],
        "excluded": left_out
        + [{"entity_id": u, "name": u, "reason": "not a participant of this group"} for u in unknown],
        "missing": [],
        "totals": {},
        "coverage": {},
    }
    if target is None:
        result["caveats"].append("No figures for this measure were released by the chosen date.")
        result["missing"] = [{"entity_id": i, "name": names[i], "reason": "no figure available"} for i in selected]
        result["coverage"] = {"participants": len(names), "selected": len(selected), "with_figure": 0}
        return result

    total_series = data.get(profile.total_entity or "", {})
    participants_sum = sum((data[i][target].value for i in names if target in data.get(i, {})), Decimal(0))
    national = total_series[target].value if target in total_series else None
    selected_sum = sum((data[i][target].value for i in selected if target in data.get(i, {})), Decimal(0))

    for entity_id in selected:
        series = data.get(entity_id, {})
        when = target if view == "common" else (max(series) if series else None)
        point = series.get(when) if when else None
        if point is None:
            last = period_label(max(series), metric.frequency) if series else None
            result["missing"].append(
                {
                    "entity_id": entity_id,
                    "name": names[entity_id],
                    "reason": f"last figure is for {last}" if last else "no figure available",
                }
            )
            continue
        previous = series.get(add_months(when, -step))
        year_ago = series.get(add_months(when, -12))
        row = {
            "entity_id": entity_id,
            "name": names[entity_id],
            "period": period_label(when, metric.frequency),
            "value": str(point.value),
            "scope": point.scope,
            "basis": point.basis,
            "source": point.source(),
        }
        for label, other in (("previous", previous), ("year_ago", year_ago)):
            broken = next(
                (
                    b
                    for b in registry.breaks_for(metric_key, entity_id)
                    if other and other.period_end < b.first_period <= when
                ),
                None,
            )
            if other and other.scope != point.scope:
                row[label] = {"note": "Change withheld: the two figures use different scopes."}
            elif broken:
                row[label] = {
                    "note": f"Change withheld: definition changed. {broken.reason}",
                    "evidence_url": broken.evidence_url,
                }
            else:
                c = change(
                    point.value, other.value if other else None, is_ratio=metric.is_ratio, minimum_base=metric.min_base
                )
                row[label] = {
                    "value": str(other.value) if other else None,
                    "absolute": _num(c.absolute),
                    "percent": _num(c.relative_pct),
                    "points": _num(c.percentage_points),
                    "note": c.note,
                }
        if metric.additive and view == "common":
            if national:
                row["share_of_total"] = _num(point.value / national * 100)
            if participants_sum and not national:
                row["share_of_participants"] = _num(point.value / participants_sum * 100)
            if peers and selected_sum:
                row["share_of_selected"] = _num(point.value / selected_sum * 100)
        result["rows"].append(row)

    sign = Decimal(1) if metric.direction == "lower" else Decimal(-1)
    result["rows"].sort(key=lambda r: sign * Decimal(r["value"]))
    result["coverage"] = {"participants": len(names), "selected": len(selected), "with_figure": len(result["rows"])}
    if metric.additive and view == "common":
        result["totals"] = _totals(
            data, names, selected, result["rows"], national, total_series, target, step, profile, metric, item
        )
    changes = [Decimal(r["previous"]["percent"]) for r in result["rows"] if r["previous"].get("percent")]
    if len(changes) > 1:
        result["totals"]["median_change_percent"] = _num(median(changes))
        result["totals"]["median_change_note"] = (
            f"Median of {len(changes)} like-for-like company changes. This is not the growth of the total."
        )
    if view == "common":
        _leaders(result, metric, target)
        result["explanations"] = _absolute_versus_relative(result["rows"])
    else:
        result["caveats"].append("Periods can differ between rows in this view, so no leader is named.")
    if as_of is not None:
        result["caveats"].append(
            f"Uses only documents released by {as_of}. Membership is limited to what official documents named by then."
        )
    return result


def _totals(data, names, selected, rows, national, total_series, target, step, profile, metric, item) -> dict:
    def summed(ids, when):
        return sum((data[i][when].value for i in ids if when in data.get(i, {})), Decimal(0))

    before = add_months(target, -step)
    both = [r["entity_id"] for r in rows if before in data.get(r["entity_id"], {})]
    out = {"selected_total": str(summed(selected, target))}
    if both and all(r["previous"].get("absolute") is not None for r in rows):
        base = summed(both, before)
        out["selected_net_change"] = str(summed(both, target) - base)
        if base > 0:
            out["selected_growth_percent"] = _num((summed(both, target) - base) / base * 100)
    if national is not None:
        out["denominator"] = str(national)
        out["denominator_label"] = "All-India total printed by the source"
        if before in total_series and not any(
            b.first_period > before for b in get_registry().breaks_for(metric.key, profile.total_entity)
        ):
            out["market_net_change"] = str(national - total_series[before].value)
    else:
        out["denominator"] = str(summed(names, target))
        out["denominator_label"] = (
            f"Sum of the {sum(target in data.get(i, {}) for i in names)} participants "
            f"with a figure in {item.name}, not the whole Indian market"
        )
    return out


def _absolute_versus_relative(rows: list[dict]) -> list[str]:
    """Say so when one company added more but another grew faster."""
    usable = [
        (r, Decimal(r["previous"]["absolute"]), Decimal(r["previous"]["percent"]))
        for r in rows
        if r["previous"].get("percent")
    ]
    out = []
    for (a, a_abs, a_pct), (b, b_abs, b_pct) in itertools.permutations(usable, 2):
        if a_abs > b_abs > 0 and b_pct > a_pct:
            gap = abs(rows.index(a) - rows.index(b))
            out.append(
                (
                    gap,
                    f"{a['name']} added more than {b['name']} in number, but {b['name']} grew faster "
                    f"({b_pct}% against {a_pct}%) because it started from a smaller base.",
                )
            )
    return [text for _, text in sorted(out, key=lambda x: x[0])[:3]]


def _leaders(result: dict, metric: Metric, target: date) -> None:
    rows = result["rows"]
    if metric.max_valid is not None and (over := [r["name"] for r in rows if Decimal(r["value"]) > metric.max_valid]):
        why = (
            "which often reflects a merger, a new business or a weak earlier quarter"
            if metric.is_growth
            else "so it is not a true share"
        )
        result["caveats"].append(
            f"{', '.join(over)}: the printed figure is above {metric.max_valid}%, {why}. "
            f"It is shown as published and left out of the leaders. {metric.note}".strip()
        )
        rows = [r for r in rows if r["name"] not in over]
    if not metric.comparable:
        result["caveats"].append(f"No leader named. {metric.note}")
        return
    if metric.direction == "neutral":
        result["caveats"].append("This measure has no better or worse direction, so no leader is named.")
        return
    if len(rows) < 2:
        result["caveats"].append("Fewer than two participants have a comparable figure, so no leader is named.")
        return
    scopes = {r["scope"] for r in rows}
    if len(scopes) > 1:
        text = f"Reporting scopes differ ({', '.join(sorted(scopes))})."
        if metric.mixed_scope != "caveat":
            result["caveats"].append(f"No leader named. {text}")
            return
        result["caveats"].append(text + " Treat small gaps with care.")
    bases = {r["basis"] for r in rows}
    if len(bases) > 1:
        result["caveats"].append(f"Figures mix {' and '.join(sorted(bases))} results.")

    higher = metric.direction == "higher"
    if metric.is_growth:
        first = ("fastest", "Fastest growing, as reported")
    elif metric.is_ratio:
        first = ("best_level", "Highest" if higher else "Lowest")
    else:
        first = ("largest", "Largest")
    _add_leader(result, *first, [(r, Decimal(r["value"])) for r in rows], higher, metric.unit, target)
    if metric.is_growth:
        return
    for field, kind, label, unit, wins_high in (
        ("absolute", "largest_gain", "Largest gain since the previous period", metric.unit, True),
        ("percent", "fastest", "Fastest growing since the previous period", "percent", True),
        ("points", "most_improved", "Most improved since the previous period", "percentage points", higher),
    ):
        values = [(r, Decimal(r["previous"][field])) for r in rows if r["previous"].get(field) is not None]
        _add_leader(result, kind, label, values, wins_high, unit, target)
    if metric.is_ratio:
        values = [(r, Decimal(r["year_ago"]["points"])) for r in rows if r["year_ago"].get("points") is not None]
        _add_leader(
            result, "most_improved_year", "Most improved over a year", values, higher, "percentage points", target
        )


def _add_leader(result, kind, label, values, high_wins, unit, target) -> None:
    if len(values) < 2:
        return
    if kind != "largest" and len(values) * 2 < result["coverage"]["selected"]:
        result["caveats"].append(
            f"{label}: not named, because only {len(values)} of {result['coverage']['selected']} have the figures."
        )
        return
    ordered = sorted(values, key=lambda v: v[1], reverse=high_wins)
    (top, best), (second, next_best) = ordered[0], ordered[1]
    improving = kind in {"largest_gain", "fastest", "most_improved", "most_improved_year"}
    if improving and ((best <= 0) if high_wins else (best >= 0)):
        return
    have = {r["entity_id"] for r, _ in values}
    absent = [m["name"] for m in result["missing"]] + [r["name"] for r in result["rows"] if r["entity_id"] not in have]
    tied = [r["name"] for r, v in ordered if v == best]
    result["leaders"].append(
        {
            "kind": kind,
            "label": label,
            "entity_id": top["entity_id"],
            "name": " and ".join(tied),
            "tied": len(tied) > 1,
            "value": str(best),
            "unit": unit,
            "period": top["period"],
            "runner_up": second["name"],
            "gap": str(abs(best - next_best)),
            "compared": len(values),
            "missing": absent,
            "source": top["source"],
        }
    )


def composite(
    session: Session, code: str, *, peers: list[str] | None = None, period: date | None = None, as_of=None
) -> dict:
    """Published thresholds and weights, or a clear reason why no score is shown."""
    item = node(session, code)
    profile = get_registry().profile(item.profile)
    spec = profile.composite
    if not spec:
        return {"status": "suppressed", "reasons": ["No reviewed thresholds exist for this group."]}
    indicators = spec["indicators"]
    tables = {k: compare(session, code, k, peers=peers, period=period, as_of=as_of) for k in indicators}
    periods = {t["period_end"] for t in tables.values()}
    selected = tables[next(iter(tables))]["coverage"]["selected"]
    coverage = {
        k: {"with_figure": t["coverage"]["with_figure"], "selected": selected, "period": t["period"]}
        for k, t in tables.items()
    }
    values = {k: {r["entity_id"]: (r["name"], Decimal(r["value"])) for r in t["rows"]} for k, t in tables.items()}
    complete = set.intersection(*(set(v) for v in values.values()))
    base = {
        "name": spec["name"],
        "review_status": spec["review_status"],
        "indicators": indicators,
        "coverage": coverage,
        "formula": "score = weighted mean of clip((value - floor) / (ceiling - floor), 0, 1) x 100",
    }
    reasons = []
    if len(periods) != 1 or None in periods:
        reasons.append("The indicators are not all available for one period.")
    if len(complete) < selected:
        reasons.append(f"Only {len(complete)} of {selected} selected participants report every indicator.")
    if len(complete) < spec["minimum_peers"]:
        reasons.append(f"At least {spec['minimum_peers']} complete participants are needed.")
    if reasons:
        return {**base, "status": "suppressed", "reasons": reasons}

    def scaled(k, v):
        low, high = Decimal(str(indicators[k]["floor"])), Decimal(str(indicators[k]["ceiling"]))
        return min(max((v - low) / (high - low), Decimal(0)), Decimal(1)) * 100

    parts = {e: {k: scaled(k, values[k][e][1]) for k in indicators} for e in complete}
    weights = {k: Decimal(str(s["weight"])) for k, s in indicators.items()}

    def score(w):
        whole = sum(w.values())
        return {e: sum(w[k] * parts[e][k] for k in w) / whole for e in complete}

    central = score(weights)
    leader = max(central, key=central.get)
    trials = changed = 0
    for factors in itertools.product((Decimal("0.8"), Decimal(1), Decimal("1.2")), repeat=len(weights)):
        trial = score({k: w * f for (k, w), f in zip(weights.items(), factors, strict=True)})
        trials += 1
        changed += max(trial, key=trial.get) != leader
    name = {e: values[next(iter(indicators))][e][0] for e in complete}
    return {
        **base,
        "status": "ok",
        "period": next(iter(tables.values()))["period"],
        "scores": sorted(
            (
                {
                    "entity_id": e,
                    "name": name[e],
                    "score": _num(central[e], 1),
                    "parts": {k: _num(v, 1) for k, v in parts[e].items()},
                }
                for e in complete
            ),
            key=lambda r: -Decimal(r["score"]),
        ),
        "sensitivity": {"weight_sets": trials, "leader_changes": changed},
        "conclusion": f"{name[leader]} leads under every weight set tested"
        if not changed
        else "No stable overall leader",
    }
