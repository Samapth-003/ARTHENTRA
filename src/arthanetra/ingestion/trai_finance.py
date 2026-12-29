"""Operator revenue from TRAI's quarterly "Indian Telecom Services Performance Indicators".

One table gives the adjusted gross revenue (AGR) from access services by operator. Its layout
changed over the years, so the reader does not trust column order: a row is kept only when the
printed percentage change follows from the printed amounts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pdfplumber

from ..timeutil import add_months

LISTING_URL = "https://www.trai.gov.in/release-publication/reports/performance-indicators-reports"


def _spaced(words: str) -> str:
    """The reports letter-space some words, so "Access" can come out as "A c cess"."""
    return r"\s*".join(re.escape(c) for c in words if c != " ")


OPERATORS = [
    ("reliance-jio", rf"(?:{_spaced('Reliance')}\s*)?{_spaced('Jio')}(?![a-z])"),
    ("bharti-airtel", _spaced("Bharti")),
    ("vodafone-idea", _spaced("Vodafone Idea")),
    ("bsnl", _spaced("BSNL")),
    ("mtnl", _spaced("MTNL")),
]
_TITLE = re.compile(
    rf"{_spaced('Access Service')}\s*s?\s*[-–]\s*(?:{_spaced('Service Provider')}|{_spaced('AGR of the top')})", re.I
)
ROUNDING = Decimal("0.06")
_NUMBER = re.compile(r"\(-\)\s*[\d.]+|-?\d[\d,]*(?:\.\d+)?")


@dataclass(frozen=True)
class AgrCell:
    entity_id: str
    period_end: date
    value: Decimal  # crore
    raw: str
    page: int


@dataclass
class AgrTable:
    cells: list[AgrCell] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def _numbers(text: str) -> list[tuple[Decimal, str]]:
    out = []
    for found in _NUMBER.finditer(text):
        raw = found.group()
        try:
            out.append((Decimal(raw.replace("(-)", "-").replace(",", "").replace(" ", "")), raw))
        except InvalidOperation:
            return []
    return out


def _gap(now: Decimal, before: Decimal, printed: Decimal) -> Decimal:
    """How far the printed percentage is from the one that the amounts give."""
    return abs((now / before - 1) * 100 - printed) if before > 0 else Decimal(999)


def _read_row(text: str, period_end: date) -> list[tuple[date, Decimal, str]] | None:
    """Figures by quarter, or None when the row does not add up."""
    found = _numbers(text)
    if len(found) >= 5:  # a year ago, last quarter, this quarter, change over the quarter, over the year
        (year, r1), (last, r2), (now, r3), (q, _), (y, _) = found[:5]
        # One of the two changes may be a misprint; both being off means misread amounts.
        off = sorted([_gap(now, last, q), _gap(now, year, y)])
        if off[0] <= ROUNDING and off[1] <= Decimal("0.5"):
            return [
                (period_end, now, r3),
                (add_months(period_end, -3), last, r2),
                (add_months(period_end, -12), year, r1),
            ]
    elif len(found) >= 3:  # this quarter, last quarter, change
        (now, r1), (last, r2), (q, _) = found[:3]
        if _gap(now, last, q) <= ROUNDING:
            return [(period_end, now, r1), (add_months(period_end, -3), last, r2)]
    return None


def read_text(text: str, page: int, period_end: date) -> AgrTable:
    table = AgrTable()
    title = _TITLE.search(text)
    if not title:
        return table
    lines = text[title.end() :].splitlines()
    for line, following in zip(lines, [*lines[1:], ""], strict=True):
        if re.match(r"\s*(3\.\d+\s|Table)", line) and table.cells:
            break
        for entity_id, label in OPERATORS:
            found = re.match(rf"\s*{label}(.*)", line, re.I)
            if not found or any(c.entity_id == entity_id for c in table.cells):
                continue
            # A long name can push its figures to the next line.
            figures = found.group(1) if _numbers(found.group(1)) else following
            row = _read_row(figures, period_end)
            if row is None:
                if _numbers(figures):
                    table.problems.append(f"page {page}: {line.strip()!r} does not add up")
                continue
            table.cells += [AgrCell(entity_id, end, value, raw, page) for end, value, raw in row]
    return table


def extract(path: Path, period_end: date) -> AgrTable:
    with pdfplumber.open(path) as pdf:
        numbers = range(1, len(pdf.pages) + 1)
        # The table sits in the chapter on finance, so those pages are read first.
        for number in sorted(numbers, key=lambda n: (not 70 <= n <= 110, n)):
            page = pdf.pages[number - 1]
            text = page.extract_text() or ""
            page.close()
            if _TITLE.search(text) and (table := read_text(text, number, period_end)).cells:
                return table
    return AgrTable(problems=["the table of revenue by operator was not found"])
