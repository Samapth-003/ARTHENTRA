"""Year against year: the same month or quarter in two years, for companies and whole sectors.

Nothing is estimated. An earlier figure is either published, or worked out from a figure and
the growth rate that the same document reports. Otherwise the company is listed as missing.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from itertools import pairwise

from sqlalchemy.orm import Session

from ..catalogue.sectors import config
from ..catalogue.service import node, participants
from ..timeutil import month_end
from ..units import UNIT_LABELS, change, quantize
from .compare import eligible
from .registry import Metric, Profile, get_registry
from .series import Point, points

PUBLISHED, WORKED_OUT = "Published", "From reported growth"
# A larger move is often a merger, a new business or a reading error, so it stays out of sector totals.
UNUSUAL = (Decimal(-50), Decimal(100))


@dataclass(frozen=True)
class Figure:
    value: Decimal
    how: str
    point: Point


def _text(value: Decimal | None, places: int = 2) -> str | None:
    return None if value is None else str(quantize(value, places))


def _load(session: Session, metric: Metric, ids: list[str], geography: str, as_of) -> tuple[dict, dict]:
    """Published figures and reported growth, keeping only the measure's own frequency."""
    out = []
    for key in (metric.key, f"{metric.key}_yoy"):
        found = points(session, key, ids, geography, as_of)
        out.append({e: {d: p for d, p in s.items() if p.frequency == metric.frequency} for e, s in found.items()})
    return out[0], out[1]


def _four_figures(value: Decimal) -> Decimal:
    """Growth is reported to one decimal, so a figure worked out from it is only good to about four digits."""
    return Decimal(f"{value:.4g}").quantize(Decimal(1)) if abs(value) >= 1000 else Decimal(f"{value:.4g}")


def _pair(series: dict[date, Point], growth: dict[date, Point], before: date, after: date) -> tuple:
    """The two figures and, where the source states it, the growth between them.

    Two figures from one document are measured the same way. A published figure from another
    document is the last choice, because publishers count revenue differently.
    """
    now, then = series.get(after), series.get(before)
    late = Figure(now.value, PUBLISHED, now) if now else None
    if now and then and then.document_id == now.document_id:
        return Figure(then.value, PUBLISHED, then), late, None
    rate = growth.get(after)
    if (
        now
        and rate
        and rate.document_id == now.document_id
        and rate.scope == now.scope
        and rate.value > -100
        and (after.year - before.year, after.month) == (1, before.month)
    ):
        earlier = _four_figures(now.value / (1 + rate.value / 100))
        return Figure(earlier, WORKED_OUT, rate), late, rate.value
    return (Figure(then.value, PUBLISHED, then) if then else None), late, None


def _available(series: dict, growth: dict) -> dict[int, dict[int, int]]:
    """month -> year -> number of companies with a figure."""
    counts: dict[int, dict[int, set]] = defaultdict(lambda: defaultdict(set))
    for entity_id, known in series.items():
        for day, point in known.items():
            counts[day.month][day.year].add(entity_id)
            rate = growth.get(entity_id, {}).get(day)
            if rate and rate.document_id == point.document_id:
                counts[day.month][day.year - 1].add(entity_id)
    return {m: {y: len(ids) for y, ids in sorted(years.items())} for m, years in counts.items()}


def _month_label(month: int, frequency: str) -> str:
    if frequency == "quarterly":
        return {6: "April to June", 9: "July to September", 12: "October to December", 3: "January to March"}.get(
            month, f"Quarter to {date(2000, month, 1):%B}"
        )
    return f"Year to {date(2000, month, 1):%B}" if frequency == "annual" else f"{date(2000, month, 1):%B}"


def _start(months: dict[int, dict[int, int]]) -> tuple[int, int]:
    """The month and later year to open on: the newest pair that most companies have reached.

    When the first few companies report a new quarter, the page stays on the last full one.
    """
    pairs = [
        (later, month, min(count, known[earlier]))
        for month, known in months.items()
        for (earlier, _), (later, count) in pairwise(known.items())
    ]
    most = max(n for *_, n in pairs)
    later, month, _ = max(p for p in pairs if p[2] * 2 >= most)
    return month, later


def choices(session: Session, code: str, as_of: date | datetime | None = None) -> dict[str, dict[int, dict[int, int]]]:
    """Every measure of a group that has at least two years: best first.

    measure -> month -> year -> companies. The first month is the one to open on.
    """
    profile = get_registry().profile(node(session, code).profile)
    ids = [p.entity.id for p in eligible(session, profile, code, as_of)[0]]
    found = {}
    for key, metric in profile.metrics.items():
        if metric.is_growth:
            continue
        months = _available(*_load(session, metric, ids, "All India", as_of))
        usable = {m: years for m, years in months.items() if len(years) > 1}
        if usable:
            first, _ = _start(usable)
            order = sorted(usable, key=lambda m: (m == first, max(usable[m]), m), reverse=True)
            found[key] = {m: usable[m] for m in order}
    # The main measure first, then the longest record. One that few companies have never opens a page.
    companies = {key: max(max(years.values()) for years in months.values()) for key, months in found.items()}
    most = max(companies.values(), default=0)
    return dict(
        sorted(
            found.items(),
            key=lambda kv: (companies[kv[0]] * 2 < most, kv[0] != profile.headline, -sum(map(len, kv[1].values()))),
        )
    )


def compare_years(
    session: Session,
    code: str,
    metric_key: str | None = None,
    *,
    month: int | None = None,
    earlier: int | None = None,
    later: int | None = None,
    peers: list[str] | None = None,
    as_of: date | datetime | None = None,
) -> dict:
    item = node(session, code)
    if item is None:
        raise KeyError(f"unknown industry {code!r}")
    profile = get_registry().profile(item.profile)
    options = choices(session, code, as_of)
    metric_key = metric_key or next(iter(options), profile.headline)
    if metric_key not in profile.metrics:
        raise KeyError(f"{metric_key!r} is not defined for {profile.name}")
    metric = profile.metrics[metric_key]
    months = options.get(metric_key, {})
    result = {
        "industry": {"code": code, "name": item.name},
        "metric": {
            "key": metric_key,
            "label": metric.label,
            "unit": metric.unit,
            "unit_label": UNIT_LABELS.get(metric.unit, metric.unit),
            "is_ratio": metric.is_ratio,
        },
        "available": [
            {"month": m, "label": _month_label(m, metric.frequency), "years": list(years), "companies": years}
            for m, years in months.items()
        ],
        "rows": [],
        "missing": [],
        "total": None,
        "notes": [],
        "yearly": {},
    }
    if not months:
        result["notes"].append("Only one year is on file for this measure, so there is nothing to compare yet.")
        return result
    month = month or next(iter(months))
    if month not in months:
        raise ValueError(f"{metric.label} has no two years for month {month}")
    later = later or _start({month: months[month]})[1]
    years = list(months[month])
    earlier = earlier or max((y for y in years if y < later), default=years[0])
    if earlier >= later:
        raise ValueError("the first year must come before the second")
    before, after = month_end(earlier, month), month_end(later, month)
    members, _ = eligible(session, profile, code, as_of)
    names = {p.entity.id: p.entity.name for p in members if not peers or p.entity.id in peers}
    series, growth = _load(session, metric, list(names), "All India", as_of)
    result |= {"month": month, "earlier": earlier, "later": later, "period": _month_label(month, metric.frequency)}

    for entity_id, name in names.items():
        then, now, rate = _pair(series.get(entity_id, {}), growth.get(entity_id, {}), before, after)
        if not then or not now:
            if then or now:
                result["missing"].append({"name": name, "reason": f"no {earlier if now else later} figure"})
            continue
        result["rows"].append(_row(metric, entity_id, name, then, now, rate, before, after))
    result["rows"].sort(key=lambda r: Decimal(r["later"]), reverse=True)
    result["without_figures"] = len(names) - len(result["rows"]) - len(result["missing"])
    if not metric.is_ratio:
        result["total"] = _total(result["rows"])
    result["yearly"] = _yearly(series, names, years, month)
    _notes(result)
    return result


def _row(metric: Metric, entity_id, name, then: Figure, now: Figure, rate, before: date, after: date) -> dict:
    row = {
        "entity_id": entity_id,
        "name": name,
        "earlier": str(then.value),
        "later": str(now.value),
        "how": then.how,
        "change": None,
        "percent": None,
        "points": None,
        "note": "",
        "source": now.point.source(),
        "earlier_source": then.point.source(),
    }
    broken = next(
        (b for b in get_registry().breaks_for(metric.key, entity_id) if before < b.first_period <= after), None
    )
    if broken:
        return row | {"note": f"Change not shown: what is counted changed in {broken.first_period:%B %Y}."}
    if then.point.scope != now.point.scope:
        return row | {"note": "Change not shown: the two figures cover different parts of the company."}
    result = change(now.value, then.value, is_ratio=metric.is_ratio, minimum_base=Decimal(0))
    percent = rate if rate is not None else result.relative_pct
    row |= {
        "change": _text(result.absolute, 1),
        "percent": _text(percent),
        "points": _text(result.percentage_points),
        "note": result.note or "",
    }
    if percent is not None and not UNUSUAL[0] <= percent <= UNUSUAL[1]:
        row["note"] = "Unusually large change. Not checked against the company filing."
    return row


def _total(rows: list[dict]) -> dict | None:
    """Sum of the companies that have both years and a clean comparison."""
    clean = [r for r in rows if r["change"] is not None and not r["note"]]
    if not clean:
        return None
    then, now = (sum(Decimal(r[k]) for r in clean) for k in ("earlier", "later"))
    return {
        "companies": len(clean),
        "left_out": len(rows) - len(clean),
        "earlier": str(then),
        "later": str(now),
        "change": _text(now - then, 1),
        "percent": _text((now - then) / then * 100) if then > 0 else None,
    }


def _yearly(series: dict, names: dict, years: list[int], month: int) -> dict[str, dict[int, str]]:
    """Published figures for every year on file. Only worth showing for three years or more."""
    if len(years) < 3:
        return {}
    days = {y: month_end(y, month) for y in years}
    table = {e: {y: str(series[e][d].value) for y, d in days.items() if d in series[e]} for e in names if series.get(e)}
    kept = {e: v for e, v in table.items() if len(v) > 1}
    return dict(sorted(kept.items(), key=lambda kv: Decimal(kv[1][max(kv[1])]), reverse=True))


def _notes(result: dict) -> None:
    total, rows = result["total"], result["rows"]
    if total and total["left_out"]:
        result["notes"].append(
            f"{total['left_out']} of {len(rows)} companies are left out of the total because their change is unusual "
            "or cannot be compared. They are marked in the table."
        )
    if any(r["how"] == WORKED_OUT for r in rows):
        result["notes"].append(
            f"Most {result['earlier']} figures are worked out from the {result['later']} figure and the growth rate "
            "reported with it, and rounded to four digits."
            if sum(r["how"] == WORKED_OUT for r in rows) * 2 > len(rows)
            else f"Some {result['earlier']} figures are worked out from the growth rate reported with the "
            f"{result['later']} figure, and rounded to four digits."
        )
    if len({r["source"]["scope"] for r in rows}) > 1:
        result["notes"].append("Some companies report for the whole group and some for the parent company alone.")


def _full_quarter(series: dict[str, dict[date, Point]]) -> date | None:
    """The newest quarter that most companies have reported."""
    counts = Counter(d for known in series.values() for d in known)
    most = max(counts.values(), default=0)
    return max((d for d, n in counts.items() if n * 2 >= most), default=None)


def _sector_metric(profile: Profile, wanted: str | None) -> Metric:
    return profile.metrics[wanted or "revenue"]


def compare_sectors(session: Session, as_of: date | datetime | None = None) -> dict:
    """Every sector, latest quarter against the same quarter a year before, like for like."""
    registry = get_registry()
    loaded: dict[str, tuple[dict, dict]] = {}
    rows = []
    after = None
    for item in config()["sectors"]:
        metric = _sector_metric(registry.profile(item["profile"]), item.get("year_measure"))
        if metric.key not in loaded:
            loaded[metric.key] = _load(session, metric, None, "All India", as_of)
        series, growth = loaded[metric.key]
        after = after or _full_quarter(series)
        if after is None:
            break
        before = month_end(after.year - 1, after.month)
        pairs = []
        for p in participants(session, item["code"], as_of):
            e = p.entity.id
            then, now, rate = _pair(series.get(e, {}), growth.get(e, {}), before, after)
            if then and now:
                pairs.append(_row(metric, e, p.entity.name, then, now, rate, before, after))
        total = _total(pairs)
        rows.append(
            {
                "sector": item["name"],
                "code": item["code"],
                "measure": metric.label,
                **(total or {"companies": 0, "left_out": 0, "earlier": None, "later": None}),
                **({} if total else {"change": None, "percent": None}),
            }
        )
    return {
        "period": _month_label(after.month, "quarterly") if after else None,
        "earlier": after.year - 1 if after else None,
        "later": after.year if after else None,
        "rows": rows,
        "notes": [
            "Each line adds up the same companies in both years. It is not the size of the whole industry.",
            "A company that belongs to several sectors counts in each of them, so do not add the lines together.",
        ],
    }
