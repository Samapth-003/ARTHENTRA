"""TRAI telecom subscription reports: discovery and table extraction.

Discovery reads the regulator's publication directory. Extraction reads the
service-area table in each PDF by word coordinates. Every extracted table must pass
an arithmetic check: provider totals must add up to the printed all-provider
total. A table that fails is sent to the review queue instead of the database.

Definitions, which is where old and new series are easily confused:

``wireless_mobile_incl_m2m``
    The press-release series up to October 2026. It counts consumer mobile and
    machine-to-machine connections together. Fixed wireless is reported separately.
    Bharti Airtel's figure jumps by 68.5 million in December 2025 with no matching
    change in net additions elsewhere; see ``config/definition_breaks.yaml``.
``mobile``
    Consumer mobile only, published separately from the November 2026 report.
``m2m``
    Machine-to-machine only, published separately from the November 2026 report.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urljoin

import pdfplumber

from ..timeutil import add_months, month_end
from ..units import parse_number
from .pdfwords import lines_of as _lines
from .pdfwords import page_words

BASE_URL = "https://www.trai.gov.in"
LISTING_URL = BASE_URL + "/release-publication/reports/telecom-subscriptions-reports"

MONTHS = {
    m.lower(): i
    for i, m in enumerate(
        [
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ],
        start=1,
    )
}

OPERATORS = [
    ("Bharti Airtel", r"Bharti(?:Airtel)?"),
    ("Reliance Communications", r"RelianceCom"),
    ("Reliance Jio", r"RelianceJio"),
    ("Vodafone Idea", r"VodafoneIdea"),
    ("Tata Teleservices", r"(?<!including)(?<!\()TataTele"),
    ("BSNL VNOs", r"BSNL\(VNO"),
    ("BSNL", r"BSNL(?!\(VNO)"),
    ("MTNL", r"MTNL"),
    ("Total", r"Total"),
]


@dataclass(frozen=True)
class Publication:
    title: str
    period_end: date
    published: date
    url: str


@dataclass
class Cell:
    metric: str
    operator: str
    area: str
    period_end: date
    value: Decimal
    raw: str
    page: int


@dataclass
class Extraction:
    cells: list[Cell] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def parse_listing(page: str) -> list[Publication]:
    """Read one page of the publication directory."""
    found = []
    for block in page.split("views-view-grid__item-inner")[1:]:
        link = re.search(r'href="([^"]+\.pdf[^"]*)"', block, re.I)
        day = re.search(r'field-date"><div class="field-content">(\d{2}/\d{2}/\d{4})', block)
        title = re.search(r'field-title"><div class="field-content">(.*?)</div>', block, re.S)
        if not (link and day and title):
            continue
        name = html.unescape(title.group(1)).strip()
        period = re.search(r"(" + "|".join(MONTHS) + r")\W+(\d{4})", name, re.I)
        if not period or "corrigendum" in name.lower():
            continue
        published = datetime.strptime(day.group(1), "%d/%m/%Y").date()
        period_end = month_end(int(period.group(2)), MONTHS[period.group(1).lower()])
        if period_end >= published:  # the directory itself contains mislabelled rows
            continue
        found.append(Publication(name, period_end, published, urljoin(BASE_URL, link.group(1))))
    return found


def _join_split_digits(line: list[dict]) -> list[dict]:
    """Rejoin figures that the PDF spacing splits, such as ``4 06,961,738``."""
    out: list[dict] = []
    for word in line:
        previous = out[-1] if out else None
        if (
            previous
            and re.fullmatch(r"\(?\d{1,3}", previous["text"])
            and re.fullmatch(r"[\d,]+\)?", word["text"])
            and word["x0"] - previous["x1"] < 1.5
        ):
            previous.update(text=previous["text"] + word["text"], x1=word["x1"])
        else:
            out.append(dict(word))
    return out


_FIGURE = re.compile(r"\(?-?[\d,]*\d\)?|-")


def _figures(line: list[dict]) -> list[dict]:
    return [w for w in _join_split_digits(line) if _FIGURE.fullmatch(w["text"])]


def _operators(header: list[list[dict]]) -> list[str]:
    hits: list[tuple[float, str]] = []
    for line in header:
        chars, xs = "", []
        for word in line:
            text = word["text"].replace("’", "'")
            chars += text
            step = (word["x1"] - word["x0"]) / max(len(text), 1)
            xs += [word["x0"] + step * i for i in range(len(text))]
        for name, pattern in OPERATORS:
            hits += [(xs[m.start()], name) for m in re.finditer(pattern, chars)]
    ordered: list[str] = []
    for _, name in sorted(hits):
        if name not in ordered:
            ordered.append(name)
    return ordered


_NOT_AREAS = ("net addition", "rural", "urban", "note", "circle", "lsa")


def _metric_for(text: str) -> str | None:
    head = re.sub(r"\s+", " ", text[:1500])
    if re.search(r"State ?/ ?UT-wise|Wireline (Telephone )?Subscriber Base|FWA|VLR", head, re.I):
        return None
    if re.search(r"LSA-wise Mobile Subscriber Base", head, re.I):
        return "mobile"
    if re.search(r"LSA-wise M2M Subscriber Base", head, re.I):
        return "m2m"
    if re.search(r"Wireless ?(\( ?Mobile ?\))? ?Subscriber Base", head, re.I):
        return "wireless_mobile_incl_m2m"
    return None


def _extract_table(words, number: int, metric: str, period_end: date) -> Extraction:
    """Read one table, trying several row tolerances and keeping the cleanest reading.

    The sum checks decide which reading is right, so a loose tolerance cannot let a
    wrong number through.
    """
    best: Extraction | None = None
    for tolerance in (2.5, 4.0, 5.5, 7.0):
        attempt = _read_table(words, tolerance, number, metric, period_end)
        if best is None or (len(attempt.cells), -len(attempt.problems)) > (len(best.cells), -len(best.problems)):
            best = attempt
        if attempt.cells and not attempt.problems:
            break
    return best


def _read_table(words, tolerance: float, number: int, metric: str, period_end: date) -> Extraction:
    result = Extraction()
    lines = _lines(words, tolerance)
    total_at = next(
        (i for i, line in enumerate(lines) if line[0]["text"].lower().startswith("total") and len(_figures(line)) >= 6),
        None,
    )
    if total_at is None:
        result.problems.append(f"page {number}: no readable total row")
        return result
    first_row = next(i for i, line in enumerate(lines) if len(_figures(line)) >= 6)
    operators = _operators(lines[:first_row])
    columns = _figures(lines[total_at])
    n = len(operators)
    if not operators or operators[-1] != "Total" or len(columns) not in (2 * n, 2 * n + 1):
        result.problems.append(f"page {number}: header has {n} providers but the total row has {len(columns)} figures")
        return result
    columns = columns[: 2 * n]
    periods = (add_months(period_end, -1), period_end)
    values = [parse_number(c["text"]) for c in columns]
    for offset, period in enumerate(periods):
        parts = sum((v or Decimal(0)) for v in values[offset : 2 * n - 2 : 2])
        printed = values[2 * n - 2 + offset]
        if parts != printed:
            result.problems.append(
                f"page {number}: {period:%b %Y} providers add to {parts}, printed total is {printed}"
            )
    if result.problems:
        return result

    for index, (column, value) in enumerate(zip(columns, values, strict=True)):
        if value is not None:
            result.cells.append(
                Cell(metric, operators[index // 2], "All India", periods[index % 2], value, column["text"], number)
            )
    for line in lines[first_row:total_at]:
        label = " ".join(w["text"] for w in line if not _FIGURE.fullmatch(w["text"])).strip()
        figures = _figures(line)
        if not label or label.lower().startswith(_NOT_AREAS) or len(figures) < 4:
            continue
        row: dict[int, dict] = {}
        for figure in figures:
            nearest = min(range(len(columns)), key=lambda i: abs(columns[i]["x1"] - figure["x1"]))
            if abs(columns[nearest]["x1"] - figure["x1"]) < 14:
                row[nearest] = figure
        parsed = {i: parse_number(f["text"]) for i, f in row.items()}
        for offset, period in enumerate(periods):
            printed = parsed.get(2 * n - 2 + offset)
            parts = sum((parsed.get(i) or Decimal(0)) for i in range(offset, 2 * n - 2, 2))
            if printed is None or parts != printed:
                result.problems.append(f"page {number}: row {label!r} fails its sum check for {period:%b %Y}")
                continue
            for i in range(offset, 2 * n, 2):
                if parsed.get(i) is not None:
                    result.cells.append(
                        Cell(metric, operators[i // 2], _area(label), period, parsed[i], row[i]["text"], number)
                    )
    return result


def _area(label: str) -> str:
    compact = re.sub(r"[^A-Za-z&]", "", label).lower()
    names = {
        "andhrapradesh": "Andhra Pradesh",
        "assam": "Assam",
        "bihar": "Bihar",
        "delhi": "Delhi",
        "gujarat": "Gujarat",
        "haryana": "Haryana",
        "himachalpradesh": "Himachal Pradesh",
        "j&k": "Jammu & Kashmir",
        "jammu&kashmir": "Jammu & Kashmir",
        "karnataka": "Karnataka",
        "kerala": "Kerala",
        "kolkata": "Kolkata",
        "madhyapradesh": "Madhya Pradesh",
        "maharashtra": "Maharashtra",
        "mumbai": "Mumbai",
        "northeast": "North East",
        "orissa": "Odisha",
        "odisha": "Odisha",
        "punjab": "Punjab",
        "rajasthan": "Rajasthan",
        "tamilnadu": "Tamil Nadu",
        "tamilnaduinclchennai": "Tamil Nadu",
        "upe": "Uttar Pradesh (East)",
        "uttarpradesheast": "Uttar Pradesh (East)",
        "upw": "Uttar Pradesh (West)",
        "uttarpradeshwest": "Uttar Pradesh (West)",
        "westbengal": "West Bengal",
    }
    return names.get(compact, re.sub(r"\s+", " ", label))


def _extract_vlr(words, number: int, period_end: date) -> list[Cell]:
    """Active share: peak VLR as a percentage of the reported subscriber base."""
    lines = _lines(words, tolerance=4)
    percent = re.compile(r"\d{1,3}\.\d{1,2}%?")
    rows = [(i, [w for w in line if percent.fullmatch(w["text"])]) for i, line in enumerate(lines)]
    rows = [(i, r) for i, r in rows if len(r) >= 4]
    if len(rows) < 15:
        return []
    operators = [o for o in _operators(lines[: rows[0][0]]) if o != "Total"] + ["Total"]
    last = rows[-1][1]
    if len(last) != len(operators) or len(last) < max(len(r) for _, r in rows):
        return []
    return [
        Cell("active_share", name, "All India", period_end, parse_number(w["text"]), w["text"], number)
        for name, w in zip(operators, last, strict=True)
    ]


def extract(path: Path, period_end: date) -> Extraction:
    """Extract every supported table from one report."""
    result = Extraction()
    with pdfplumber.open(path) as pdf:
        for number, page in enumerate(pdf.pages, start=1):
            if sum(c["text"].isdigit() for c in page.chars) < 250:
                continue
            words = page_words(page)
            text = "\n".join(" ".join(w["text"] for w in line) for line in _lines(words))
            if re.search(r"Proportion of VLR", text, re.I):
                result.cells += _extract_vlr(words, number, period_end)
                continue
            metric = _metric_for(text)
            if metric is None:
                continue
            table = _extract_table(words, number, metric, period_end)
            result.cells += table.cells
            result.problems += table.problems
    if not any(c.area == "All India" and c.metric != "active_share" for c in result.cells):
        result.problems.append("no subscriber table passed its checks; the file may be a scan")
    return result
