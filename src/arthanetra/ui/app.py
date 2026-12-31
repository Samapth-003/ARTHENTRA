"""The Streamlit dashboard."""

from __future__ import annotations

import re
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
from arthanetra.timeutil import period_label
from arthanetra.ui import charts
from arthanetra.ui.text import compact, day, number, ordinal, plain, signed, table_html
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
[data-testid=stMetricLabel],[data-testid=stMetricLabel] *{white-space:normal!important;overflow:visible!important}
.stButton button p{white-space:normal!important}
[data-testid=stMarkdownContainer] table{display:block;overflow-x:auto}
[data-testid=stMultiSelect] [data-tag]{background:#2a3240!important;color:#d9dee6!important}
blockquote,blockquote p{color:#d9dee6!important;opacity:1!important} blockquote{border-left-color:#c8a24a!important}
[data-testid=stToolbarActions],[data-testid=stAppDeployButton]{display:none!important}
:focus-visible{outline:2px solid #c8a24a!important;outline-offset:2px}
.tbl{overflow-x:auto;border:1px solid #2a3240;border-radius:4px;font-size:.88rem;line-height:1.4}
.tbl.tall{max-height:560px;overflow-y:auto}
.tbl table{border-collapse:collapse;width:100%;margin:0} .tbl a{color:#8fb8e8}
.tbl th{position:sticky;top:0;background:#1a202b;color:#98a2b3;font-weight:600;text-align:left}
.tbl th,.tbl td{padding:.45rem .7rem;border:0;border-bottom:1px solid #2a3240;vertical-align:top}
.tbl td.num{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
.tbl tr:last-child td{border-bottom:0}
@media(max-width:640px){
.block-container{padding-left:1rem;padding-right:1rem} h1{font-size:1.55rem!important}
.tbl thead{display:none} .tbl table,.tbl tbody,.tbl tr,.tbl td{display:block;width:auto}
.tbl tr{padding:.5rem .8rem;border-bottom:1px solid #3a4354} .tbl tr:last-child{border-bottom:0}
.tbl td,.tbl td.num{display:flex;justify-content:space-between;gap:1rem;padding:.15rem 0;border:0;text-align:right;white-space:normal}
.tbl td::before{content:attr(data-label);color:#98a2b3;text-align:left;flex:0 0 42%}
.st-key-sectors [data-testid=stColumn],.st-key-thin [data-testid=stColumn]{min-width:calc(50% - .5rem)!important;flex:1 1 calc(50% - .5rem)!important}
.tbl td:first-child{font-weight:600;text-align:left} .tbl td:first-child::before,.tbl td.none{display:none}
}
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
LIMITED = (
    "◇ Limited data: fewer than two companies in this sector have its main figure, so there is little to compare yet."
)
NEWS_ROWS = 8
CHART_ROWS = 20
YEAR_ROWS = 12
TABLE_ROWS = 150


def table_of(rows: list[dict]) -> None:
    """A table without the columns that would be empty from top to bottom. It fits a phone."""
    kept = [c for c in rows[0] if any(r.get(c) not in (None, "", "n/a") for r in rows)] if rows else []
    if kept and len(rows) <= TABLE_ROWS:
        st.html(table_html([{c: r.get(c) for c in kept} for r in rows], tall=len(rows) > 15))
    elif kept:
        links = {c: st.column_config.LinkColumn(display_text="Open") for c in ("Source", "Link")}
        st.dataframe(pd.DataFrame([{c: r.get(c) for c in kept} for r in rows]), hide_index=True, column_config=links)


def remembered(widget, label: str, key: str, options: list | None = None, default=None, **more):
    """A choice that survives a change of page. Streamlit forgets a widget as soon as a page does not draw it."""
    kept = st.session_state.setdefault("kept", {})
    if options is not None and st.session_state.get(key, options[0]) not in options:
        del st.session_state[key]
    if key not in st.session_state:
        start = kept.get(key, default)
        if start is not None and (options is None or start in options):
            st.session_state[key] = start
    kept[key] = widget(label, options, key=key, **more) if options is not None else widget(label, key=key, **more)
    return kept[key]


def remember(**choices) -> None:
    """Set choices for the page that opens next."""
    for key, value in choices.items():
        st.session_state.setdefault("kept", {})[key] = value
        st.session_state.pop(key, None)


# ---- shared filters -------------------------------------------------------------------------------------------------
def sector_menu(session) -> tuple[dict[str, list[str]], list[dict]]:
    """Sectors that have companies, with their groups, and every industry node."""
    nodes = overview.tree(session)
    research = {n["code"]: n for n in nodes if n["scheme"] == "research"}
    sectors = {s["name"]: [c for c in groups_of(s) if c in research] for s in config()["sectors"]}
    # Without the exchange lists many sectors hold no company. An empty page helps nobody.
    sectors = {name: codes for name, codes in sectors.items() if any(research[c]["participants"] for c in codes)}
    # Groups that an import pack added and no sector claims yet.
    if extra := sorted(set(research) - {c for s in config()["sectors"] for c in groups_of(s)}):
        sectors["Other groups"] = extra
    return sectors, nodes


def sidebar(session) -> dict:
    sectors, nodes = sector_menu(session)
    research = {n["code"]: n for n in nodes if n["scheme"] == "research"}
    official = {n["code"]: n for n in nodes if n["scheme"] == "official"}
    limited = {s["name"] for s in _sector_table(session, _stamp(session)) if s["limited"]}
    sector = None
    with st.sidebar:
        st.markdown("### ARTHANETRA  \nResearch AI")
        menus, foot = st.container(), st.container()
        view = remembered(
            foot.radio,
            "Classification",
            "classification",
            ["Sectors", "Official industry list"],
            help="Sectors are the platform's own list, and a company can be in several. The official list is the "
            "shared NSE and BSE classification.",
        )
        with menus:
            if view == "Sectors":
                sector = remembered(
                    st.selectbox,
                    "Sector",
                    "sector",
                    list(sectors),
                    help="Type to search the list.",
                    format_func=lambda n: f"{n} (limited data)" if n in limited else n,
                )
                whole = next((s["code"] for s in config()["sectors"] if s["name"] == sector), None)
                code = sectors[sector][0]
                if len(sectors[sector]) > 1:
                    code = remembered(
                        st.selectbox,
                        "Group",
                        f"group-{sector}",
                        sectors[sector],
                        format_func=lambda c: (
                            f"{'All companies' if c == whole else research[c]['name']} ({research[c]['participants']})"
                        ),
                    )
            else:
                path = lambda c: " › ".join(reversed(_ancestors(official, c)))  # noqa: E731
                code = remembered(st.selectbox, "Industry", "industry", list(official), format_func=path)
            dated = remembered(
                st.toggle,
                "Show what was known on a past date",
                "dated",
                help="Hides every document released after the date.",
            )
            as_of = (
                remembered(
                    st.date_input,
                    "Known by the end of",
                    "known-by",
                    default=min(date(2026, 12, 23), date.today()),
                    max_value=date.today(),
                )
                if dated
                else None
            )
            profile = get_registry().profile(service.node(session, code).profile)
            members, _ = eligible(session, profile, code, as_of)
            names = {p.entity.id: p.entity.name for p in members}
            saved = {p["name"]: [m for m in p["members"] if m in names] for p in overview.peer_sets(session, code)}
            choice = remembered(st.selectbox, "Companies", f"peers-{code}", ["All discovered", *saved, "Choose my own"])
            peers = saved.get(choice) or None
            if choice == "Choose my own":
                default = [m for m in profile.default_peers if m in names] or list(names)[:4]
                kept = st.session_state["kept"].get(f"own-{code}") or default
                own = st.multiselect(
                    "Selected companies", list(names), [m for m in kept if m in names], format_func=names.get
                )
                st.session_state["kept"][f"own-{code}"] = own
                peers = own or None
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
        "limited": sector in limited,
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
    if ctx["limited"]:
        st.caption(LIMITED)


# ---- pages ----------------------------------------------------------------------------------------------------------
def open_company(session, entity_id: str, name: str) -> None:
    """Open the company page in a sector that holds the company."""
    sectors, _ = sector_menu(session)
    codes = {m["code"] for m in overview.company(session, entity_id)["memberships"]}
    sector, code = next(
        ((n, c) for n, groups in sectors.items() for c in groups if c in codes),
        (next(iter(sectors)), next(iter(sectors.values()))[0]),
    )
    go = {"sector": sector, f"group-{sector}": code, f"find-{code}": name, "classification": "Sectors"}
    remember(**go)
    st.switch_page(LINKS["company"])


@st.cache_data(ttl=3600, max_entries=4, show_spinner="Reading the latest figures.")
def _leaders(_session, stamp: tuple) -> list[dict]:
    """The largest company of each group that can be compared, newest release first."""
    out = []
    for item in config()["sectors"]:
        for code in groups_of(item):
            table = compare(_session, code)
            if len(table["rows"]) > 1:
                top = table["rows"][0]
                out.append(
                    {
                        "Group": table["industry"]["name"],
                        "Measure": table["metric"]["label"],
                        "Period": table["period"],
                        "Largest": top["name"],
                        "Figure": _with_unit(top["value"], table["metric"]["unit_label"]),
                        "Source": top["source"]["url"],
                        "end": table["period_end"],
                        "companies": len(table["rows"]),
                    }
                )
                break
    return sorted(out, key=lambda r: (r["end"], r["companies"]), reverse=True)


def page_home(session, ctx=None):
    st.title("ARTHANETRA Research AI")
    st.markdown("Compare Indian companies sector by sector, with a source for every figure.")
    stamp = _stamp(session)
    text = st.text_input("Find a company", placeholder="Name, symbol or ISIN. For example: Jio, SBI, Sun Pharma")
    if text:
        _, hits = _find(session, text, "")
        if not hits:
            st.info("No company in the catalogue matches.")
        for start in range(0, min(len(hits), 6), 3):
            shown = list(hits.items())[start : min(start + 3, 6)]
            for column, (entity_id, name) in zip(st.columns(3), shown, strict=False):
                if column.button(name, key=f"hit-{entity_id}", icon=":material/arrow_forward:", width="stretch"):
                    open_company(session, entity_id, name)
        if len(hits) > 6:
            st.caption(f"The first 6 of {len(hits)}{' or more' if len(hits) >= 25 else ''}. Type more of the name.")

    menu, _ = sector_menu(session)
    rows = [s for s in _sector_table(session, stamp) if s["name"] in menu]
    st.header("Sectors", divider="gray")
    ready, thin = [s for s in rows if not s["limited"]], [s for s in rows if s["limited"]]
    with st.container(key="sectors"):
        _sector_buttons(ready)
    if thin:
        st.subheader("Limited data")
        st.caption("Fewer than two companies in these sectors have the main figure, so there is little to compare yet.")
        with st.container(key="thin"):
            _sector_buttons(thin)

    if latest := _leaders(session, stamp)[:8]:
        st.header("Latest figures", divider="gray")
        table_of([{k: v for k, v in r.items() if k not in {"end", "companies"}} for r in latest])
        st.caption("Largest among the companies on file, which may not be all companies in the group.")
    recent = _whats_new(session, 30, None, None, stamp)["days"]
    if news := [n | {"day": d["day"]} for d in recent for n in d["news"]][:5]:
        st.header("Recent headlines", divider="gray")
        _headlines(news)
        st.caption("Collected automatically and not checked by hand.")
    if st.button("See everything new", icon=":material/arrow_forward:"):
        st.switch_page(LINKS["new"])
    st.caption(f"Version {__version__}. No price targets or stock picks. Not investment advice.")


def _sector_buttons(rows: list[dict]) -> None:
    for start in range(0, len(rows), 4):
        for column, s in zip(st.columns(4), rows[start : start + 4], strict=False):
            count = f"{number(s['companies'])} {'company' if s['companies'] == 1 else 'companies'}"
            if column.button(f"**{s['name']}**  \n:gray[{count}]", key=f"sector-{s['name']}", width="stretch"):
                remember(sector=s["name"], classification="Sectors")
                st.switch_page(LINKS["explorer"])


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
        st.header(f"{table['metric']['label']}{_in(unit)}, {table['period']}", divider="gray")
        if table["leaders"]:
            for column, leader in zip(st.columns(min(len(table["leaders"]), 3)), table["leaders"][:3], strict=False):
                shown = (
                    "%" if leader["unit"] == "percent" else " points" if leader["unit"] == "percentage points" else unit
                )
                value = leader["value"] if leader["kind"] in {"largest", "best_level"} else None
                plain_unit = shown if shown != " points" else ""
                text = compact(value or leader["value"], plain_unit, sign=not value)
                column.metric(
                    leader["label"],
                    leader["name"],
                    f"{text}{shown if shown == ' points' else ''}",
                    delta_color="off",
                    delta_arrow="off",
                )
                column.caption(
                    f"Ahead of {leader['runner_up']} by {compact(leader['gap'], plain_unit)}{shown if shown == ' points' else ''}"
                )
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
                st.metric(totals["denominator_label"], compact(totals["denominator"], unit))
            if totals.get("selected_net_change"):
                st.metric("Net change of the companies shown", compact(totals["selected_net_change"], unit, sign=True))
            if totals.get("market_net_change"):
                st.metric("Net change of the whole market", compact(totals["market_net_change"], unit, sign=True))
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
        table_of(
            [{"Company": r["name"], "Period": r["period"], "Value": compact(r["value"], unit)} for r in newest["rows"]]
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
    return {"Change": compact(row["change"], unit, sign=True), "Change %": signed(row["percent"], "%")}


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
    st.header(f"{found['metric']['label']}{_in(unit)}, {found['period']}: {earlier} and {later}", divider="gray")
    if not rows:
        st.info(f"No company has this figure for both {earlier} and {later}.")
    if total := found["total"]:
        cols = st.columns(3)
        cols[0].metric(str(earlier), compact(total["earlier"], unit))
        cols[1].metric(str(later), compact(total["later"], unit))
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
                    str(earlier): compact(r["earlier"], unit),
                    str(later): compact(r["later"], unit),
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
                {"Company": ctx["names"][e], **{str(y): compact(v.get(y), unit) for y in reversed(years)}}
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
                earlier: number(round(Decimal(r["earlier"])), "₹ crore"),
                later: number(round(Decimal(r["later"])), "₹ crore"),
                "Change %": f"{signed(round(Decimal(r['percent']), 1))}%",
            }
            for r in with_total
        ]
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
            row = {"Company": r["name"], "Period": r["period"], "Value": compact(r["value"], unit)}
            if r.get("share_of_total"):
                row["Share of all India"] = f"{r['share_of_total']}%"
            if r.get("share_of_participants"):
                row["Share of participants with data"] = f"{r['share_of_participants']}%"
            if r.get("share_of_selected"):
                row["Share of selected group"] = f"{r['share_of_selected']}%"
            row["Change" + (" (points)" if ratio else "")] = compact(
                r["previous"].get("points" if ratio else "absolute"), "" if ratio else unit, sign=True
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

    _history(session, ctx, key, area, [r["entity_id"] for r in table["rows"]])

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
            table_of([{"Company": s["name"], "Score out of 100": s["score"], **s["parts"]} for s in score["scores"]])
        with st.expander("Thresholds and weights"):
            st.write(score["formula"])
            table_of([{"Indicator": k, **{a: str(b) for a, b in v.items()}} for k, v in score["indicators"].items()])


def _long_record(session, ctx, key: str, records: dict) -> str:
    """The picked measure, or one in the same unit that shows more than a couple of points."""
    size = lambda k: max(len(s) for s in records[k].values())  # noqa: E731
    metrics = ctx["profile"].metrics
    if key in records and size(key) >= 4:
        return key
    alike = [k for k in records if metrics[k].unit == metrics[key].unit and size(k) >= 8]
    return max(alike, key=lambda k: (len(records[k]), size(k)), default=key if key in records else next(iter(records)))


def _history(session, ctx, key: str, area: str, ranked: list[str]) -> None:
    metrics = ctx["profile"].metrics
    ids = list(ctx["names"])
    records = {k: points(session, k, ids, area, ctx["as_of"]) for k in metrics if not metrics[k].is_growth or k == key}
    records = {k: v for k, v in records.items() if v and max(len(s) for s in v.values()) > 1}
    if records:
        st.header("History", divider="gray")
        opening = _long_record(session, ctx, key, records)
        wanted = key
        key = st.selectbox(
            "Measure in the chart",
            list(records),
            list(records).index(opening),
            format_func=lambda k: metrics[k].label,
            key=f"history-{ctx['code']}-{key}-{area}",
        )
        data, unit = records[key], UNIT_LABELS.get(metrics[key].unit, metrics[key].unit)
        if opening != wanted and key == opening:
            st.caption(
                f"{metrics[wanted].label} has too few periods for a useful chart, so this shows a measure with a "
                "longer record."
            )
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
            table_of(
                [
                    {"Period": period_label(d, metrics[key].frequency)}
                    | {ctx["names"][e]: compact(str(data[e][d].value), unit) if d in data[e] else "" for e in chosen}
                    for d in sorted({d for e in chosen for d in data[e]}, reverse=True)
                ]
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
    text = remembered(
        st.text_input,
        "Find any company by name, former name, symbol or ISIN",
        f"find-{ctx['code']}",
        placeholder="For example: Jio, BSENL, SBI",
    )
    held = points(session, ctx["profile"].headline, list(ctx["names"]), as_of=ctx["as_of"])
    size = {e: float(series[max(series)].value) for e, series in held.items()}
    options = dict(sorted(ctx["names"].items(), key=lambda kv: (-size.get(kv[0], float("-inf")), kv[1])))
    if text:
        found, options = _find(session, text, ctx["code"])
        if found.status == "ambiguous":
            st.warning(found.question)
        if not options:
            st.info("No company in the catalogue matches. You can add it on the Admin page.")
            return
    if not options:
        st.info("This group has no participants yet.")
        return
    chosen = st.selectbox("Company", list(options), format_func=options.get)
    c = overview.company(session, chosen, ctx["as_of"])
    st.header(c["name"], divider="gray")
    kind = c["entity_type"].replace("_", " ").capitalize()
    st.caption(" · ".join([kind, f"Ownership: {c['ownership'].replace('_', ' ')}", f"Status: {c['status']}"]))
    if c["note"]:
        st.caption(c["note"])
    # The group chosen in the menu if the company is in it, otherwise the company's own.
    codes = [m["code"] for m in c["memberships"]]
    code = ctx["code"] if chosen in ctx["names"] else next(iter(codes), None)
    if c["metrics"]:
        _company_record(session, ctx, c, code)
        _company_outlook(session, ctx, c, code)
    else:
        st.info("No figure has been loaded for this company. That is missing data, not a zero.")
    events = developments.timeline(session, code, 365, ctx["as_of"], [chosen]) if code else []
    st.subheader("News and developments")
    if events := [e for e in events if e["entity_id"] == chosen]:
        _events(events[:5])
        if len(events) > 5:
            with st.expander(f"{len(events) - 5} more"):
                _events(events[5:])
    else:
        st.caption("Nothing about this company is on file for the last 12 months.")
    if quotes := developments.statements(session, code, ctx["as_of"], [chosen])[:3] if code else []:
        st.subheader("What management said")
        _quotes(quotes)
    if c["metrics"]:
        st.subheader("All latest figures")
        table_of(
            [
                {
                    "Measure": m["label"],
                    "Value": compact(m["value"], UNIT_LABELS.get(m["unit"], m["unit"])),
                    "Unit": ""
                    if m["unit"] in {"percent", "inr", "inr_crore"}
                    else UNIT_LABELS.get(m["unit"], m["unit"]),
                    "Period ended": day(m["period_end"]),
                    "Scope": m["source"]["scope"],
                    "Source": m["source"]["url"],
                }
                for m in c["metrics"]
            ]
        )
    with st.expander("Sectors, listings, names and ownership"):
        for m in c["memberships"]:
            link = f" [Evidence]({m['url']})" if m["url"] else ""
            st.markdown(f"- **{m['name']}** ({m['status']}). {m['evidence']}{link}")
        if c["listings"]:
            table_of(
                [
                    {("ISIN" if k == "isin" else k.capitalize()): BOARDS.get(v, v) for k, v in row.items()}
                    for row in c["listings"]
                ]
            )
        if c["aliases"]:
            st.markdown("Also known as: " + ", ".join(c["aliases"]))
        for r in c["relations"]:
            word = {
                "owns": "Owned by" if r["direction"] == "owner" else "Owns",
                "facility_of": "Part of" if r["direction"] == "owner" else "Includes",
            }.get(r["kind"], r["kind"].replace("_", " ").capitalize())
            st.markdown(f"- {word} **{r['other']}**")


def _find(session, text: str, code: str):
    """The exact company first, then every name that contains the text."""
    found = service.resolve(session, text, code)
    hits = {m.entity_id: m.name for m in found.matches}
    return found, hits | {
        r["entity_id"]: r["name"] for r in service.search(session, text) if r["entity_id"] not in hits
    }


def _company_record(session, ctx, c: dict, code: str | None) -> None:
    """Newest figure, movement, place among competitors and the whole record, for one measure."""
    registry = get_registry()
    profile = registry.profile(service.node(session, code).profile) if code else ctx["profile"]
    held = {m["metric"]: m for m in c["metrics"]}
    records = {k: points(session, k, [c["id"]], as_of=ctx["as_of"])[c["id"]] for k in held}
    order = sorted(held, key=lambda k: (k not in profile.metrics, k != profile.headline, -len(records[k])))
    # Open on the main measure unless it is only a point or two and another tells the story over time.
    unit_of = lambda k: held[k]["unit"]  # noqa: E731
    longest = max(order, key=lambda k: (unit_of(k) == unit_of(order[0]), k in profile.metrics, len(records[k])))
    start = longest if len(records[order[0]]) < 4 <= len(records[longest]) else order[0]
    key = st.selectbox(
        "Measure", order, order.index(start), format_func=lambda k: held[k]["label"], key=f"measure-{c['id']}"
    )
    unit = UNIT_LABELS.get(unit_of(key), unit_of(key))
    newest = max(records[key])
    frequency = records[key][newest].frequency
    record = {d: p for d, p in records[key].items() if p.frequency == frequency}
    table = compare(session, code, key, as_of=ctx["as_of"]) if code and key in profile.metrics else {"rows": []}
    place = next((i for i, r in enumerate(table["rows"], 1) if r["entity_id"] == c["id"]), None)
    cells = [(f"{held[key]['label']}, {period_label(newest, frequency)}", compact(held[key]["value"], unit))]
    # Movements come from the comparison, which withholds them across a change of definition.
    if place and table["period_end"] == newest.isoformat():
        row = table["rows"][place - 1]
        step = {"monthly": "month", "quarterly": "quarter", "annual": "year"}.get(frequency, "period")
        moves = [("previous", f"Change from the {step} before")]
        if step != "year":
            moves.append(("year_ago", "Change over a year"))
        for name, label in moves:
            moved = row[name]
            if moved.get("points"):
                cells.append((label, f"{signed(moved['points'])} points"))
            elif moved.get("percent"):
                cells.append((label, signed(moved["percent"], "%")))
    ranked = place and len(table["rows"]) > 1
    if ranked:
        cells.append(("Rank in this group", f"{ordinal(place)} of {len(table['rows'])}"))
    for column, (label, value) in zip(st.columns(max(len(cells), 3)), cells, strict=False):
        column.metric(label, value)
    drawn = st.columns(2, gap="large") if len(record) > 1 and ranked else [st.container()] * 2
    if len(record) > 1:
        with drawn[0]:
            st.subheader("Past figures")
            breaks = [b.first_period for b in registry.breaks_for(key, c["id"])]
            labels = {d: period_label(d, frequency) for d in record}
            values = {d: float(p.value) for d, p in record.items()}
            st.plotly_chart(charts.record(values, unit, labels, breaks), config=charts.CONFIG, key="record")
            if any(min(record) < b <= newest for b in breaks):
                st.caption("The line breaks where the definition changed.")
    else:
        st.caption("Only one period is on file for this measure, so there is no history to draw.")
    if ranked:
        with drawn[1]:
            st.subheader(f"{service.node(session, code).name}, {table['period']}{_in(unit)}")
            near = table["rows"][:6]
            if place > 6:
                near = [*table["rows"][:5], table["rows"][place - 1]]
            st.plotly_chart(charts.bars(near, unit, highlight=c["id"]), config=charts.CONFIG, key="rank")
            if len(table["rows"]) > len(near):
                also = " and this company" if place > 6 else ""
                st.caption(f"The first {5 if also else 6}{also}. The Compare page lists all {len(table['rows'])}.")


def _company_outlook(session, ctx, c: dict, code: str | None) -> None:
    measures = forecasting.forecast_measures(session, code) if code and service.node(session, code) else {}
    lines = []
    for metric in measures:
        study = forecasting.study(session, code, ctx["as_of"], metric)
        for row in study.get("companies", []):
            if row["entity_id"] == c["id"]:
                unit, label = study["metric"]["unit_label"], study["metric"]["label"]
                lines += [f"**{label}:** {_outlook(row['name'], f, unit)}" for f in row["forecasts"]]
    st.subheader("Forecast")
    if lines:
        st.markdown("\n".join(f"- {x}" for x in lines))
        st.caption("The Forecast page shows how each one was tested.")
    else:
        st.caption(
            "None yet. A forecast is shown only after it has been tested on enough past periods, and most companies "
            "have too short a record on file."
        )


def _with_unit(value, unit: str) -> str:
    return compact(value, unit) + ("" if "₹" in unit or unit in {"%", ""} else f" {unit}")


def _in(unit: str) -> str:
    """The unit for a heading over bars, which carry bare numbers."""
    return f" ({unit})" if unit not in {"", "%"} else ""


def _outlook(name: str, f: dict, unit: str) -> str:
    """One forecast in plain words."""
    move = f["change_percent"]
    how = "about the same as" if abs(move) < 0.05 else f"{abs(move):.1f}% {'above' if move > 0 else 'below'}"
    text = f"{name} is expected to have about {_with_unit(f['point'], unit)} in {f['target_label']}, {how} the last published figure."
    if f["low"] is not None:
        text += f" The likely range is {compact(f['low'], unit)} to {compact(f['high'], unit)}."
    return text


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
            f"{day(e['published_on'])} · [{e['source']}]({e['url']})  \n:gray[{when}{e['quality'].capitalize()} "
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
        table_of(found["conflicts"])
    else:
        st.write("No two sources in the database give different figures for the same measure, scope and period.")
    if found["restatements"]:
        with st.expander(f"Figures later revised by the same publisher ({found['restatement_count']})"):
            table_of(found["restatements"])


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


def _long_day(text: str) -> str:
    when = date.fromisoformat(text)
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
    table_of(facts["sources"])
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
        table_of(facts["forecasts"])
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
        for f in chosen["forecasts"]:
            st.markdown(_outlook(chosen["name"], f, unit))
        for col, f in zip(st.columns(max(len(chosen["forecasts"]), 2)), chosen["forecasts"], strict=False):
            final = chosen["validation"][str(f["horizon"])]["models"][f["model"]]
            col.metric(
                f"{f['target_label']} ({ahead(f['horizon'])})",
                compact(f["point"], unit),
                f"{f['change_percent']:+}%",
                delta_color="off",
            )
            col.caption(
                f"Missed by {final['final']['mae_percent']:.2f}% on average in {final['final']['n']} past tests."
            )
        st.plotly_chart(
            charts.forecast({d: float(p.value) for d, p in past.items()}, chosen["forecasts"], unit),
            config=charts.CONFIG,
            key="forecast",
        )
        for h, reason in chosen["withheld"].items():
            st.info(f"{ahead(h).capitalize()}: withheld. {reason}")
        with st.expander("How this forecast was made and tested"):
            st.markdown("**What drives this forecast**")
            for f in chosen["forecasts"]:
                st.markdown(
                    f"**{f['target_label']}:** {f['model_label']}. {f['why']} The range held the actual figure in about 8 of 10 past tests."
                    if f["low"] is not None
                    else f"**{f['target_label']}:** {f['model_label']}. {f['why']}"
                )
                st.markdown(
                    f"**{f['target_label']}:** "
                    + "; ".join(f"{d['driver']} {d['effect_percent']:+.2f}%" for d in f["drivers"][:4])
                )
            st.markdown("**How every method did**")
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
            table_of(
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
            table_of(issued)


@st.cache_data(ttl=3600, max_entries=80, show_spinner=False)
def _examples(_session, code: str, peers: tuple | None, as_of, stamp: tuple) -> list[str]:
    """Up to six questions about this group. Each one has been tried and has an answer."""
    profile = get_registry().profile(service.node(_session, code).profile)
    chosen = list(peers) if peers else None
    rows = compare(_session, code, peers=chosen, as_of=as_of)["rows"]
    names = [re.sub(r",? (Limited|Ltd)\.?$", "", r["name"], flags=re.I) for r in rows[:3]]
    pair = " and ".join(names[:2])
    ideas = [f"Compare {pair}"] if len(names) > 1 else []
    if found := choices(_session, code, as_of).get(profile.headline):
        earlier, later = list(next(iter(found.values())))[-2:]
        ideas += [f"{n} in {earlier} and {later}" for n in names[:1]]
    for key, metric in profile.metrics.items():
        if key != profile.headline and len(ideas) < 4 and len(names) > 1 and not metric.is_growth:
            held = compare(_session, code, key, peers=chosen, as_of=as_of)["rows"]
            if {r["entity_id"] for r in rows[:2]} <= {r["entity_id"] for r in held}:
                ideas.append(f"{metric.label} of {pair}")
    if any(forecasting.study(_session, code, as_of).get("leaders") or []):
        ideas.append(f"Who may lead {service.node(_session, code).name.lower()} next?")
    recent = [e for e in developments.timeline(_session, code, 90, as_of, chosen) if e["entity_id"]]
    ideas += [f"Recent developments at {e['company']}" for e in recent[:1]]
    return [q for q in dict.fromkeys(ideas) if ask(_session, q, industry=code, as_of=as_of)["status"] == "answered"][:6]


def page_ask(session, ctx):
    st.title("Ask")
    st.caption("Answers use only stored evidence. Each figure is checked against its source before it is shown.")
    chat = st.session_state.setdefault("chat", [])
    peers = tuple(ctx["peers"]) if ctx["peers"] else None
    examples = [] if chat else _examples(session, ctx["code"], peers, ctx["as_of"], _stamp(session))
    picked = None
    if not chat:
        if examples:
            st.markdown(f"Questions you can ask about **{ctx['node'].name}**:")
        else:
            st.info("This group has no figures or news on file yet, so there is little to ask about.")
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
    table_of(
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
    )
    st.subheader("Participants")
    table_of(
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
    )
    if c["excluded"]:
        st.caption("Not compared here: " + report.named(c["excluded"]))
    with st.expander("Sources"):
        table_of(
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
        )
    st.subheader("Every sector")
    table_of(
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
    )
    with st.expander("Official industries and detailed groups"):
        table_of(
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
    table_of(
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
            table_of(items)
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
        ("Home", page_home, "home"),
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
            page(session) if page is page_home else page(session, sidebar(session))

    run.__name__ = page.__name__
    return run


MENU = {
    section: [st.Page(_wrap(p), title=t, url_path=u, default=u == "home") for t, p, u in pages]
    for section, pages in PAGES.items()
}
LINKS = {u: page for section, pages in PAGES.items() for (_, _, u), page in zip(pages, MENU[section], strict=True)}
st.navigation(MENU, position="top").run()
