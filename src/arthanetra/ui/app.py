"""The Streamlit dashboard."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pandas as pd
import streamlit as st

from arthanetra import __version__
from arthanetra.catalogue import overview, service
from arthanetra.catalogue import sectors as catalogue_sectors
from arthanetra.catalogue.sectors import config, groups_of
from arthanetra.cli import setup
from arthanetra.db import session_scope, utcnow
from arthanetra.forecasting import service as forecasting
from arthanetra.ingestion import corrections, uploads
from arthanetra.metrics.compare import compare, composite, eligible
from arthanetra.metrics.registry import get_registry
from arthanetra.metrics.series import points
from arthanetra.metrics.years import choices, compare_sectors, compare_years
from arthanetra.research import about, developments, report
from arthanetra.research.ask import ask
from arthanetra.settings import get_settings
from arthanetra.ui import charts
from arthanetra.ui.text import plain
from arthanetra.units import UNIT_LABELS

st.set_page_config("ARTHANETRA Research AI", page_icon=":material/monitoring:", layout="wide")
# The hosting service adds its own buttons at the top right, such as a link to the source code. They stay hidden.
st.html("""<style>
.block-container{padding-top:3.4rem;max-width:1240px}
h1{font-size:2rem!important;font-weight:600!important} h2{font-size:1.35rem!important;font-weight:600!important}
h3{font-size:1.1rem!important;font-weight:600!important}
[data-testid=stHeadingDivider]{background:#3a4354!important}
[data-testid=stMetricValue]{font-size:1.35rem;white-space:normal;line-height:1.3}
[data-testid=stMetricLabel] p,[data-testid=stCaptionContainer],[data-testid=stCaptionContainer] p{color:#98a2b3!important;opacity:1!important}
[data-testid=stMultiSelect] [data-tag]{background:#2a3240!important;color:#d9dee6!important}
blockquote,blockquote p{color:#d9dee6!important;opacity:1!important} blockquote{border-left-color:#c8a24a!important}
[data-testid=stToolbarActions],[data-testid=stAppDeployButton]{display:none!important}
:focus-visible{outline:2px solid #c8a24a!important;outline-offset:2px}
@media(max-width:640px){.block-container{padding-left:1rem;padding-right:1rem} h1{font-size:1.55rem!important}}
</style>""")


@st.cache_resource(show_spinner="Preparing the database. The first start can take up to a minute.")
def _ready() -> bool:
    setup()
    return True


_ready()
STATUS = {
    "proposed": "◇ Proposed",
    "approved": "◆ Approved",
    "started": "▶ Started",
    "completed": "✓ Completed",
    "cancelled": "✕ Cancelled",
    "reported": "● Reported",
}
KINDS = {
    "regulator": "Regulator",
    "ministry": "Ministry",
    "issuer": "Company filing or company website",
    "exchange": "Stock exchange",
    "press": "Press report",
}
NEWS_ROWS = 8
CHART_ROWS = 20
YEAR_ROWS = 12


def number(value, unit: str = "") -> str:
    if value is None or value == "":
        return "n/a"
    text = report._number(str(value))
    return f"₹{text}{unit[1:]}" if unit.startswith("₹") else f"{text}%" if unit == "%" else text


def signed(value, unit: str = "") -> str:
    if value in (None, ""):
        return "n/a"
    text = number(str(abs(Decimal(value))), unit)
    return f"{'+' if Decimal(value) >= 0 else '−'}{text}"


def table_of(rows: list[dict], **options) -> None:
    """A table without the columns that would be empty from top to bottom."""
    kept = [c for c in rows[0] if any(r.get(c) not in (None, "", "n/a") for r in rows)] if rows else []
    options.setdefault("column_config", {"Source": st.column_config.LinkColumn(display_text="Open")})
    st.dataframe(pd.DataFrame([{c: r.get(c) for c in kept} for r in rows]), hide_index=True, **options)


# ---- shared filters -------------------------------------------------------------------------------------------------
def sidebar(session) -> dict:
    nodes = overview.tree(session)
    research = {n["code"]: n for n in nodes if n["scheme"] == "research"}
    sectors = {s["name"]: [c for c in groups_of(s) if c in research] for s in config()["sectors"]}
    # Without the exchange lists many sectors hold no company. An empty page helps nobody.
    sectors = {name: codes for name, codes in sectors.items() if any(research[c]["participants"] for c in codes)}
    # Groups that an import pack added and no sector claims yet.
    if extra := sorted(set(research) - {c for s in config()["sectors"] for c in groups_of(s)}):
        sectors["Other groups"] = extra
    official = {n["code"]: n for n in nodes if n["scheme"] == "official"}
    with st.sidebar:
        st.markdown("### ARTHANETRA  \nResearch AI")
        menus, foot = st.container(), st.container()
        view = foot.radio(
            "Classification",
            ["Sectors", "Official industry list"],
            help="Sectors are the platform's own list, and a company can be in several. The official list is the "
            "shared NSE and BSE classification.",
        )
        with menus:
            if view == "Sectors":
                sector = st.selectbox("Sector", list(sectors), help="Type to search the list.")
                whole = next((s["code"] for s in config()["sectors"] if s["name"] == sector), None)
                code = sectors[sector][0]
                if len(sectors[sector]) > 1:
                    code = st.selectbox(
                        "Group",
                        sectors[sector],
                        key=f"group-{sector}",
                        format_func=lambda c: (
                            f"{'All companies' if c == whole else research[c]['name']} ({research[c]['participants']})"
                        ),
                    )
            else:
                path = lambda c: " › ".join(reversed(_ancestors(official, c)))  # noqa: E731
                code = st.selectbox("Industry", list(official), format_func=path)
            dated = st.toggle(
                "Show what was known on a past date", help="Hides every document released after the date."
            )
            as_of = (
                st.date_input("Known by the end of", min(date(2026, 12, 23), date.today()), max_value=date.today())
                if dated
                else None
            )
            profile = get_registry().profile(service.node(session, code).profile)
            members, _ = eligible(session, profile, code, as_of)
            names = {p.entity.id: p.entity.name for p in members}
            saved = {p["name"]: [m for m in p["members"] if m in names] for p in overview.peer_sets(session, code)}
            choice = st.selectbox("Companies", ["All discovered", *saved, "Choose my own"], key=f"peers-{code}")
            peers = saved.get(choice) or None
            if choice == "Choose my own":
                default = [m for m in profile.default_peers if m in names] or list(names)[:4]
                peers = st.multiselect("Selected companies", list(names), default, format_func=names.get) or None
                if not get_settings().public:
                    with st.popover("Save this selection", width="stretch"):
                        title = st.text_input("Name")
                        if st.button("Save", disabled=not (title and peers)):
                            service.save_peer_set(session, title, code, peers, utcnow())
                            st.success("Saved.")
        foot.caption(f"Version {__version__}. No price targets or stock picks. Not investment advice.")
    return {
        "code": code,
        "as_of": as_of,
        "peers": peers,
        "names": names,
        "profile": profile,
        "node": service.node(session, code),
    }


def _ancestors(nodes: dict, code: str | None) -> list[str]:
    out = []
    while code in nodes:
        out.append(nodes[code]["name"])
        code = nodes[code]["parent"]
    return out


def metric_picker(session, ctx, key: str) -> str:
    ids = list(ctx["names"])
    metrics = ctx["profile"].metrics
    counts = {k: len(points(session, k, ids, as_of=ctx["as_of"])) for k in metrics}
    order = sorted(metrics, key=lambda k: (counts[k] == 0, k != ctx["profile"].headline))
    return st.selectbox(
        "Measure",
        order,
        key=f"{key}-{ctx['code']}",
        format_func=lambda k: metrics[k].label + ("" if counts[k] else " (no data yet)"),
    )


def scope_line(ctx, with_figures: int | None = None, named: bool = True) -> None:
    parts = [f"{len(ctx['peers'])} selected companies" if ctx["peers"] else f"{len(ctx['names'])} companies"]
    if with_figures is not None:
        parts.append(f"{with_figures} with this figure")
    if ctx["as_of"]:
        parts.append(f"known by the end of {ctx['as_of']:%d %b %Y}")
    text = ", ".join(parts)
    st.caption(f"{ctx['node'].name}: {text}" if named else text)


# ---- pages ----------------------------------------------------------------------------------------------------------
def page_overview(session, ctx):
    st.title(ctx["node"].name)
    table = compare(session, ctx["code"], peers=ctx["peers"], as_of=ctx["as_of"])
    scope_line(ctx, len(table["rows"]), named=False)
    unit = table["metric"]["unit_label"]
    if not table["rows"]:
        st.info(
            f"No {table['metric']['label'].lower()} figure is available for this group and date. The catalogue still "
            "lists its participants on the Data coverage page, and you can import figures on the Admin page."
        )
    else:
        st.header(f"{table['metric']['label']}, {table['period']}", divider="gray")
        if table["leaders"]:
            for column, leader in zip(st.columns(min(len(table["leaders"]), 3)), table["leaders"][:3], strict=False):
                shown = (
                    "%" if leader["unit"] == "percent" else " points" if leader["unit"] == "percentage points" else unit
                )
                value = leader["value"] if leader["kind"] in {"largest", "best_level"} else None
                text = number(value, shown) if value else signed(leader["value"], shown if shown != " points" else "")
                column.metric(
                    leader["label"],
                    leader["name"],
                    f"{text}{shown if shown == ' points' else ''}",
                    delta_color="off",
                    delta_arrow="off",
                )
                column.caption(f"Ahead of {leader['runner_up']} by {number(leader['gap'])}")
        for text in table.get("explanations", []):
            st.markdown(f"**Why two leaders can differ:** {text}")
        left, right = st.columns([3, 2], gap="large")
        with left:
            st.plotly_chart(charts.bars(table["rows"][:CHART_ROWS], unit), config=charts.CONFIG, key="overview-bars")
            if len(table["rows"]) > CHART_ROWS:
                st.caption(f"The first {CHART_ROWS} of {len(table['rows'])}. The Compare page lists all of them.")
        with right:
            totals = table["totals"]
            if totals.get("denominator"):
                st.metric(totals["denominator_label"], number(totals["denominator"], unit))
            if totals.get("selected_net_change"):
                st.metric("Net change of the companies shown", signed(totals["selected_net_change"], unit))
            if totals.get("market_net_change"):
                st.metric("Net change of the whole market", signed(totals["market_net_change"], unit))
            for text in table["caveats"]:
                st.caption(text)
        source = table["rows"][0]["source"]
        if len({r["source"]["url"] for r in table["rows"]}) == 1:
            st.caption(f"Source: [{source['title']}]({source['url']}), released {source['released_at_ist']}.")
        else:
            st.caption("The Compare page links the source of each figure.")
    newest = compare(session, ctx["code"], peers=ctx["peers"], as_of=ctx["as_of"], view="latest")
    if len({r["period"] for r in newest["rows"]}) > 1:
        st.subheader("Newest figure from each company")
        st.dataframe(
            pd.DataFrame(
                [
                    {"Company": r["name"], "Period": r["period"], "Value": number(r["value"], unit)}
                    for r in newest["rows"]
                ]
            ),
            hide_index=True,
        )
        st.caption("Periods differ in this table, so it does not name a leader.")

    if events := developments.timeline(session, ctx["code"], 90, ctx["as_of"], ctx["peers"])[:5]:
        st.header("What changed", divider="gray")
        _events(events)
    if quotes := developments.statements(session, ctx["code"], ctx["as_of"], ctx["peers"])[:3]:
        st.header("What management said", divider="gray")
        _quotes(quotes)


MODES = ["Companies", "Year to year", "All sectors"]


def page_compare(session, ctx):
    st.title("Compare")
    mode = st.segmented_control("Compare by", MODES, default=MODES[0], label_visibility="collapsed") or MODES[0]
    {MODES[0]: _compare_companies, MODES[1]: _compare_years, MODES[2]: _compare_sectors}[mode](session, ctx)


def _movement(row: dict, ratio: bool, unit: str) -> dict:
    if ratio:
        return {"Change (points)": signed(row["points"])}
    return {"Change": signed(row["change"], unit), "Change %": signed(row["percent"], "%")}


def _compare_years(session, ctx):
    options = choices(session, ctx["code"], ctx["as_of"])
    scope_line(ctx)
    if not options:
        st.info("Only one year is on file for this group, so there is nothing to compare yet.")
        return
    labels = {k: m.label for k, m in ctx["profile"].metrics.items()}
    base = f"{ctx['code']}-{ctx['as_of']}"
    a, b, c, d = st.columns([4, 3, 2, 2])
    key = a.selectbox("Measure", list(options), format_func=labels.get, key=f"years-measure-{base}")
    probe = compare_years(session, ctx["code"], key, as_of=ctx["as_of"])
    periods = {p["month"]: p for p in probe["available"]}
    month = b.selectbox("Period", list(periods), format_func=lambda m: periods[m]["label"], key=f"month-{base}-{key}")
    years = periods[month]["years"]
    slot = f"{base}-{key}-{month}"
    later_years = years[:0:-1]
    opening = compare_years(session, ctx["code"], key, month=month, as_of=ctx["as_of"])["later"]
    later = d.selectbox("To year", later_years, later_years.index(opening), key=f"to-{slot}")
    before = [y for y in reversed(years) if y < later]
    earlier = c.selectbox("From year", before, key=f"from-{slot}-{later}")
    found = compare_years(
        session, ctx["code"], key, month=month, earlier=earlier, later=later, peers=ctx["peers"], as_of=ctx["as_of"]
    )
    unit, ratio, rows = found["metric"]["unit_label"], found["metric"]["is_ratio"], found["rows"]
    st.header(f"{found['metric']['label']}, {found['period']}: {earlier} and {later}", divider="gray")
    if not rows:
        st.info(f"No company has this figure for both {earlier} and {later}.")
    if total := found["total"]:
        cols = st.columns(3)
        cols[0].metric(str(earlier), number(total["earlier"], unit))
        cols[1].metric(str(later), number(total["later"], unit))
        cols[2].metric("Change", signed(total["percent"], "%"))
        st.caption(f"Sum of the {total['companies']} companies that can be compared. Not the size of the industry.")
    if rows:
        st.plotly_chart(
            charts.two_years(rows[:YEAR_ROWS], earlier, later, unit), config=charts.CONFIG, key="years-bars"
        )
        if len(rows) > YEAR_ROWS:
            st.caption(f"The chart shows the largest {YEAR_ROWS}. The table lists all {len(rows)}.")
        table_of(
            [
                {
                    "Company": r["name"],
                    str(earlier): number(r["earlier"], unit),
                    str(later): number(r["later"], unit),
                    **_movement(r, ratio, unit),
                    f"{earlier} figure": r["how"],
                    "Source": r["source"]["url"],
                    "Note": r["note"],
                }
                for r in rows
            ]
        )
        for text in found["notes"]:
            st.caption(text)
    if count := len(found["missing"]) + found["without_figures"]:
        with st.expander(f"Companies not compared ({count})"):
            if found["missing"]:
                st.write(report.named(found["missing"], 40))
            if found["without_figures"]:
                st.write(f"{found['without_figures']} companies have no figure for either year.")
    if found["yearly"]:
        st.header(f"Every year on file, {found['period']}", divider="gray")
        table_of(
            [
                {"Company": ctx["names"][e], **{str(y): number(v.get(y), unit) for y in reversed(years)}}
                for e, v in found["yearly"].items()
            ]
        )
        for text in sorted({b.reason for e in found["yearly"] for b in get_registry().breaks_for(key, e)}):
            st.caption(f"What is counted changed: {text}")


def _compare_sectors(session, ctx):
    found = compare_sectors(session, ctx["as_of"])
    if not found["later"]:
        st.info("No quarterly figure was released by the chosen date.")
        return
    earlier, later = str(found["earlier"]), str(found["later"])
    st.header(f"Revenue by sector, {found['period']}: {earlier} and {later}", divider="gray")
    with_total = sorted(
        (r for r in found["rows"] if r["percent"] is not None), key=lambda r: Decimal(r["percent"]), reverse=True
    )
    table_of(
        [
            {
                "Sector": r["sector"],
                "Measure": r["measure"],
                "Companies compared": r["companies"],
                f"{earlier} (₹ crore)": round(float(r["earlier"])),
                f"{later} (₹ crore)": round(float(r["later"])),
                "Change %": float(r["percent"]),
            }
            for r in with_total
        ],
        height=560,
        column_config={
            f"{earlier} (₹ crore)": st.column_config.NumberColumn(format="localized"),
            f"{later} (₹ crore)": st.column_config.NumberColumn(format="localized"),
            "Change %": st.column_config.NumberColumn(format="%+.1f%%"),
        },
    )
    for text in found["notes"]:
        st.caption(text)
    if none := [r["sector"] for r in found["rows"] if r["percent"] is None]:
        st.caption(f"No comparison yet: {', '.join(none)}.")


def _notes_of(row: dict) -> list[str]:
    """Reasons a change is withheld. An empty cell already says that a period is not on file."""
    found = [row["previous"].get("note"), row["year_ago"].get("note")]
    return [n for n in found if n and "not reported" not in n]


def _compare_companies(session, ctx):
    a, b, c = st.columns([3, 2, 2])
    with a:
        key = metric_picker(session, ctx, "compare")
    view = b.selectbox(
        "Period",
        ["common", "latest"],
        format_func={"common": "Latest shared period", "latest": "Newest per company"}.get,
    )
    areas = _areas(session, key, tuple(ctx["names"]))
    area = c.selectbox("Area", areas) if len(areas) > 1 else "All India"
    table = compare(session, ctx["code"], key, peers=ctx["peers"], view=view, as_of=ctx["as_of"], geography=area)
    unit = table["metric"]["unit_label"]
    if not table["rows"]:
        st.info("No figure for this measure was released by the chosen date.")
    else:
        for leader in table["leaders"]:
            st.markdown(f"**{leader['label']}:** {leader['name']}, ahead of {leader['runner_up']}.")
        for text in [*table.get("explanations", []), *table["caveats"]]:
            st.caption(text)
        ratio = table["metric"]["is_ratio"]
        rows = []
        for r in table["rows"]:
            row = {"Company": r["name"], "Period": r["period"], "Value": number(r["value"], unit)}
            if r.get("share_of_total"):
                row["Share of all India"] = f"{r['share_of_total']}%"
            if r.get("share_of_participants"):
                row["Share of participants with data"] = f"{r['share_of_participants']}%"
            if r.get("share_of_selected"):
                row["Share of selected group"] = f"{r['share_of_selected']}%"
            row["Change" + (" (points)" if ratio else "")] = signed(
                r["previous"].get("points" if ratio else "absolute"), "" if ratio else unit
            )
            if not ratio:
                row["Change %"] = signed(r["previous"].get("percent"), "%")
            row["Over a year"] = (
                signed(r["year_ago"].get("points"), "") + " points"
                if r["year_ago"].get("points")
                else signed(r["year_ago"].get("percent"), "%")
            )
            row |= {
                "Scope": r["scope"] if len({x["scope"] for x in table["rows"]}) > 1 else None,
                "Source": r["source"]["url"],
                "Note": next((n for n in _notes_of(r) if n), ""),
            }
            rows.append(row)
        table_of(rows)
        if table["totals"].get("median_change_percent"):
            st.caption(
                f"Median change {table['totals']['median_change_percent']}%. {table['totals']['median_change_note']}"
            )
        if none := [*table["missing"], *table["excluded"]]:
            with st.expander(f"Companies without a comparable figure ({len(none)})"):
                st.write(report.named(none, 40))

    data = points(session, key, list(ctx["names"]), area, ctx["as_of"])
    if data and max(len(s) for s in data.values()) > 1:
        st.header("History", divider="gray")
        ranked = [r["entity_id"] for r in table["rows"]]
        chosen = st.multiselect(
            "Lines (up to 8)",
            list(data),
            [e for e in ranked if e in data][:4],
            max_selections=8,
            format_func=lambda e: ctx["names"][e],
            key=f"lines-{key}-{ctx['code']}",
        )
        breaks = {e: [b.first_period for b in get_registry().breaks_for(key, e)] for e in chosen}
        if chosen:
            order = [
                *[p for p in ctx["profile"].default_peers if p in ctx["names"]],
                *[n for n in ctx["names"] if n not in ctx["profile"].default_peers],
            ]
            st.plotly_chart(
                charts.history(
                    {e: {d: float(p.value) for d, p in data[e].items()} for e in chosen},
                    ctx["names"],
                    charts.colours(order),
                    unit,
                    breaks,
                ),
                config=charts.CONFIG,
                key="history",
            )
        notes: dict[tuple, list[str]] = {}
        for e in chosen:
            for b in get_registry().breaks_for(key, e):
                drawn = min(data[e]) < b.first_period
                notes.setdefault(
                    (("Dashed line" if drawn else "Series starts") + f" {b.first_period:%b %Y}", b.reason), []
                ).append(ctx["names"][e])
        for (label, reason), affected in notes.items():
            st.caption(f"{label}, {', '.join(affected)}: {reason}")
        with st.expander("Show the history as a table"):
            st.dataframe(
                pd.DataFrame(
                    {ctx["names"][e]: {d: float(p.value) for d, p in data[e].items()} for e in chosen}
                ).sort_index(ascending=False)
            )

    if ctx["profile"].composite:
        st.header("Combined operating view", divider="gray")
        score = composite(session, ctx["code"], peers=ctx["peers"], as_of=ctx["as_of"])
        st.caption(f"{score['name']}. {score['review_status']}.")
        if score["status"] == "suppressed":
            st.info("Not shown. " + " ".join(score["reasons"]))
        else:
            st.markdown(
                f"**{score['conclusion']}** ({score['sensitivity']['weight_sets']} weight sets, each weight moved by 20%)"
            )
            st.dataframe(
                pd.DataFrame(
                    [{"Company": s["name"], "Score out of 100": s["score"], **s["parts"]} for s in score["scores"]]
                ),
                hide_index=True,
            )
        with st.expander("Thresholds and weights"):
            st.write(score["formula"])
            st.dataframe(
                pd.DataFrame(
                    [{"Indicator": k, **{a: str(b) for a, b in v.items()}} for k, v in score["indicators"].items()]
                ),
                hide_index=True,
            )


def _stamp(session) -> tuple:
    """Changes with any new figure, event, upload or correction, so that saved results are never stale."""
    from sqlalchemy import func, select

    from arthanetra.models import AuditEntry, Event, Observation

    newest = [session.scalar(select(func.max(table.id))) for table in (Observation, Event, AuditEntry)]
    return (*newest, date.today())


@st.cache_data(ttl=3600, max_entries=60, show_spinner="Preparing the report.")
def _brief(_session, code: str, peers: tuple | None, as_of, stamp: tuple) -> tuple[str, dict[str, bytes]]:
    """One report and its files, shared by every visitor who asks for the same one."""
    brief = report.build(_session, code, list(peers) if peers else None, as_of)
    text = report.to_markdown(brief)
    files = {
        "pdf": report.to_pdf(brief),
        "csv": report.to_csv(brief),
        "md": text.encode(),
        "zip": report.to_snapshot(brief),
    }
    return text, files


@st.cache_data(ttl=3600, max_entries=4, show_spinner=False)
def _sector_table(_session, stamp: tuple) -> list[dict]:
    return catalogue_sectors.overview(_session)


@st.cache_data(ttl=600)
def _areas(_session, metric: str, ids: tuple) -> list[str]:
    from sqlalchemy import select

    from arthanetra.models import Observation

    found = set(
        _session.scalars(
            select(Observation.geography).where(Observation.metric == metric, Observation.entity_id.in_(ids)).distinct()
        )
    )
    return ["All India", *sorted(found - {"All India"})]


def page_company(session, ctx):
    st.title("Company detail")
    text = st.text_input(
        "Find any company by name, former name, symbol or ISIN", placeholder="For example: Jio, BSENL, SBI"
    )
    held = points(session, ctx["profile"].headline, list(ctx["names"]), as_of=ctx["as_of"])
    size = {e: float(series[max(series)].value) for e, series in held.items()}
    options = dict(sorted(ctx["names"].items(), key=lambda kv: (-size.get(kv[0], float("-inf")), kv[1])))
    if text:
        found = service.resolve(session, text, ctx["code"])
        if found.status == "ambiguous":
            st.warning(found.question)
        hits = {m.entity_id: m.name for m in found.matches} | {
            r["entity_id"]: r["name"] for r in service.search(session, text)
        }
        if not hits:
            st.info("No company in the catalogue matches. You can add it on the Admin page.")
            return
        options = hits
    if not options:
        st.info("This group has no participants yet.")
        return
    chosen = st.selectbox("Company", list(options), format_func=options.get)
    c = overview.company(session, chosen)
    st.header(c["name"], divider="gray")
    facts = [("Type", c["entity_type"]), ("Ownership", c["ownership"]), ("Status", c["status"])]
    for col, (label, value) in zip(st.columns(3), facts, strict=True):
        col.markdown(f":gray[{label}]  \n**{value.replace('_', ' ').capitalize()}**")
    if c["note"]:
        st.caption(c["note"])
    if c["listings"]:
        table_of(
            [
                {("ISIN" if k == "isin" else k.capitalize()): BOARDS.get(v, v) for k, v in row.items()}
                for row in c["listings"]
            ]
        )
    st.subheader("Latest figures")
    if c["metrics"]:
        table_of(
            [
                {
                    "Measure": m["label"],
                    "Value": number(m["value"], UNIT_LABELS.get(m["unit"], m["unit"])),
                    "Unit": ""
                    if m["unit"] in {"percent", "inr", "inr_crore"}
                    else UNIT_LABELS.get(m["unit"], m["unit"]),
                    "Period ended": m["period_end"],
                    "Scope": m["source"]["scope"],
                    "Released": m["source"]["released_at_ist"],
                    "Source": m["source"]["url"],
                }
                for m in c["metrics"]
            ]
        )
    else:
        st.info("No figure has been loaded for this company. That is missing data, not a zero.")
    left, right = st.columns(2, gap="large")
    with left:
        st.subheader("Why it is listed here")
        for m in c["memberships"]:
            link = f" [Evidence]({m['url']})" if m["url"] else ""
            st.markdown(f"- **{m['name']}** ({m['status']}). {m['evidence']}{link}")
    with right:
        st.subheader("Names and ownership")
        if c["aliases"]:
            st.markdown("Also known as: " + ", ".join(c["aliases"]))
        for r in c["relations"]:
            word = {
                "owns": "Owned by" if r["direction"] == "owner" else "Owns",
                "facility_of": "Part of" if r["direction"] == "owner" else "Includes",
            }.get(r["kind"], r["kind"].replace("_", " ").capitalize())
            st.markdown(f"- {word} **{r['other']}**")
    code = c["memberships"][0]["code"] if c["memberships"] else ctx["code"]
    events = developments.timeline(session, code, 365, ctx["as_of"], [chosen])
    if events := [e for e in events if e["entity_id"] == chosen]:
        st.subheader("Recent developments")
        _events(events)


def _events(rows: list[dict]) -> None:
    if not rows:
        st.info("No dated development is recorded for this selection.")
    for e in rows:
        when = ""
        if e["event_date"] and e["event_date"] != e["published_on"]:
            when = f"{'Takes effect' if e['event_date'] > e['published_on'] else 'Event date'} {e['event_date']}. "
        extra = " Corrected." if e["corrected"] else ""
        st.markdown(
            f"**{e['title']}**  \n{STATUS.get(e['stage'], e['stage'])} · {e['company']} · published "
            f"{e['published_on']} · [{e['source']}]({e['url']})  \n:gray[{when}{e['quality'].capitalize()} "
            f"source.{extra}]"
        )


def _quotes(rows: list[dict]) -> None:
    if not rows:
        st.info("No attributed management statement is recorded for this selection.")
    for s in rows:
        who = [
            s["speaker"],
            s["role"],
            s["company"] if s["company"] != s["speaker"] else "",
            s["locator"],
            s["said_on"],
        ]
        st.markdown(f"> “{s['quote']}”\n>\n> {', '.join(filter(None, who))} · [Source]({s['url']})")
        if s["check"]["status"] != "no measurable target":
            st.caption(f"Guidance check: {s['check']['status']}. {s['check']['note']}")


def page_developments(session, ctx):
    st.title("Developments")
    scope_line(ctx)
    a, b = st.columns(2)
    days = (
        a.segmented_control("Published in the last", [7, 30, 90, 365], default=90, format_func=lambda d: f"{d} days")
        or 90
    )
    rows = developments.timeline(session, ctx["code"], days, ctx["as_of"], ctx["peers"])
    kinds = sorted({r["category"] for r in rows})
    picked = b.multiselect("Type", kinds, format_func=str.capitalize)
    _events([r for r in rows if not picked or r["category"] in picked])
    st.header("Management statements", divider="gray")
    _quotes(developments.statements(session, ctx["code"], ctx["as_of"], ctx["peers"]))
    st.header("Where figures disagree", divider="gray")
    found = developments.disagreements(session, ctx["code"], ctx["as_of"])
    if found["conflicts"]:
        st.dataframe(pd.DataFrame(found["conflicts"]), hide_index=True)
    else:
        st.write("No two sources in the database give different figures for the same measure, scope and period.")
    if found["restatements"]:
        with st.expander(f"Figures later revised by the same publisher ({found['restatement_count']})"):
            st.dataframe(pd.DataFrame(found["restatements"]), hide_index=True)


def page_new(session, ctx):
    st.title("What’s new")
    a, b, c = st.columns(3)
    scope = a.segmented_control("Show", ["All sectors", ctx["node"].name], default="All sectors") or "All sectors"
    days = b.segmented_control("Published in the last", [7, 30, 90], default=7, format_func=lambda d: f"{d} days") or 7
    kind = c.segmented_control("Type", ["Everything", "Figures", "News"], default="Everything") or "Everything"
    code = None if scope == "All sectors" else ctx["code"]
    found = _whats_new(session, days, ctx["as_of"], code, _stamp(session))
    st.caption(
        "By the day each item was published. New releases are looked for once a day. Headlines are collected "
        "automatically and nobody checks them, so open the source before you rely on one."
    )
    keep = {"Figures": ("releases",), "News": ("news",)}.get(kind, ("releases", "news"))
    dated = [d | {k: [] for k in ("releases", "news") if k not in keep} for d in found["days"]]
    dated = [d for d in dated if d["releases"] or d["news"]]
    if found["days"] and not dated:
        st.info(f"No {kind.lower()} in the last {days} days. Choose a longer time or another type.")
    if not found["days"]:
        newest = found["newest"]
        text = f"Nothing was published in the last {days} days."
        st.info(f"{text} The newest item is from {_long_day(newest)}." if newest else f"{text} Nothing is on file.")
    for item in dated:
        st.header(_long_day(item["day"]), divider="gray")
        for r in item["releases"]:
            who = r["companies"]
            named = ", ".join(who) if len(who) <= 4 else f"{', '.join(who[:3])} and {len(who) - 3} more"
            count = f"{number(r['figures'])} new figure{'s' if r['figures'] != 1 else ''}"
            note = " The day is estimated from the filing deadline." if r["day_estimated"] else ""
            st.markdown(
                f"**{plain(r['title'])}**  \n{count} · {plain(named)} · [{plain(r['publisher'])}]({r['url']})"
                f"  \n:gray[{KINDS.get(r['kind'], 'Source')}.{note}]"
            )
        if item["news"]:
            shown, rest = item["news"][:NEWS_ROWS], item["news"][NEWS_ROWS:]
            st.markdown("**In the news**")
            _headlines(shown)
            if rest:
                with st.expander(f"{len(rest)} more headline{'s' if len(rest) != 1 else ''}"):
                    _headlines(rest)


def _headlines(rows: list[dict]) -> None:
    st.markdown(
        "\n".join(
            f"- {plain(e['company'])}: [{plain(e['title'])}]({e['url']}) :gray[{plain(e['source'])}]" for e in rows
        )
    )


def _long_day(day: str) -> str:
    when = date.fromisoformat(day)
    return f"{when:%A}, {when.day} {when:%B %Y}"


def page_about(session, ctx):
    st.title("About")
    facts = _about(session, _stamp(session))
    st.markdown(
        "ARTHANETRA Research AI compares companies in Indian industries, using dated public documents. It shows how "
        "companies compare, what changed, what management said, and what may happen next in operating terms such as "
        "subscribers, revenue or cargo."
    )
    st.warning(
        "**This is not investment advice.** The site gives no share-price targets and no recommendation to buy, sell or "
        "hold. Figures can be late, incomplete or wrong. Check the source before you make a decision, and ask a "
        "registered adviser about your own situation."
    )
    st.header("What is on file", divider="gray")
    for column, (label, value) in zip(st.columns(4), facts["counts"].items(), strict=True):
        column.metric(label, number(value))
    st.header("Where the figures come from", divider="gray")
    st.markdown(
        "Every figure links to the document it came from. Official releases and company filings are used first. A press "
        "report is used only where neither is on file."
    )
    st.dataframe(pd.DataFrame(facts["sources"]), hide_index=True)
    st.markdown(
        "- **Published or worked out.** Most figures are shown as printed. Some are worked out from printed ones, for "
        "example a quarter from a half-year total, and are marked that way.\n"
        "- **Missing stays missing.** A gap is shown as a gap. No figure is guessed.\n"
        "- **Revisions are kept.** A revised figure is added beside the first one, so a past date shows what was known "
        "then.\n"
        "- **Sectors.** A company can be in several. A placement marked “review” follows from its name or main business "
        "and nobody has confirmed it yet.\n"
        "- **Headlines.** They come from GDELT, an open news index, and are not checked by hand."
    )
    st.header("How forecasts are tested", divider="gray")
    st.markdown(
        "1. The past is replayed release by release. Each test forecast uses only what was published by that day.\n"
        "2. Simple rules, such as “no change”, compete with statistical and machine-learning methods. An advanced method "
        "is used only if it clearly beats the best simple one.\n"
        "3. The newest periods are kept apart for a final test: 12 months, or 8 quarters.\n"
        "4. With too little history, or past ranges that proved unreliable, no forecast is shown and the page says why."
    )
    if facts["forecasts"]:
        st.markdown("**Average miss in the final test**, as a share of the last known figure:")
        st.dataframe(pd.DataFrame(facts["forecasts"]), hide_index=True)
        st.caption("A forecast is an estimate. The actual figure can fall outside the range shown.")
    st.header("Independence", divider="gray")
    st.markdown(
        "This site is not run or approved by the companies, regulators, ministries or exchanges it names. Their names "
        "are used only to say whose figures these are."
    )


@st.cache_data(ttl=3600, max_entries=40, show_spinner=False)
def _whats_new(_session, days: int, as_of, code: str | None, stamp: tuple) -> dict:
    return developments.whats_new(_session, days, as_of, code)


@st.cache_data(ttl=3600, max_entries=4, show_spinner="Collecting the facts.")
def _about(_session, stamp: tuple) -> dict:
    return about.facts(_session)


def page_forecast(session, ctx):
    st.title("Forecast")
    scope_line(ctx)
    measures = forecasting.forecast_measures(session, ctx["code"])
    wanted = st.selectbox("Measure", list(measures), format_func=measures.get) if len(measures) > 1 else None
    with st.spinner("Replaying past releases to test each method ..."):
        study = forecasting.study(session, ctx["code"], ctx["as_of"], wanted)
    if study["status"] == "unavailable":
        st.info(study["reason"])
        return
    unit = study["metric"]["unit_label"]
    step = {"monthly": "month", "quarterly": "quarter", "annual": "year"}[study["frequency"]]
    ahead = lambda h: f"{h} {step}{'s' if int(h) > 1 else ''} ahead"  # noqa: E731
    if any(c["forecasts"] for c in study["companies"]):
        st.markdown(f"Operational forecasts of **{study['metric']['label']}**. These are not share-price views.")
    shown = [c for c in study["companies"] if not ctx["peers"] or c["entity_id"] in ctx["peers"]]
    ready = [c for c in shown if c["forecasts"]]
    if ready:
        chosen = st.selectbox("Company", ready, format_func=lambda c: c["name"])
        past = points(session, study["metric"]["key"], [chosen["entity_id"]], as_of=ctx["as_of"])[chosen["entity_id"]]
        for col, f in zip(st.columns(max(len(chosen["forecasts"]), 2)), chosen["forecasts"], strict=False):
            final = chosen["validation"][str(f["horizon"])]["models"][f["model"]]
            col.metric(
                f"{f['target_label']} ({ahead(f['horizon'])})",
                number(f["point"], unit),
                f"{f['change_percent']:+}%",
                delta_color="off",
            )
            band = f"80% range {number(f['low'], unit)} to {number(f['high'], unit)}. " if f["low"] is not None else ""
            col.caption(
                f"{band}{f['model_label']}. Mean error {final['final']['mae_percent']:.2f}% in "
                f"{final['final']['n']} held-out {step}s. {f['why']}"
            )
        st.plotly_chart(
            charts.forecast({d: float(p.value) for d, p in past.items()}, chosen["forecasts"], chosen["name"], unit),
            config=charts.CONFIG,
            key="forecast",
        )
        for h, reason in chosen["withheld"].items():
            st.info(f"{ahead(h).capitalize()}: withheld. {reason}")
        st.subheader("What drives this forecast")
        for f in chosen["forecasts"]:
            st.markdown(
                f"**{f['target_label']}:** "
                + "; ".join(f"{d['driver']} {d['effect_percent']:+.2f}%" for d in f["drivers"][:4])
            )
        st.subheader("How every method did")
        h = st.radio("Horizon", list(chosen["validation"]), format_func=ahead, horizontal=True)
        models = chosen["validation"][h]["models"]
        st.plotly_chart(
            charts.errors(
                [
                    {"label": m["label"], "error": m["final"]["mae_percent"]}
                    for m in models.values()
                    if m["final"].get("n")
                ]
            ),
            config=charts.CONFIG,
            key="errors",
        )
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Method": m["label"],
                        "Earlier checks": m["selection"]["n"],
                        "Earlier error %": m["selection"].get("mae_percent"),
                        "Held-out checks": m["final"]["n"],
                        "Held-out error %": m["final"].get("mae_percent"),
                        "Signed error %": m["final"].get("signed_error_percent"),
                        "Against best simple method %": m["final"].get("versus_baseline_percent"),
                        "Range held the actual %": m["interval"]["covered_percent"],
                        "Error if company unseen %": m.get("company_held_out", {}).get("mae_percent"),
                    }
                    for m in models.values()
                ]
            ),
            hide_index=True,
        )
        st.caption(
            "Methods are chosen on earlier months only. The held-out block can demote a method, never promote one."
        )
    if withheld := report.withheld_lines(shown):
        st.header("Withheld forecasts" if ready else "No forecast yet", divider="gray")
        if not ready:
            st.markdown("A forecast is shown only after it has been tested on enough past periods.")
        for text in withheld:
            st.markdown(f"- {text}")
    if study["leaders"]:
        st.header("Who may lead next", divider="gray")
        for item in study["leaders"]:
            if item["status"] == "withheld":
                st.markdown(f"- **{ahead(item['horizon']).capitalize()}:** withheld. {item['reason']}")
                continue
            for a in item["answers"].values():
                st.markdown(
                    f"- **{a['label']}, {ahead(item['horizon'])}:** {a.get('name') or 'too close to call'}. {a['reason']}"
                )
    with st.expander("Text features and methods not compared"):
        st.write(study["text_features"]["reason"])
        for name, why in study.get("not_compared", {}).items():
            st.write(f"{name}: {why}")
    issued = forecasting.issued(session, study["metric"]["key"])
    if issued:
        with st.expander(f"Forecasts as issued ({len(issued)})"):
            st.dataframe(pd.DataFrame(issued), hide_index=True)


def page_ask(session, ctx):
    st.title("Ask")
    st.caption("Answers use only stored evidence. Each figure is checked against its source before it is shown.")
    chat = st.session_state.setdefault("chat", [])
    examples = [
        "Compare Jio, Airtel, Vi and BSNL subscribers",
        "Who may lead telecom next month?",
        "Recent developments at BSNL",
        "Gross NPA of PSU banks",
    ]
    if not ctx["node"].code.startswith("telecom."):
        rows = compare(session, ctx["code"], peers=ctx["peers"], as_of=ctx["as_of"])["rows"][:2]
        names = [r["name"].removesuffix(" Limited") for r in rows]
        examples = [f"Compare {' and '.join(names)}"] if len(names) > 1 else []
        if found := choices(session, ctx["code"], ctx["as_of"]).get(ctx["profile"].headline):
            earlier, later = list(next(iter(found.values())))[-2:]
            examples += [f"{n} in {earlier} and {later}" for n in names[:1]]
    picked = None
    if not chat:
        for i, example in enumerate(examples):
            if i % 2 == 0:
                cols = st.columns(2)
            if cols[i % 2].button(example, width="stretch"):
                picked = example
    typed = st.chat_input("Ask about a sector or a company")
    question = typed or picked
    if question:
        chat.append((question, ask(session, question, industry=ctx["code"], as_of=ctx["as_of"])))
    for asked, answer in chat[-12:]:
        st.chat_message("user", avatar=":material/person:").write(asked)
        with st.chat_message("assistant", avatar=":material/search_insights:"):
            st.markdown(answer["answer"].replace("$", "\\$"))
            if answer["sources"]:
                st.markdown(
                    "**Sources**\n"
                    + "\n".join(
                        f"{i}. [{s['title']}]({s['url']}) {s['locator']}, {s['published_on']}"
                        for i, s in enumerate(answer["sources"], 1)
                    )
                )


def page_coverage(session, ctx):
    st.title("Data coverage")
    c = overview.coverage(session, ctx["code"], ctx["as_of"])
    st.markdown(f"**Total in India:** {c['total_in_india']}")
    cells = [
        ("Discovered", c["discovered"]),
        ("Verified membership", c["verified"]),
        ("Waiting for review", c["in_review"]),
        ("With any figure", c["with_figures"]),
        ("Comparable here", c["comparable"]),
        ("With the main measure", c["with_headline_figure"]),
        ("Enough history to forecast", c["with_enough_history"]),
        ("Exchange-checked listing", c["exchange_verified"]),
    ]
    for start in (0, 4):
        for col, (label, value) in zip(st.columns(4), cells[start : start + 4], strict=True):
            col.metric(label, value)
    st.caption(
        f"Snapshot taken {c['snapshot_date']}. {c['note']} Early history can miss companies that closed before the "
        "first source document."
    )
    st.subheader("Measures")
    fresh = developments.freshness(session, ctx["code"], ctx["node"].profile, ctx["as_of"])
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Measure": f["label"],
                    "Companies": f"{f['companies']} of {f['participants']}",
                    "Figures": f["figures"],
                    "Latest period": f["latest_period"] or "none",
                    "Released": f["latest_release"] or "none",
                }
                for f in fresh
            ]
        ),
        hide_index=True,
    )
    st.subheader("Participants")
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Company": p.entity.name,
                    "Type": p.entity.entity_type.replace("_", " "),
                    "Ownership": p.entity.ownership,
                    "Membership": p.status,
                    "Evidence": p.evidence,
                    "Link": p.evidence_url or None,
                }
                for p in service.participants(session, ctx["code"], ctx["as_of"])
            ]
        ),
        hide_index=True,
        column_config={"Link": st.column_config.LinkColumn(display_text="Open")},
    )
    if c["excluded"]:
        st.caption("Not compared here: " + report.named(c["excluded"]))
    with st.expander("Sources"):
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Source": s["name"],
                        "Kind": s["kind"],
                        "Documents": s["documents"],
                        "Newest release": s["newest_release"],
                        "State": "⚠ Failed"
                        if s["last_error"]
                        else "⚠ Older than expected"
                        if s["stale"]
                        else "✓ Current"
                        if s["documents"]
                        else "Not loaded",
                        "Last error": s["last_error"] or "",
                        "Link": s["url"] or None,
                    }
                    for s in overview.sources(session)
                ]
            ),
            hide_index=True,
            column_config={"Link": st.column_config.LinkColumn(display_text="Open")},
        )
    st.subheader("Every sector")
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Sector": s["name"],
                    "Companies": s["companies"],
                    "Verified": s["verified"],
                    "Main measure": s["headline"],
                    "Companies with it": s["with_headline_figure"],
                }
                for s in _sector_table(session, _stamp(session))
            ]
        ),
        hide_index=True,
    )
    with st.expander("Official industries and detailed groups"):
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Industry": t["name"],
                        "Level": t["level"].replace("_", " "),
                        "Scheme": t["scheme"],
                        "Discovered participants": t["participants"],
                        "Code": t["code"],
                    }
                    for t in overview.tree(session)
                ]
            ),
            hide_index=True,
        )


def page_listed(session, ctx):
    st.title("Listed companies")
    text = st.text_input("Search by name, symbol or ISIN", placeholder="For example: hospital, TATA, INE397D01024")
    everything = overview.listed(session)
    if not everything["rows"]:
        st.info("No exchange list has been loaded yet. Load one on the Admin page.")
        return
    left, right = st.columns(2)
    sector = left.selectbox("Sector", ["All", *everything["sectors"]])
    board = right.selectbox("Board", ["All", *everything["boards"]], format_func=lambda b: BOARDS.get(b, b))
    found = overview.listed(session, text, "" if sector == "All" else sector, "" if board == "All" else board)
    cols = st.columns(3)
    cols[0].metric("Listed companies on file", number(everything["companies"]))
    cols[1].metric("Sector stated by a source", number(everything["with_sector"]))
    cols[2].metric("Matching instruments", number(len(found["rows"])))
    st.caption(
        f"From the issuer lists of {' and '.join(everything['exchanges'])}. Companies listed only on another exchange "
        "are missing until its list is loaded. Where no source states a sector, none is guessed."
    )
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Company": r["name"],
                    "Symbol": r["symbol"],
                    "Exchange": r["exchange"],
                    "Board": BOARDS.get(r["board"], r["board"]),
                    "Sector": r["sector"] or "Not stated",
                    "ISIN": r["isin"],
                    "Listed on": r["listed_on"] or "",
                }
                for r in found["rows"]
            ]
        ),
        hide_index=True,
    )


def page_brief(session, ctx):
    st.title("Report")
    scope_line(ctx)
    peers = tuple(ctx["peers"]) if ctx["peers"] else None
    text, files = _brief(session, ctx["code"], peers, ctx["as_of"], _stamp(session))
    name = f"arthanetra-{ctx['code']}" + (f"-asof-{ctx['as_of']}" if ctx["as_of"] else "")
    cols = st.columns(4)
    for col, (label, ext, mime) in zip(
        cols,
        (
            ("PDF brief", "pdf", "application/pdf"),
            ("CSV figures", "csv", "text/csv"),
            ("Markdown", "md", "text/markdown"),
            ("Frozen snapshot", "zip", "application/zip"),
        ),
        strict=True,
    ):
        col.download_button(label, files[ext], f"{name}.{ext}", mime, icon=":material/download:", width="stretch")
    st.caption(
        "The snapshot holds the data, the readable files and a checksum for each. The same data and date always "
        "produce the same file."
    )
    with st.container(border=True):
        st.markdown(text.replace("$", "\\$"))


def page_admin(session, ctx):
    st.title("Admin")
    token = get_settings().admin_token
    if len(token) < 16:
        st.info(
            "Admin tools are off. Set ARTHANETRA_ADMIN_TOKEN to 16 or more characters in the .env file and restart."
        )
        return
    if not st.session_state.get("admin"):
        import hmac

        entered = st.text_input("Admin token", type="password")
        if entered and hmac.compare_digest(entered.encode(), token.encode()):
            st.session_state["admin"] = True
            st.rerun()
        elif entered:
            st.error("That token is not correct.")
        return
    load, live, review, fix, history = st.tabs(["Import", "Refresh", "Review queue", "Correct a figure", "Log"])
    with load:
        st.write("Upload a workbook or a CSV made from the templates in data/templates. One bad row rejects the file.")
        file = st.file_uploader("File", ["csv", "xlsx"])
        if file and st.button("Check and import"):
            try:
                result = uploads.import_upload(session, file.name, file.getvalue(), "admin")
            except ValueError as exc:
                st.error(str(exc))
            else:
                if result.errors:
                    st.error("Nothing was imported.\n\n" + "\n".join(f"- {e}" for e in result.errors[:30]))
                else:
                    st.success(f"Added {result.added}. Already present: {result.unchanged}.")
    with live:
        st.write("Look for new releases from TRAI and the Ministry of Ports.")
        if st.button("Refresh now"):
            from arthanetra.ingestion.refresh import refresh

            with st.spinner("Checking official sources ..."):
                st.json(refresh(session))
    with review:
        items = overview.review_items(session)
        st.write(f"{len(items)} open items shown.")
        if items:
            st.dataframe(pd.DataFrame(items), hide_index=True)
            with st.form("close", clear_on_submit=True):
                item = st.selectbox("Item", items, format_func=lambda i: f"{i['id']}: {i['subject'][:90]}")
                text = st.text_input("How was it resolved?")
                if st.form_submit_button("Close item"):
                    if text.strip():
                        overview.close_review(session, item["id"], text)
                        st.success("Closed.")
                    else:
                        st.error("Say how the item was resolved.")
    with fix, st.form("correct"):
        entity = st.selectbox("Company", list(ctx["names"]), format_func=ctx["names"].get)
        key = st.selectbox(
            "Measure", list(ctx["profile"].metrics), format_func=lambda k: ctx["profile"].metrics[k].label
        )
        period = st.date_input("Period end")
        value, reason = st.text_input("Correct value"), st.text_input("Reason")
        url = st.text_input("Link to the evidence")
        if st.form_submit_button("Save correction"):
            try:
                corrections.correct(
                    session,
                    entity_id=entity,
                    metric=key,
                    period_end=period,
                    value=Decimal(value.replace(",", "")),
                    reason=reason,
                    evidence_url=url,
                )
                st.success("Saved. The original figure stays in the history.")
            except (ValueError, KeyError, ArithmeticError) as exc:
                st.error(str(exc) or "Enter a number.")
    with history:
        st.dataframe(
            pd.DataFrame([{**r, "detail": str(r["detail"])[:300]} for r in corrections.log(session)]), hide_index=True
        )


BOARDS = {
    "not_stated": "Not stated",
    "main": "Main board",
    "sme": "SME board",
    "reit": "Property trusts",
    "invit": "Infrastructure trusts",
}

PAGES = {
    "": [
        ("Overview", page_overview, "explorer"),
        ("What’s new", page_new, "new"),
        ("Compare", page_compare, "compare"),
        ("Company", page_company, "company"),
        ("Developments", page_developments, "developments"),
        ("Forecast", page_forecast, "forecast"),
        ("Ask", page_ask, "ask"),
        ("Report", page_brief, "brief"),
        ("About", page_about, "about"),
    ],
    "Data": [
        ("Listed companies", page_listed, "listed"),
        ("Data coverage", page_coverage, "coverage"),
        ("Admin", page_admin, "admin"),
    ],
}


def _wrap(page):
    def run():
        with session_scope() as session:
            page(session, sidebar(session))

    run.__name__ = page.__name__
    return run


st.navigation(
    {
        section: [st.Page(_wrap(p), title=t, url_path=u, default=u == "explorer") for t, p, u in pages]
        for section, pages in PAGES.items()
    },
    position="top",
).run()
