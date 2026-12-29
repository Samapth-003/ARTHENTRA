"""Add new releases to the bundled lists in ``data/extracted``.

The daily job on GitHub runs this and commits what changed, so that the public site and every
fresh copy start with the newest data. A local installation can also use ``refresh``, which
writes to its own database instead.
"""

from __future__ import annotations

import csv
import re
from datetime import date
from pathlib import Path

from ..settings import get_settings
from . import filings, news, ports, trai, trai_finance
from .fetch import Fetcher
from .importer import read_csv_text


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _write(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _append(path: Path, rows: list[dict]) -> None:
    if rows:
        old = _read(path)
        _write(path, old + [{k: row[k] for k in old[0]} for row in rows])


def _known(path: Path) -> set[str]:
    return {r["url"] for r in _read(path)}


def _file(item, checksum: str, today: date) -> dict:
    return dict(
        url=item.url,
        title=item.title,
        period_end=item.period_end,
        published_on=item.published,
        published=item.published,
        sha256=checksum,
        checksum=checksum,
        retrieved_on=today,
    )


def collect_trai(folder: Path, fetcher: Fetcher, today: date) -> int:
    found = trai.parse_listing(fetcher.get(trai.LISTING_URL).text)
    if not found:
        raise ValueError("the publication directory no longer matches the parser")
    newest = sorted(found, key=lambda p: p.period_end)[-3:]
    known, added = _known(folder / "trai_documents.csv"), 0
    for item in (p for p in newest if p.url not in known):
        file = fetcher.get(item.url)
        result = trai.extract(file.path, item.period_end)
        if not result.cells:
            raise ValueError(f"no figures could be read from {item.url}")
        cells = [{**vars(c), "url": item.url, "label": c.operator} for c in result.cells]
        _append(folder / "trai_cells.csv", cells)
        _append(folder / "trai_documents.csv", [_file(item, file.checksum, today)])
        problems = [dict(url=item.url, title=item.title, problem=p) for p in result.problems]
        _append(folder / "extraction_review.csv", problems)
        added += len(cells)
    return added


def collect_agr(folder: Path, fetcher: Fetcher, today: date) -> int:
    found = trai.parse_listing(fetcher.get(trai_finance.LISTING_URL).text)
    found = sorted((p for p in found if "yearly" not in p.title.lower()), key=lambda p: p.period_end)[-2:]
    if not found:
        raise ValueError("the list of performance reports no longer matches the parser")
    known, added = _known(folder / "trai_agr_documents.csv"), 0
    for item in (p for p in found if p.url not in known):
        file = fetcher.get(item.url)
        table = trai_finance.extract(file.path, item.period_end)
        if not table.cells:
            raise ValueError(f"{item.url}: {'; '.join(table.problems)}")
        _append(folder / "trai_agr_cells.csv", [{**vars(c), "url": item.url} for c in table.cells])
        _append(folder / "trai_agr_documents.csv", [_file(item, file.checksum, today)])
        added += len(table.cells)
    return added


def collect_ports(folder: Path, fetcher: Fetcher, today: date) -> int:
    from .refresh import parse_ports_listing, pdf_created_on, port_report_link

    entries = []
    for title, address in parse_ports_listing(fetcher.get(ports.LISTING_URL).text):
        if period := ports.period_from_title(title):
            entries.append((period, title, address))
    if not entries:
        raise ValueError("the ministry listing no longer matches the parser")
    known, added = _known(folder / "ports_documents.csv"), 0
    for period, title, address in sorted(entries)[-3:]:
        link = port_report_link(fetcher.get(address).text)
        if link is None or link in known:
            continue
        file = fetcher.get(link)
        result = ports.extract(file.path, period)
        if not result.rows:
            raise ValueError(f"no figures could be read from {link}")
        _append(folder / "ports_cells.csv", [{**vars(r), "url": link, "label": r.port} for r in result.rows])
        document = dict(
            url=link,
            title=title,
            period_end=period,
            file_created_on=pdf_created_on(file.content) or "",
            sha256=file.checksum,
            retrieved_on=today,
        )
        _append(folder / "ports_documents.csv", [document])
        _append(folder / "extraction_review.csv", [dict(url=link, title=title, problem=p) for p in result.problems])
        added += len(result.rows)
    return added


def collect_filings(folder: Path, fetcher: Fetcher, today: date) -> int:
    tables = {}
    for name, path in filings.FILES.items():
        tables[name] = filings.trim(name, read_csv_text(fetcher.get(f"{filings.BASE}/{path}").text))
        if len(tables[name]) < len(_read(folder / f"filings/{name}.csv")) * 0.9:
            raise ValueError(f"{path} is much shorter than the copy on file, so the copy stays")
    if not filings.convert(tables):
        raise ValueError("no results could be read from the lists")
    before = len(_read(folder / "filings/figures.csv"))
    for name, rows in tables.items():
        _write(folder / f"filings/{name}.csv", rows)
    return len(tables["figures"]) - before


def collect_news(folder: Path, fetcher: Fetcher, today: date) -> int:
    old = _read(folder / "news.csv")
    rows, problems = news.fetch(fetcher, _read(folder / "filings/companies.csv"), days=4)
    if problems:
        print(f"Headlines: {len(problems)} searches failed, for example {problems[0]}")
    kept = news.merge(old, rows, today)
    if kept:
        _write(folder / "news.csv", kept)
    return len({r["url"] for r in kept} - {r["url"] for r in old})


SOURCES = {
    "trai-tsd": collect_trai,
    "trai-performance": collect_agr,
    "shipmin-major": collect_ports,
    filings.SOURCE_ID: collect_filings,
    news.SOURCE_ID: collect_news,
}


def collect(today: date, fetcher: Fetcher | None = None, folder: Path | None = None, only=None) -> dict[str, str]:
    """What each source added, or why it failed. One failure never stops the others."""
    folder = folder or get_settings().data_dir / "extracted"
    fetcher = fetcher or Fetcher()
    out = {}
    for name, job in SOURCES.items():
        if only and name not in only:
            continue
        saved = {p: p.read_bytes() for p in folder.rglob("*.csv")}
        try:
            out[name] = f"{job(folder, fetcher, today)} added"
        except Exception as exc:  # noqa: BLE001  isolation between sources is the point
            for path, content in saved.items():  # never leave half a release behind
                if path.read_bytes() != content:
                    path.write_bytes(content)
            reason = re.sub(r"\s+", " ", f"{type(exc).__name__}: {exc}")
            out[name] = f"failed: {reason[:300]}"
    return out
