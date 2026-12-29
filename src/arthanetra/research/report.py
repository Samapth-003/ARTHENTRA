"""The research brief: one dictionary, rendered as Markdown, PDF, CSV or a frozen snapshot."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from collections import Counter
from datetime import date
from xml.sax.saxutils import escape

from sqlalchemy.orm import Session

from .. import __version__
from ..catalogue.service import node, quote_policy
from ..forecasting.service import forecast_measures, study
from ..metrics.compare import compare, composite
from ..metrics.registry import get_registry
from ..metrics.years import compare_years
from . import developments

# The readable brief stops here. The CSV and the snapshot hold every row.
MOST_ROWS = 20
DISCLAIMER = (
    "Operating research only. This brief contains no share-price target, stock recommendation or trading signal."
)


def build(session: Session, code: str, peers: list[str] | None = None, as_of: date | None = None) -> dict:
    item = node(session, code)
    if item is None:
        raise KeyError(f"unknown industry {code!r}")
    profile = get_registry().profile(item.profile)
    tables = {}
    for key in profile.metrics:
        table = compare(session, code, key, peers=peers, as_of=as_of)
        if table["rows"]:
            tables[key] = table
    ids = peers or None
    return {
        "title": f"{item.name}: sector research brief",
        "industry": code,
        "profile": profile.name,
        "as_of": str(as_of) if as_of else None,
        "generator_version": __version__,
        "disclaimer": DISCLAIMER,
        "peers": peers,
        "scope_note": profile.scope_note,
        "headline": profile.headline,
        "tables": tables,
        "years": compare_years(session, code, peers=peers, as_of=as_of),
        "composite": composite(session, code, peers=peers, as_of=as_of),
        "developments": developments.timeline(session, code, 90, as_of, ids),
        "statements": developments.statements(session, code, as_of, ids),
        "disagreements": developments.disagreements(session, code, as_of),
        "forecast": study(session, code, as_of),
        "more_forecasts": [
            result
            for metric in list(forecast_measures(session, code))[1:]
            if (result := study(session, code, as_of, metric))["status"] == "ok"
        ],
        "coverage": developments.freshness(session, code, item.profile, as_of),
        "market_context": [
            {"entity_id": r["entity_id"], "name": r["name"], **quote_policy(session, r["entity_id"])}
            for r in tables.get(profile.headline, {"rows": []})["rows"]
        ],
    }


def headline_points(brief: dict) -> list[str]:
    """The findings, each generated from a comparison result."""
    out = []
    table = brief["tables"].get(brief["headline"])
    if table is None:
        return [f"No {brief['headline'].replace('_', ' ')} figure was available for this selection and date."]
    unit = table["metric"]["unit_label"]
    for leader in table["leaders"]:
        shown = (
            "percent"
            if leader["unit"] == "percent"
            else unit
            if leader["unit"] != "percentage points"
            else leader["unit"]
        )
        out.append(
            f"{leader['label']}: {leader['name']} ({_with_unit(leader['value'], shown)}), "
            f"ahead of {leader['runner_up']} by {_number(leader['gap'])}. {leader['period']}."
            + _without(leader["missing"])
        )
    out += table.get("explanations", []) + table["caveats"]
    return out


def _with_unit(value: str, unit: str) -> str:
    return f"₹{_number(value)}{unit[1:]}" if unit.startswith("₹") else f"{_number(value)} {unit}"


def _without(names: list[str]) -> str:
    if not names:
        return ""
    return f" No figure from {len(names)}" + (f": {', '.join(names)}." if len(names) <= 12 else " other companies.")


def table_lines(table: dict) -> tuple[list[str], list[list[str]]]:
    """Column names and rows for one measure, without change columns that would all be empty."""
    unit = table["metric"]["unit_label"] or "number"
    rows = comparison_rows(table)[:MOST_ROWS]
    changed = any(r["change"] for r in rows)
    head = ["Company", f"Value ({unit})", *(["Change", "Change %"] if changed else [])]
    return head, [
        [
            r["company"],
            _number(r["value"]),
            *([_number(r["change"] or None), r["change_percent"] or "n/a"] if changed else []),
        ]
        for r in rows
    ]


def years_lines(years: dict) -> tuple[str, list[str], list[list[str]], list[str]] | None:
    """Heading, column names, rows and notes of the year-to-year section."""
    if not years["rows"]:
        return None
    ratio, unit = years["metric"]["is_ratio"], years["metric"]["unit_label"] or "number"
    first, second = str(years["earlier"]), str(years["later"])
    rows = [
        [
            r["name"],
            _number(r["earlier"]),
            _number(r["later"]),
            (r["points"] if ratio else r["percent"]) or "n/a",
        ]
        for r in years["rows"][:MOST_ROWS]
    ]
    notes = []
    if total := years["total"]:
        notes.append(
            f"The {total['companies']} companies that can be compared add up to {_number(total['earlier'])} in {first} "
            f"and {_number(total['later'])} in {second} ({unit}), a change of {total['percent']}%. "
            "This is not the size of the industry."
        )
    title = f"Year to year: {years['metric']['label']}, {years['period']}"
    head = ["Company", f"{first} ({unit})", f"{second} ({unit})", "Change (points)" if ratio else "Change %"]
    return (
        title,
        head,
        rows,
        [
            *notes,
            *(n.replace(" They are marked in the table.", "") for n in years["notes"]),
            *_more(len(years["rows"])),
        ],
    )


def _more(count: int) -> list[str]:
    return [f"The first {MOST_ROWS} of {count}. The CSV file lists every latest figure."] if count > MOST_ROWS else []


def _number(value: str | None) -> str:
    if value is None:
        return "n/a"
    whole, _, frac = str(value).partition(".")
    text = f"{int(whole):,}" if whole.lstrip("-").isdigit() else whole
    if whole == "-0":
        text = "-0"
    return text + (f".{frac}" if frac.strip("0") else "")


def shorten(names: list[str], limit: int = 12, joiner: str = ", ") -> str:
    """A readable list. Large sectors have hundreds of companies without a figure."""
    rest = len(names) - limit
    return joiner.join(names[:limit]) + (f"{joiner}and {rest} more" if rest > 0 else "")


def named(items: list[dict], most: int = 12) -> str:
    return shorten([f"{m['name']} ({m['reason']})" for m in items], most, "; ")


def comparison_rows(table: dict) -> list[dict]:
    return [
        {
            "company": r["name"],
            "period": r["period"],
            "value": r["value"],
            "unit": table["metric"]["unit"],
            "share_of_total_percent": r.get("share_of_total", ""),
            "share_of_participants_percent": r.get("share_of_participants", ""),
            "share_of_selected_percent": r.get("share_of_selected", ""),
            "change": r["previous"].get("absolute") or r["previous"].get("points") or "",
            "change_percent": r["previous"].get("percent") or "",
            "change_note": r["previous"].get("note") or "",
            "year_change_percent": r["year_ago"].get("percent") or "",
            "scope": r["scope"],
            "basis": r["basis"],
            "released_at": r["source"]["released_at_ist"],
            "source": r["source"]["title"],
            "url": r["source"]["url"],
            "locator": r["source"]["locator"],
        }
        for r in table["rows"]
    ]


def safe_cell(value) -> str:
    """Stop a spreadsheet from running text that looks like a formula."""
    text = "" if value is None else str(value)
    numeric = text.lstrip("-").replace(".", "", 1).isdigit()
    return f"'{text}" if text[:1] in "=+-@\t\r" and not numeric else text


def to_csv(brief: dict) -> bytes:
    rows = [{"measure": t["metric"]["label"], **r} for t in brief["tables"].values() for r in comparison_rows(t)]
    out = io.StringIO()
    if rows:
        writer = csv.DictWriter(out, list(rows[0]))
        writer.writeheader()
        writer.writerows({k: safe_cell(v) for k, v in r.items()} for r in rows)
    return out.getvalue().encode("utf-8-sig")


def to_markdown(brief: dict) -> str:
    lines = [f"# {brief['title']}", "", f"_{brief['disclaimer']}_", ""]
    if brief["as_of"]:
        lines += [f"Uses only documents released by {brief['as_of']}.", ""]
    lines += ["## Main findings", "", *[f"- {p}" for p in headline_points(brief)], ""]
    for table in brief["tables"].values():
        metric = table["metric"]
        lines += [f"## {metric['label']}, {table['period']}", ""]
        head, rows = table_lines(table)
        lines += [f"| {' | '.join(head)} | Source |", "|---" + "|---:" * (len(head) - 1) + "|---|"]
        for row, r in zip(rows, comparison_rows(table), strict=False):
            lines.append(f"| {' | '.join(row)} | [{r['source']}]({r['url']}) {r['locator']} |")
        for note in [*_more(len(table["rows"])), *_missing(table)]:
            lines += ["", note]
        lines.append("")
    if section := years_lines(brief["years"]):
        title, names, rows, notes = section
        lines += [f"## {title}", "", f"| {' | '.join(names)} |", "|---" + "|---:" * (len(names) - 1) + "|"]
        lines += [f"| {' | '.join(row)} |" for row in rows]
        for note in notes:
            lines += ["", note]
        lines.append("")
    lines += ["## Recent developments (90 days)", ""]
    lines += [
        f"- {e['published_on']} · {e['company']} · {e['title']} ({e['stage']}) [{e['source']}]({e['url']})"
        for e in brief["developments"]
    ] or ["None recorded."]
    lines += ["", "## Management statements", ""]
    lines += [
        f"- {s['speaker']}, {s['company']}, {s['said_on']}: “{s['quote']}” [source]({s['url']}). "
        f"Check: {s['check']['status']}."
        for s in brief["statements"]
    ] or ["None recorded."]
    lines += [
        "",
        "## Operational forecast",
        "",
        *all_forecast_lines(brief),
        "",
        "## Data coverage",
        "",
        "| Measure | Companies with data | Latest period | Released |",
        "|---|---:|---|---|",
    ]
    lines += [
        f"| {c['label']} | {c['companies']} of {c['participants']} | {c['latest_period'] or 'none'} | "
        f"{c['latest_release'] or 'none'} |"
        for c in brief["coverage"]
    ]
    return "\n".join(lines) + "\n"


def _missing(table: dict) -> list[str]:
    if len(table["missing"]) > 12:
        return [f"{len(table['missing'])} other companies have no figure for this period."]
    return ["Missing: " + named(table["missing"]) + "."] if table["missing"] else []


def withheld_lines(companies: list[dict]) -> list[str]:
    """Why companies have no forecast: by name for a few, by reason for a whole sector."""
    held = [c for c in companies if c["suppressed"]]
    if len(held) <= 12:
        return [f"**{c['name']}:** {c['suppressed']}" for c in held]
    return [f"**{n} companies:** {reason}" for reason, n in Counter(c["suppressed"] for c in held).most_common()]


def all_forecast_lines(brief: dict) -> list[str]:
    lines = forecast_lines(brief["forecast"])
    for forecast in brief["more_forecasts"]:
        lines += [f"{forecast['metric']['label']}:", *forecast_lines(forecast)]
    return lines


def forecast_lines(forecast: dict) -> list[str]:
    if forecast["status"] == "unavailable":
        return [forecast["reason"]]
    out = []
    for text in withheld_lines(forecast["companies"]):
        out.append(f"- No forecast. {text.replace('**', '')}")
    for c in forecast["companies"]:
        for f in c["forecasts"]:
            final = c["validation"][str(f["horizon"])]["models"][f["model"]]["final"]
            band = f", range {f['low']:,} to {f['high']:,}" if f["low"] is not None else ""
            out.append(
                f"- {c['name']}, {f['target_label']}: {f['point']:,}{band}. {f['model_label']}. Mean error in "
                f"{final['n']} held-out periods: {final['mae_percent']}%."
            )
    for item in forecast["leaders"]:
        if item["status"] == "withheld":
            out.append(f"- Who may lead, {item['horizon']} ahead: withheld. {item['reason']}")
            continue
        for a in item["answers"].values():
            out.append(
                f"- {a['label']}, {item['horizon']} ahead: {a.get('name') or 'too close to call'}. {a['reason']}"
            )
    return out


def to_pdf(brief: dict) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import CondPageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    navy, teal = colors.HexColor("#14284b"), colors.HexColor("#0b7a75")
    base = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=base["BodyText"], fontSize=9, leading=12.5)
    small = ParagraphStyle("s", parent=body, fontSize=7.5, leading=9.5)
    right = ParagraphStyle("r", parent=small, alignment=2)
    title = ParagraphStyle("t", parent=base["Title"], textColor=navy, alignment=0, fontSize=20, leading=24)
    head = ParagraphStyle("h", parent=base["Heading2"], textColor=teal, fontSize=12.5, spaceBefore=10)

    def text(value) -> str:
        # The built-in PDF fonts have no rupee sign.
        clean = str(value).replace("₹", "Rs ").encode("cp1252", "replace").decode("cp1252")
        return escape(clean)

    def section_head(value) -> list:
        """A heading that never sits alone at the foot of a page."""
        return [CondPageBreak(45 * mm), Paragraph(value, head)]

    def cells(values, bold: bool = False) -> list:
        """The first column reads left, figures read right."""
        return [
            Paragraph(f"<b>{text(v)}</b>" if bold else text(v), right if i else small) for i, v in enumerate(values)
        ]

    def grid(rows, widths):
        table = Table(rows, colWidths=widths, repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("LINEBELOW", (0, 0), (-1, 0), 0.8, navy),
                    ("LINEBELOW", (0, 1), (-1, -1), 0.25, colors.HexColor("#d5dbe3")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        return table

    flow = [Paragraph(text(brief["title"]), title), Paragraph(text(brief["disclaimer"]), small)]
    if brief["as_of"]:
        flow.append(Paragraph(f"Uses only documents released by {text(brief['as_of'])}.", small))
    flow += section_head("Main findings")
    flow += [Paragraph(f"&bull; {text(p)}", body) for p in headline_points(brief)]
    for table in brief["tables"].values():
        flow += section_head(text(f"{table['metric']['label']}, {table['period']}"))
        names, values = table_lines(table)
        rows = [[*cells(names, True), Paragraph("<b>Source</b>", small)]]
        for row, r in zip(values, comparison_rows(table), strict=False):
            url = escape(r["url"], {'"': "&quot;"})
            link = f'<link href="{url}" color="#0b7a75">{text(r["source"])}</link> {text(r["locator"])}'
            rows.append([*cells(row), Paragraph(link, small)])
        widths = [50, 32, 26, 17, 51] if len(names) == 4 else [62, 34, 80]
        flow.append(grid(rows, [w * mm for w in widths]))
        flow += [Paragraph(text(note), small) for note in [*_more(len(table["rows"])), *_missing(table)]]
    if section := years_lines(brief["years"]):
        heading, names, values, notes = section
        flow += section_head(text(heading))
        flow.append(grid([cells(names, True), *map(cells, values)], [w * mm for w in (74, 38, 38, 26)]))
        flow += [Paragraph(text(note), small) for note in notes]
    flow += section_head("Recent developments (90 days)")
    flow += [
        Paragraph(text(f"{e['published_on']}. {e['company']}: {e['title']} ({e['stage']}). {e['source']}"), body)
        for e in brief["developments"]
    ] or [Paragraph("None recorded.", body)]
    flow += section_head("Management statements")
    flow += [
        Paragraph(text(f"{s['speaker']}, {s['company']}, {s['said_on']}: “{s['quote']}”"), body)
        for s in brief["statements"]
    ] or [Paragraph("None recorded.", body)]
    flow += section_head("Operational forecast")
    flow += [Paragraph(text(line.lstrip("- ")), body) for line in all_forecast_lines(brief)]
    flow += section_head("Data coverage")
    flow.append(
        grid(
            [
                [Paragraph(f"<b>{h}</b>", small) for h in ("Measure", "Companies", "Latest period", "Released")],
                *[
                    [
                        Paragraph(text(v), small)
                        for v in (
                            c["label"],
                            f"{c['companies']} of {c['participants']}",
                            c["latest_period"] or "none",
                            c["latest_release"] or "none",
                        )
                    ]
                    for c in brief["coverage"]
                ],
            ],
            [80 * mm, 30 * mm, 33 * mm, 33 * mm],
        )
    )
    flow.append(Spacer(1, 4 * mm))
    out = io.BytesIO()

    def footer(canvas, doc):
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(colors.HexColor("#5a6675"))
        canvas.drawString(17 * mm, 10 * mm, f"ARTHANETRA Research AI {__version__}")
        canvas.drawRightString(193 * mm, 10 * mm, f"Page {doc.page}")

    SimpleDocTemplate(
        out,
        pagesize=A4,
        leftMargin=17 * mm,
        rightMargin=17 * mm,
        topMargin=16 * mm,
        bottomMargin=18 * mm,
        title=brief["title"],
        author="ARTHANETRA Research AI",
        invariant=1,
    ).build(flow, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()


def to_snapshot(brief: dict) -> bytes:
    """A ZIP that reproduces the brief: data, readable files, and a SHA-256 for each."""
    files = {
        "brief.json": json.dumps(brief, indent=1, sort_keys=True, ensure_ascii=False).encode(),
        "brief.md": to_markdown(brief).encode(),
        "comparison.csv": to_csv(brief),
        "brief.pdf": to_pdf(brief),
    }
    files["manifest.json"] = json.dumps(
        {
            "as_of": brief["as_of"],
            "industry": brief["industry"],
            "generator_version": __version__,
            "sha256": {n: hashlib.sha256(b).hexdigest() for n, b in files.items()},
        },
        indent=1,
    ).encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in sorted(files.items()):
            archive.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), content)
    return out.getvalue()


__all__ = ["build", "safe_cell", "to_csv", "to_markdown", "to_pdf", "to_snapshot"]
