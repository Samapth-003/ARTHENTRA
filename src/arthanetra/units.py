"""Decimal arithmetic, Indian number formats and unit conversion.

Every published figure is handled as :class:`decimal.Decimal`. Floats appear only
inside the forecasting models, never in reported values or shares.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

# Multipliers to the base unit of each family.
SCALES: dict[str, tuple[str, Decimal]] = {
    "count": ("count", Decimal(1)),
    "subscriptions": ("count", Decimal(1)),
    "thousand": ("count", Decimal(1_000)),
    "lakh": ("count", Decimal(100_000)),
    "million": ("count", Decimal(1_000_000)),
    "crore": ("count", Decimal(10_000_000)),
    "tonnes": ("mass", Decimal(1)),
    "million_tonnes": ("mass", Decimal(1_000_000)),
    "inr": ("money", Decimal(1)),
    "inr_lakh": ("money", Decimal(100_000)),
    "inr_million": ("money", Decimal(1_000_000)),
    "inr_crore": ("money", Decimal(10_000_000)),
    "inr_lakh_crore": ("money", Decimal(1_000_000_000_000)),
    "percent": ("ratio", Decimal(1)),
    "bps": ("ratio", Decimal("0.01")),
    "teu": ("teu", Decimal(1)),
}

UNIT_LABELS = {
    "count": "",
    "subscriptions": "subscriptions",
    "tonnes": "tonnes",
    "million_tonnes": "million tonnes",
    "inr": "₹",
    "inr_crore": "₹ crore",
    "inr_lakh_crore": "₹ lakh crore",
    "percent": "%",
}


class UnitError(ValueError):
    """Raised when two units cannot be compared."""


def parse_number(raw: str | None) -> Decimal | None:
    """Parse a published figure. Dashes and blanks mean *not reported*, never zero.

    Handles western and Indian digit grouping, accounting negatives in
    parentheses, the Unicode minus sign, currency signs and percent signs.
    """
    if raw is None:
        return None
    text = str(raw).strip().replace("\u2212", "-").replace("\u00a0", "")
    text = re.sub(r"^(₹|Rs\.?|INR)\s*", "", text, flags=re.I).rstrip("%").strip()
    if text.lower() in {"", "-", "--", "–", "—", "na", "n.a.", "n/a", "nil reported", "not reported"}:
        return None
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()").replace(",", "").replace(" ", "")
    if not re.fullmatch(r"[+-]?(\d+(\.\d*)?|\.\d+)", text):
        raise ValueError(f"not a number: {raw!r}")
    try:
        value = Decimal(text)
    except InvalidOperation as exc:  # pragma: no cover - guarded by the regex
        raise ValueError(f"not a number: {raw!r}") from exc
    return -value if negative else value


def convert(value: Decimal, source: str, target: str) -> Decimal:
    """Convert between units of one family. Crossing families is an error."""
    if source == target:
        return value
    try:
        family_a, scale_a = SCALES[source]
        family_b, scale_b = SCALES[target]
    except KeyError as exc:
        raise UnitError(f"unknown unit {exc.args[0]!r}") from exc
    if family_a != family_b:
        raise UnitError(f"cannot convert {source} to {target}")
    return value * scale_a / scale_b


def group_indian(value: Decimal | int) -> str:
    """12345678 -> 1,23,45,678."""
    number = Decimal(value)
    sign = "-" if number < 0 else ""
    whole, _, frac = f"{abs(number):f}".partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        head = re.sub(r"(?<=\d)(?=(\d\d)+$)", ",", head)
        whole = f"{head},{tail}"
    return sign + whole + (f".{frac}" if frac else "")


def quantize(value: Decimal, places: int = 2) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Change:
    """A change between two periods, with the reason when growth is withheld."""

    absolute: Decimal | None
    relative_pct: Decimal | None
    percentage_points: Decimal | None
    note: str | None = None


def change(
    current: Decimal | None,
    previous: Decimal | None,
    *,
    is_ratio: bool = False,
    minimum_base: Decimal = Decimal(0),
) -> Change:
    """Absolute, relative and percentage-point change under one set of rules.

    * ratios change in percentage points, never in relative percent;
    * relative growth needs a positive base of at least ``minimum_base``;
    * a missing side gives no change, because missing is not zero.
    """
    if current is None or previous is None:
        return Change(None, None, None, "One of the two periods is not reported.")
    diff = current - previous
    if is_ratio:
        return Change(None, None, diff, None)
    if previous <= 0:
        return Change(diff, None, None, "Relative growth withheld: base is zero or negative.")
    if previous < minimum_base:
        return Change(diff, None, None, "Relative growth withheld: base is below the minimum scale.")
    return Change(diff, diff / previous * 100, None, None)


def median(values: list[Decimal]) -> Decimal | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
