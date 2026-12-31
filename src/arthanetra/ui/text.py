"""Numbers, dates and tables as the pages show them, and text from a source made safe."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from html import escape

from ..research import report

STEPS = ((Decimal(10**7), "crore"), (Decimal(10**5), "lakh"))
MONEY = "₹"


def plain(text: str) -> str:
    """Text from a source shows as it is. It must never act as formatting or as a link."""
    return re.sub(r"([\\`*_\[\]<>$~:#|])", r"\\\1", text)


def number(value, unit: str = "") -> str:
    """The exact figure."""
    if value is None or value == "":
        return "n/a"
    text = report._number(str(value))
    return f"₹{text}{unit[1:]}" if unit.startswith("₹") else f"{text}%" if unit == "%" else text


def signed(value, unit: str = "") -> str:
    if value in (None, ""):
        return "n/a"
    text = number(str(abs(Decimal(value))), unit)
    return f"{'+' if Decimal(value) >= 0 else '−'}{text}"


def scale_of(largest: float | Decimal, unit: str) -> tuple[int, str]:
    """What to divide counts by for reading, and its name. Rupee figures are already in crore."""
    if unit != "%" and MONEY not in unit:
        for size, name in STEPS:
            if abs(largest) >= size:
                return int(size), name
    return 1, ""


def compact(value, unit: str = "", sign: bool = False) -> str:
    """Large counts in crore or lakh, as they are read in India. Downloads and Ask keep the exact figure."""
    if value in (None, ""):
        return "n/a"
    amount = Decimal(str(value))
    size, name = scale_of(amount, unit)
    if size == 1:
        return signed(value, unit) if sign else number(value, unit)
    text = f"{abs(amount) / size:,.2f} {name}"
    return ("+" if amount >= 0 else "−") + text if sign else ("−" if amount < 0 else "") + text


def day(value: str | date | None) -> str:
    if not value:
        return ""
    when = date.fromisoformat(value) if isinstance(value, str) else value
    return f"{when.day} {when:%b %Y}"


def ordinal(n: int) -> str:
    ending = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{ending}"


_NUMERIC = re.compile(r"[+−-]?₹?[\d,]+(\.\d+)?( ?%| crore| lakh| points)?|n/a")


def table_html(rows: list[dict], tall: bool = False) -> str:
    """A table on a wide screen. On a phone each row becomes a card, so nothing is cut off."""
    columns = list(rows[0])
    head = "".join(f"<th scope='col'>{escape(str(c))}</th>" for c in columns)
    body = []
    for row in rows:
        cells = []
        for i, column in enumerate(columns):
            value = row.get(column)
            text = "" if value is None else str(value)
            kind = " class='num'" if i and _NUMERIC.fullmatch(text) else ""
            if text.startswith("https://"):
                shown = f"<a href='{escape(text, quote=True)}' target='_blank' rel='noopener noreferrer'>Open</a>"
            else:
                shown = escape(text)
            name = f" data-label='{escape(str(column), quote=True)}'"
            cells.append(f"<td{kind}{name}>{shown}</td>" if text else f"<td class='none'{name}></td>")
        body.append(f"<tr>{''.join(cells)}</tr>")
    return (
        f"<div class='tbl{' tall' if tall else ''}' tabindex='0'><table><thead><tr>{head}</tr></thead>"
        f"<tbody>{''.join(body)}</tbody></table></div>"
    )
