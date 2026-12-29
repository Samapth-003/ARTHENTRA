"""RBI appendix tables that list every domestic bank by ownership group."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from decimal import Decimal

from ..units import parse_number

SHAREHOLDING_URL = "https://rbi.org.in/Scripts/PublicationsView.aspx?id=23651"
BRANCHES_URL = "https://rbi.org.in/Scripts/PublicationsView.aspx?id=23653"


@dataclass(frozen=True)
class BankFigure:
    group: str  # public, private
    bank: str
    metric: str
    value: Decimal
    raw: str


def _rows(page: str) -> list[list[str]]:
    rows = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I):
        cells = [
            re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)
        ]
        if any(cells):
            rows.append(cells)
    return rows


def _by_bank(page: str, column: int, metric: str) -> list[BankFigure]:
    group, found = None, []
    for cells in _rows(page):
        joined = " ".join(cells[:2])
        if re.search(r"Public Sector Banks", joined):
            group = "public"
        elif re.search(r"Private Sector Banks", joined):
            group = "private"
        elif re.search(r"(Foreign|Small Finance|Payments|Local Area|Regional)[\w ]*Banks", joined):
            group = None
        elif group and len(cells) > column and re.fullmatch(r"\d{1,2}", cells[0]) and re.search("[A-Za-z]", cells[1]):
            found.append(BankFigure(group, cells[1], metric, parse_number(cells[column]) or Decimal(0), cells[column]))
    return found


def parse_shareholding(page: str) -> list[BankFigure]:
    return _by_bank(page, 2, "government_holding")


def parse_branches(page: str) -> list[BankFigure]:
    return _by_bank(page, 6, "branches")


def clean_bank_name(name: str) -> str:
    return re.sub(r"\s+(Ltd\.?|Limited)$", "", name.strip(" .*#@")).strip()
