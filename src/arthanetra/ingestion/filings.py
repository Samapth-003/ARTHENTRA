"""Quarterly and yearly results that the companies filed with the exchange.

The figures come from the project's sister application, Arthanetra, which reads the filings,
checks every figure and publishes it with the address and page of its filing. This module takes
those lists over. It never contacts an exchange, and it stores figures and links, not filings.

What it adds is arithmetic only: net interest income, margins, growth against the figure printed
beside it, and a quarter that follows from a half-year or a year. All of it is marked "derived".
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..catalogue.service import key_of
from ..models import Entity, Listing, Source
from ..timeutil import add_months
from .importer import PackImporter, ensure_document

SOURCE_ID = "company-filings"
# The folder that the sister application updates whenever a company reports.
BASE = "https://raw.githubusercontent.com/Samapth-003/Arthanetra/main/data"
FILES = {
    "reports": "starter/reports.csv",
    "figures": "starter/figures.csv",
    "companies": "companies.csv",
    "profiles": "company_profiles.csv",
}
RULE = (
    "The list gives no publication date. The legal deadline is used: 45 days after a quarter ends, "
    "60 days after a financial year ends."
)
CRORE = {
    "crore": Decimal(1),
    "lakh": Decimal("0.01"),
    "million": Decimal("0.1"),
    "thousand": Decimal("0.0001"),
    "rupee": Decimal("0.0000001"),
}
# Printed rows behind each measure, by type of company.
TOP = {"bank": "bank_total_income", "nbfc": "total_income", "insurer": "total_income"}
PROFIT = {"bank": "bank_net_profit"}
FLOWS = {"insurer_gross_premium": "premium"}
RATIOS = {"bank_gross_npa_pct": "gross_npa", "bank_net_npa_pct": "net_npa"}
NEEDED = {
    *TOP.values(),
    *PROFIT.values(),
    *FLOWS,
    *RATIOS,
    "revenue_from_operations",
    "profit_for_year",
    "bank_interest_earned",
    "bank_interest_expended",
}
COLUMNS = {
    "reports": ["key", "symbol", "filing_type", "period_end", "published_on", "source_url", "checksum"],
    "figures": ["report", "metric", "scope", "period_end", "months", "printed", "unit", "page"],
}


def trim(name: str, rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """The part of a list that this platform uses."""
    if name not in COLUMNS:
        return rows
    return [{c: r[c] for c in COLUMNS[name]} for r in rows if name != "figures" or r["metric"] in NEEDED]


def released(report: dict[str, str]) -> tuple[date, str | None]:
    if report["published_on"]:
        return date.fromisoformat(report["published_on"]), None
    end = date.fromisoformat(report["period_end"])
    return end + timedelta(days=60 if end.month == 3 else 45), RULE


class _Company:
    """All printed figures of one company, in the wider scope that it reports."""

    def __init__(self, profile: str, reports: list[dict], cells: dict[str, list[dict]]):
        self.reports = sorted(reports, key=lambda r: (released(r)[0], r["period_end"], r["key"]))
        self.order = {r["key"]: n for n, r in enumerate(self.reports)}
        self.scope = self._scope(profile, cells)
        # (measure, period end, months) -> report -> (value, printed, unit, page)
        self.cells: dict[tuple, dict[str, tuple]] = defaultdict(dict)
        for report in self.reports:
            for c in cells[report["key"]]:
                # A bank's bad-loan ratios are often printed for the bank alone.
                if c["scope"] != self.scope and c["metric"] not in RATIOS:
                    continue
                printed = Decimal(c["printed"])
                value = printed * CRORE[c["unit"]] if c["unit"] in CRORE else printed
                key = (c["metric"], date.fromisoformat(c["period_end"]), int(c["months"]))
                self.cells[key].setdefault(report["key"], (value, c["printed"], c["unit"], c["page"]))

    def _scope(self, profile: str, cells) -> str:
        wanted = {TOP.get(profile, "revenue_from_operations"), PROFIT.get(profile, "profit_for_year")}
        for report in reversed(self.reports):
            if report["filing_type"] == "annual_report":
                continue
            scopes = {c["scope"] for c in cells[report["key"]] if c["metric"] in wanted and c["months"] == "3"}
            if scopes:
                return "consolidated" if "consolidated" in scopes else "standalone"
        return "consolidated"

    def newest(self, metric: str, end: date, months: int) -> tuple[Decimal, str] | None:
        found = self.cells.get((metric, end, months))
        if not found:
            return None
        key = max(found, key=self.order.__getitem__)
        return found[key][0], key

    def settled(self, metric: str, end: date, months: int) -> tuple[Decimal, str] | None:
        """The newest value, but only if no filing gives a different one."""
        found = self.cells.get((metric, end, months), {})
        values = [v[0] for v in found.values()]
        if not values or max(values) - min(values) > abs(max(values)) * Decimal("0.002"):
            return None
        return self.newest(metric, end, months)


def _worked_out(company: _Company, metric: str, years: set[int]) -> dict[date, tuple[Decimal, str, str]]:
    """Quarters that follow by subtraction from totals which no later filing changed."""
    out = {}
    for year in years:
        ends = [date(year - 1, 6, 30), date(year - 1, 9, 30), date(year - 1, 12, 31), date(year, 3, 31)]
        for missing, end in enumerate(ends):
            if company.newest(metric, end, 3):
                continue
            for size, name in ((2, "half-year"), (3, "nine months"), (4, "full year")):
                if missing >= size:
                    continue
                total = company.settled(metric, ends[size - 1], size * 3)
                others = [company.settled(metric, e, 3) for i, e in enumerate(ends[:size]) if i != missing]
                half = company.settled(metric, ends[1], 6)
                if size > 2 and missing >= 2 and half:
                    others = [half] + [company.settled(metric, ends[i], 3) for i in range(2, size) if i != missing]
                if total is None or None in others:
                    continue
                keys = [total[1], *(o[1] for o in others)]
                out[end] = (
                    total[0] - sum(o[0] for o in others),
                    max(keys, key=company.order.__getitem__),
                    f"{name.capitalize()} less the other quarters",
                )
                break
    return out


def _steady(top: dict[date, Decimal], end: date) -> bool:
    """A worked-out quarter must look like its neighbours, or a restatement may be hiding in it."""
    near = [top[e] for e in (add_months(end, -3), add_months(end, 3)) if e in top and top[e] > 0]
    return bool(near) and all(Decimal("0.6") < top[end] / n < Decimal("1.67") for n in near)


def convert(tables: dict[str, list[dict[str, str]]]) -> dict[str, list[dict]]:
    """symbol -> rows ready to store: metric, scope, frequency, period_end, value, unit, basis, locator, report."""
    profiles = {r["symbol"]: r["profile"] for r in tables["profiles"]}
    cells = defaultdict(list)
    for row in tables["figures"]:
        if row["metric"] in NEEDED:
            cells[row["report"]].append(row)
    by_company = defaultdict(list)
    for report in tables["reports"]:
        if report["key"] in cells:
            by_company[report["symbol"]].append(report)
    out = {}
    for symbol, reports in by_company.items():
        profile = profiles.get(symbol, "industrial")
        out[symbol] = _rows(profile, _Company(profile, reports, cells))
    return out


def _rows(profile: str, company: _Company) -> list[dict]:
    rows: list[dict] = []

    def add(metric, frequency, end, value, unit, basis, locator, report, raw="", raw_unit="") -> None:
        rows.append(
            dict(
                metric=metric,
                scope=company.scope,
                frequency=frequency,
                period_end=end,
                value=value,
                unit=unit,
                basis=basis,
                locator=locator,
                report=report,
                raw_value=raw or str(value),
                raw_unit=raw_unit or unit,
            )
        )

    top = TOP.get(profile, "revenue_from_operations")
    profit = PROFIT.get(profile, "profit_for_year")
    measures = {top: "revenue", profit: "net_profit", **FLOWS}
    for (metric, end, months), found in company.cells.items():
        for report, (value, printed, unit, page) in found.items():
            if metric in measures and months in (3, 12) and (months == 3 or end.month == 3):
                name, frequency = measures[metric], "quarterly" if months == 3 else "annual"
                name += "" if months == 3 else "_fy"
                if name != "premium_fy":
                    add(name, frequency, end, value, "inr_crore", "reported", f"page {page}", report, printed, unit)
    seen = set()
    for months in (3, 0, 6, 12):  # the same ratio on one date can stand in several columns
        for (metric, end, column), found in company.cells.items():
            if metric in RATIOS and column == months:
                for report, (value, printed, unit, page) in found.items():
                    if (metric, end, report) not in seen and 0 <= value < 60:
                        seen.add((metric, end, report))
                        add(
                            RATIOS[metric], "quarterly", end, value, "percent", "reported", f"page {page}", report,
                            printed, unit,
                        )  # fmt: skip

    # Net interest income: two rows of the same column.
    for (metric, end, months), found in company.cells.items():
        if metric == "bank_interest_earned" and months == 3:
            spent = company.cells.get(("bank_interest_expended", end, months), {})
            for report in found.keys() & spent.keys():
                value = found[report][0] - spent[report][0]
                page = found[report][3]
                add(
                    "net_interest_income", "quarterly", end, value, "inr_crore", "derived",
                    f"Interest earned less interest expended, page {page}", report,
                )  # fmt: skip

    # Quarters that only a half-year or a year reveals.
    years = {end.year + (end.month > 3) for _, end, _ in company.cells}
    quarters = {e: company.newest(top, e, 3)[0] for m, e, n in company.cells if m == top and n == 3}
    extra = _worked_out(company, top, years)
    quarters |= {end: value for end, (value, _, _) in extra.items()}
    extra = {end: found for end, found in extra.items() if _steady(quarters, end)}
    for end, (value, report, how) in extra.items():
        add("revenue", "quarterly", end, value, "inr_crore", "derived", how, report)
    known_top = {m[1] for m in company.cells if m[0] == top and m[2] == 3} | set(extra)
    for end, (value, report, how) in _worked_out(company, profit, years).items():
        if end in known_top:
            add("net_profit", "quarterly", end, value, "inr_crore", "derived", how, report)

    # Growth and margin, always from two figures of one filing.
    values = {(r["metric"], r["period_end"], r["report"]): r["value"] for r in rows}
    for (metric, end, report), value in list(values.items()):
        if metric in ("revenue", "net_interest_income", "premium"):
            before = values.get((metric, add_months(end, -12), report))
            if before and before > 0:
                growth = round((value / before - 1) * 100, 2)
                how = "Compared with the same quarter a year earlier in this filing"
                add(f"{metric}_yoy", "quarterly", end, growth, "percent", "derived", how, report)
        gain = values.get(("net_profit", end, report))
        if metric == "revenue" and profile == "industrial" and value > 0 and gain is not None:
            margin = round(gain / value * 100, 2)
            add("net_margin", "quarterly", end, margin, "percent", "derived", "Net profit divided by revenue", report)
    return rows


def store(session: Session, tables: dict[str, list[dict[str, str]]], retrieved_at: datetime | None = None) -> dict:
    """Add what is new. A company that is not on file yet is created from its name and symbol."""
    from .loader import store_observations
    from .sectors import NameIndex

    source = session.get(Source, SOURCE_ID)
    reports = {r["key"]: r for r in tables["reports"]}
    names = {r["symbol"]: r["company_name"] for r in tables["companies"]}
    index = NameIndex(session)
    importer = PackImporter(session, "filings", "parsed")
    added = companies = 0
    problems, entities = [], {}
    for symbol, rows in convert(tables).items():
        if symbol not in names or not rows:
            continue
        entity_id = _entity(session, importer, index, symbol, names[symbol])
        if entity_id is None:
            problems.append(f"{symbol}: more than one company fits {names[symbol]!r}")
            continue
        companies += 1
        entities[symbol] = entity_id
        groups = defaultdict(list)
        for row in rows:
            groups[row.pop("report")].append({**row, "geography": "All India", "entity_id": entity_id})
        for key, group in groups.items():
            report = reports[key]
            published, rule = released(report)
            kind = "Annual report" if report["filing_type"] == "annual_report" else "Results"
            document, _ = ensure_document(
                session,
                source,
                title=f"{names[symbol]}: {kind.lower()} to {date.fromisoformat(report['period_end']):%d %B %Y}",
                url=report["source_url"],
                published=published,
                origin="parsed",
                period_end=date.fromisoformat(report["period_end"]),
                checksum=report["checksum"],
                retrieved_at=retrieved_at,
                **({"release_rule": rule} if rule else {}),
            )
            added += store_observations(session, document, group)
    session.flush()
    return {"observations": added, "companies": companies, "entities": entities, "errors": problems}


def store_statements(session: Session, rows: list[dict[str, str]], entities: dict[str, str]) -> int:
    """Sentences that a company wrote about itself in its annual report, with the page."""
    importer = PackImporter(session, "filings", "parsed")
    empty = dict.fromkeys(["metric", "scope", "target_low", "target_high", "target_period"], "")
    added = 0
    for row in rows:
        if entity_id := entities.get(row["symbol"]):
            added += importer._statements(
                empty
                | dict(
                    entity_id=entity_id,
                    speaker=session.get(Entity, entity_id).name,
                    role=row["report"],
                    quote=row["quote"],
                    said_on=row["said_on"],
                    url=row["url"],
                    locator=f"page {row['page']}",
                )
            )
    session.flush()
    return added


def _entity(session, importer, index, symbol: str, name: str) -> str | None:
    if found := index.symbols.get(symbol):
        return found
    plain = name.partition(" (")[0] if name.endswith(")") else name
    hits = set()
    for text in (name, plain):
        hits = index.exact.get(key_of(text)) or hits
    if len(hits) > 1:
        return None
    entity_id = next(iter(hits), None)
    if entity_id is None:
        entity_id = key_of(plain).replace(" ", "-")
        importer._entities(
            dict.fromkeys(["effective_from", "effective_to", "node_code"], "")
            | dict(
                id=entity_id, name=plain, entity_type="company", ownership="", geography="India", status="active",
                note="Added from its own results filing.",
            )
        )  # fmt: skip
    if not session.scalar(select(Listing.id).where(Listing.entity_id == entity_id, Listing.exchange == "NSE")):
        session.add(
            Listing(entity_id=entity_id, exchange="NSE", symbol=symbol, evidence_url=f"{BASE}/{FILES['companies']}")
        )
    session.flush()
    return entity_id
