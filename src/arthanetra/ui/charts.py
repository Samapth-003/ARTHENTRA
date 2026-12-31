"""Plotly charts. A colour belongs to a company, not to its rank, and never carries meaning alone."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from textwrap import wrap

import plotly.graph_objects as go

from .text import scale_of

INK, GOLD, SLATE, MUTED, GRID = "#d9dee6", "#c8a24a", "#66779a", "#98a2b3", "#2a3240"
SURFACE = "#12161d"
# Validated for colour-blind separation in this order, on the dark surface.
SERIES = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"]
DASHES = ["solid", "dash", "dot", "dashdot", "longdash", "longdashdot", "solid", "dash"]
FONT = dict(family="Source Sans Pro, Segoe UI, Arial, sans-serif", color=INK, size=14)
CONFIG = {"displaylogo": False, "modeBarButtonsToRemove": ["lasso2d", "select2d", "autoScale2d"], "responsive": True}


def colours(entity_ids: list[str]) -> dict[str, tuple[str, str]]:
    """Fixed by position in the full participant list, so filtering never repaints a company."""
    return {e: (SERIES[i % 8], DASHES[i % 8]) for i, e in enumerate(entity_ids)}


def _layout(fig: go.Figure, height: int, **extra) -> go.Figure:
    fig.update_layout(
        height=height,
        font=FONT,
        paper_bgcolor=SURFACE,
        plot_bgcolor=SURFACE,
        margin=dict(l=8, r=16, t=16, b=8),
        hoverlabel=dict(font_size=13, bgcolor="#1a202b", bordercolor=GRID, font_color=INK),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, title=None),
        **extra,
    )
    fig.update_xaxes(gridcolor=GRID, linecolor=GRID, zeroline=False, tickfont_color=MUTED, automargin=True)
    fig.update_yaxes(gridcolor=GRID, linecolor=GRID, zeroline=False, tickfont_color=MUTED, automargin=True)
    return fig


def _scaled(fig: go.Figure, values: list[float], unit: str) -> tuple[int, str]:
    """Counts are drawn in crore or lakh, never in millions, and the axis says so."""
    size, name = scale_of(max((abs(v) for v in values), default=0), unit)
    title = f"{name} {unit}".strip()
    fig.update_yaxes(title_text=title or None, title_font_color=MUTED, tickformat=",", exponentformat="none")
    return size, name


def bars(rows: list[dict], unit: str, field: str = "value", highlight: str | None = None) -> go.Figure:
    """One measure, one hue, value at the tip. ``highlight`` lets one company stand out."""
    rows = [r for r in rows if r.get(field) is not None][::-1]
    values = [float(Decimal(r[field])) for r in rows]
    texts = [_short(v, unit) for v in values]
    fig = go.Figure(
        go.Bar(
            x=values,
            y=[_label(r["name"]) for r in rows],
            orientation="h",
            marker=dict(
                color=[GOLD if highlight in (None, r.get("entity_id")) else SLATE for r in rows], cornerradius=4
            ),
            width=min(0.62, 0.08 * len(rows) + 0.3),
            text=texts,
            textposition="outside",
            cliponaxis=False,
            textfont_color=INK,
            hovertemplate="%{y}<br>%{x:,.2f} " + unit + "<extra></extra>",
        )
    )
    low, high = min(values, default=0), max(values, default=1)
    pad = (max(high, 0) - min(low, 0)) * 0.6 or 1
    fig.update_xaxes(
        range=[min(low, 0) - (pad if low < 0 else 0), max(high, 0) + pad], showticklabels=False, showgrid=False
    )
    fig.add_vline(x=0, line_color=MUTED, line_width=1)
    _layout(fig, 70 + 34 * max(len(rows), 1), showlegend=False)
    return fig.update_yaxes(showgrid=False)


def _label(name: str) -> str:
    return "<br>".join(wrap(re.sub(r",? (Limited|Ltd)\.?$", "", name, flags=re.I), 18))


def two_years(rows: list[dict], earlier: int, later: int, unit: str) -> go.Figure:
    """Two bars per company: the earlier year recedes, the later one stands out."""
    rows = rows[::-1]
    fig = go.Figure()
    # Horizontal groups are drawn bottom up, so the later year is added first to sit below the earlier one.
    for year, field, colour in ((later, "later", GOLD), (earlier, "earlier", SLATE)):
        values = [float(Decimal(r[field])) for r in rows]
        fig.add_bar(
            x=values,
            y=[_label(r["name"]) for r in rows],
            name=str(year),
            orientation="h",
            marker=dict(color=colour, cornerradius=3),
            text=[_short(v, unit) for v in values],
            textposition="outside",
            cliponaxis=False,
            textfont_color=INK,
            hovertemplate="%{y}, " + str(year) + "<br>%{x:,.2f} " + unit + "<extra></extra>",
        )
    high = max((float(Decimal(r[f])) for r in rows for f in ("earlier", "later")), default=1)
    low = min((float(Decimal(r[f])) for r in rows for f in ("earlier", "later")), default=0)
    pad = (max(high, 0) - min(low, 0)) * 0.6 or 1
    fig.update_xaxes(
        range=[min(low, 0) - (pad if low < 0 else 0), max(high, 0) + pad], showticklabels=False, showgrid=False
    )
    _layout(fig, 90 + 58 * max(len(rows), 1), barmode="group", bargap=0.35, bargroupgap=0.08)
    fig.update_layout(legend_traceorder="reversed")
    return fig.update_yaxes(showgrid=False)


def _short(value: float, unit: str) -> str:
    if unit == "%":
        return f"{value:,.2f}%"
    size = abs(value)
    for limit, name in ((1e7, "crore"), (1e5, "lakh")):
        if size >= limit and "₹" not in unit:
            return f"{value / limit:,.2f} {name}"
    return f"{value:,.0f}" if size >= 1000 or value == int(value) else f"{value:,.2f}"


def history(
    series: dict[str, dict[date, float]],
    names: dict[str, str],
    palette: dict,
    unit: str,
    breaks: dict[str, list[date]] | None = None,
) -> go.Figure:
    """One line per company. The line is cut where the definition changed."""
    fig = go.Figure()
    size, name = _scaled(fig, [v for known in series.values() for v in known.values()], unit)
    for entity_id, points in series.items():
        colour, dash = palette[entity_id]
        xs, ys = [], []
        for period in sorted(points):
            if any(xs and xs[-1] and xs[-1] < b <= period for b in (breaks or {}).get(entity_id, [])):
                xs.append(None)
                ys.append(None)
            xs.append(period)
            ys.append(points[period] / size)
        fig.add_scatter(
            x=xs,
            y=ys,
            name=names[entity_id],
            mode="lines+markers" if len(points) < 6 else "lines",
            line=dict(color=colour, width=2, dash=dash),
            marker_size=8,
            connectgaps=False,
            hovertemplate="%{y:,.2f}" + f" {name}".rstrip() + "<extra>" + names[entity_id] + "</extra>",
        )
    for day in sorted({b for e, known in series.items() for b in (breaks or {}).get(e, []) if min(known) < b}):
        fig.add_vline(x=day.isoformat(), line=dict(color=MUTED, width=1.5, dash="dash"))
    days = sorted({d for known in series.values() for d in known})
    if len(days) < 6:
        fig.update_xaxes(tickvals=days, ticktext=[f"{d:%b %Y}" for d in days])
    return _layout(fig, 420, hovermode="x unified")


def record(points: dict[date, float], unit: str, labels: dict[date, str], breaks: list[date]) -> go.Figure:
    """One company, one measure. Bars for a short record, a line for a long one."""
    fig = go.Figure()
    days = sorted(points)
    size, name = _scaled(fig, list(points.values()), unit)
    ending = f" {name}".rstrip()
    hover = "%{text}: %{y:,.2f}" + ending + "<extra></extra>"
    if len(days) <= 12:
        fig.add_bar(
            x=[labels[d] for d in days],
            y=[points[d] / size for d in days],
            text=[labels[d] for d in days],
            textposition="none",
            marker=dict(color=GOLD, cornerradius=4),
            width=0.6 if len(days) > 3 else 0.35,
            hovertemplate=hover,
        )
        fig.update_xaxes(type="category")
    else:
        xs, ys, texts = [], [], []
        for d in days:
            if any(xs and xs[-1] and xs[-1] < b <= d for b in breaks):
                xs, ys, texts = [*xs, None], [*ys, None], [*texts, ""]
            xs, ys, texts = [*xs, d], [*ys, points[d] / size], [*texts, labels[d]]
        line = dict(color=GOLD, width=2)
        fig.add_scatter(x=xs, y=ys, text=texts, mode="lines", line=line, hovertemplate=hover)
        for b in breaks:
            if days[0] < b <= days[-1]:
                fig.add_vline(x=b.isoformat(), line=dict(color=MUTED, width=1.5, dash="dash"))
    return _layout(fig, 300, showlegend=False)


def forecast(past: dict[date, float], items: list[dict], unit: str, months: int = 36) -> go.Figure:
    """History, point forecasts with their range, and nothing joined that was not published."""
    periods = sorted(past)[-months:]
    fig = go.Figure()
    size, name = _scaled(fig, [past[p] for p in periods], unit)
    ending = f" {name}".rstrip()
    items = [f | {k: f[k] / size if f[k] is not None else None for k in ("point", "low", "high")} for f in items]
    fig.add_scatter(
        x=periods,
        y=[past[p] / size for p in periods],
        name="Published",
        mode="lines",
        line=dict(color=SERIES[0], width=2),
        hovertemplate="%{x|%b %Y}: %{y:,.2f}" + ending + "<extra>Published</extra>",
    )
    banded = all(f["low"] is not None for f in items)
    error = (
        dict(
            type="data",
            symmetric=False,
            array=[f["high"] - f["point"] for f in items],
            arrayminus=[f["point"] - f["low"] for f in items],
            color=GOLD,
            thickness=2,
            width=8,
        )
        if banded
        else None
    )
    fig.add_scatter(
        x=[f["target"] for f in items],
        y=[f["point"] for f in items],
        mode="markers",
        error_y=error,
        name="Forecast with 80% range" if banded else "Forecast",
        marker=dict(color=GOLD, size=11, symbol="diamond", line=dict(color=SURFACE, width=2)),
        hovertemplate="%{x|%b %Y}: %{y:,.2f}" + ending + "<extra>Forecast</extra>",
    )
    return _layout(fig, 380)


def errors(rows: list[dict]) -> go.Figure:
    """Mean error by method in the final block."""
    return bars([{"name": r["label"], "value": str(r["error"])} for r in sorted(rows, key=lambda r: r["error"])], "%")
