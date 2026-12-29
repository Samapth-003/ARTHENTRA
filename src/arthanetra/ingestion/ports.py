"""Ministry of Ports monthly cargo reports: Table 1, cargo by major port.

Each port appears as an Overseas, a Coastal and a Total line. The parser accepts a port
only if overseas plus coastal equals its total, and accepts the table only if the
ports add up to the printed all-ports total. Kolkata Dock System and Haldia Dock Complex
are parts of SMP Kolkata: they are stored as facilities and never added on top of it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

import pdfplumber

from ..timeutil import month_end
from ..units import parse_number
from .pdfwords import lines_of, page_words
from .trai import MONTHS, _join_split_digits

LISTING_URL = "https://shipmin.gov.in/en/transport-reseach/monthly-cargo-traffic-handled-major-ports"

PORTS = [
    ("Kolkata Dock System", r"\bKDS\b|Kolkata Dock"),
    ("Haldia Dock Complex", r"\bHDC\b|Haldia"),
    ("Syama Prasad Mookerjee Port, Kolkata", r"SMP|Syama|Kolkata"),
    ("Paradip Port", r"Paradip"),
    ("Visakhapatnam Port", r"Visakh|Vizag"),
    ("Kamarajar Port", r"Kamara|Ennore"),
    ("Chennai Port", r"Chennai"),
    ("V.O. Chidambaranar Port", r"V\.? ?O\.? ?C|Tuticorin|Chidambar"),
    ("Cochin Port", r"Cochin"),
    ("New Mangalore Port", r"\bMang|NMP"),
    ("Mormugao Port", r"Mormug"),
    ("Mumbai Port", r"Mumbai|MbPA"),
    ("Jawaharlal Nehru Port", r"JNP|Nehru"),
    ("Deendayal Port", r"\bDee|Kandla"),
]
PARTS_OF_KOLKATA = {"Kolkata Dock System", "Haldia Dock Complex"}


@dataclass
class CargoRow:
    port: str
    kind: str  # overseas, coastal, total
    period_end: date
    tonnes: Decimal
    raw: str
    page: int
    precision: Decimal  # rounding of the printed table, in tonnes


@dataclass
class CargoExtraction:
    period_end: date | None = None
    rows: list[CargoRow] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def period_from_title(title: str) -> date | None:
    found = re.search(r"\b(" + "|".join(m[:3] for m in MONTHS) + r")[a-z]*[\s,]*(\d{4})", title, re.I)
    if not found:
        return None
    number = next(i for m, i in MONTHS.items() if m[:3] == found.group(1).lower())
    return month_end(int(found.group(2)), number)


def _pair(line: list[dict]) -> tuple[str, str] | None:
    """(same month last year, this month) from one table line."""
    words = _join_split_digits(line)
    if words and re.fullmatch(r"\d{1,2}", words[0]["text"]):
        words = words[1:]  # serial number
    figures = [w["text"] for w in words if re.fullmatch(r"-|[\d,]+(\.\d+)?", w["text"])]
    if len(figures) < 4:
        return None
    share_between = "." in figures[1]
    return figures[0], figures[2] if share_between else figures[1]


def extract(path: Path, period_end: date) -> CargoExtraction:
    out = CargoExtraction(period_end)
    with pdfplumber.open(path) as pdf:
        for number, page in enumerate(pdf.pages, start=1):
            if sum(c["text"].isdigit() for c in page.chars) < 400:
                continue
            for tolerance in (2.5, 4.0):
                attempt = _read(lines_of(page_words(page), tolerance), number, period_end)
                if (len(attempt.rows), len(attempt.problems)) > (len(out.rows), len(out.problems)):
                    out = attempt
                if attempt.rows and not attempt.problems:
                    return attempt
    if not out.rows and not out.problems:
        out.problems.append("no cargo table passed its checks; the file may be a scan")
    return out


def _read(lines: list[list[dict]], page: int, period_end: date) -> CargoExtraction:
    out = CargoExtraction(period_end)
    texts = [" ".join(w["text"] for w in line) for line in lines]
    if not any("Oversea" in t for t in texts) or not any("Coastal" in t for t in texts):
        return out
    thousand = any(re.search(r"['’`‘]? ?000 ?(tonnes|T)|thousand tonnes|in '000", t, re.I) for t in texts)
    previous = date(period_end.year - 1, period_end.month, 1)
    periods = (month_end(previous.year, previous.month), period_end)
    grand: dict[date, Decimal] = {}
    starts = [
        i
        for i, t in enumerate(texts)
        if _pair(lines[i]) and ("Oversea" in t or (i > 0 and texts[i - 1].endswith("Oversea")))
    ]
    for start in starts:
        block = [i for i in range(start, min(start + 6, len(lines))) if _pair(lines[i])][:3]
        if len(block) < 3 or "Coastal" not in texts[block[1]]:
            continue
        label = " ".join(texts[max(start - 1, 0) if not _pair(lines[max(start - 1, 0)]) else start : block[2] + 1])
        pairs = [_pair(lines[i]) for i in block]
        name = next((n for n, pattern in PORTS if re.search(pattern, label)), None)
        is_grand = name is None and len(re.findall(r"\bTotal\b", label)) >= 2
        if name is None and not is_grand:
            out.problems.append(f"page {page}: unknown port in {label[:60]!r}")
            continue
        for side, period in enumerate(periods):
            overseas, coastal, total = (parse_number(p[side]) or Decimal(0) for p in pairs)
            in_thousands = thousand or total < 40_000
            step = Decimal(1000) if in_thousands else Decimal(1)
            if abs(overseas + coastal - total) > 2:
                out.problems.append(f"page {page}: {name or 'all ports'} {period:%b %Y} parts do not add up")
                continue
            if is_grand:
                grand[period] = total * step
                continue
            for kind, value, raw in zip(
                ("overseas", "coastal", "total"), (overseas, coastal, total), (p[side] for p in pairs), strict=True
            ):
                out.rows.append(CargoRow(name, kind, period, value * step, raw, page, step))
    for period in periods:
        ports = [r for r in out.rows if r.kind == "total" and r.period_end == period and r.port not in PARTS_OF_KOLKATA]
        names = {r.port for r in out.rows if r.period_end == period}
        added = sum((r.tonnes for r in ports), Decimal(0))
        if "Syama Prasad Mookerjee Port, Kolkata" not in names:
            added += sum(
                (
                    r.tonnes
                    for r in out.rows
                    if r.kind == "total" and r.period_end == period and r.port in PARTS_OF_KOLKATA
                ),
                Decimal(0),
            )
        if period not in grand or abs(added - grand[period]) > 15 * (ports[0].precision if ports else 1):
            out.problems.append(f"page {page}: {period:%b %Y} ports add to {added}, printed {grand.get(period)}")
            out.rows = [r for r in out.rows if r.period_end != period]
    return out
