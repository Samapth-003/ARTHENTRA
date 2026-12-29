"""Find and load new official releases. One source failing never stops the others."""

from __future__ import annotations

import html
import io
import re
from datetime import date, datetime
from urllib.parse import urljoin

import pdfplumber
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import audit, utcnow
from ..forecasting.service import evaluate, forecast_measures, save_issued, score_issued, study
from ..models import Document, IndustryNode, Listing, Source
from . import exchange, filings, news, ports, trai, trai_finance
from .fetch import Fetcher
from .importer import read_csv_text
from .loader import ensure_registered_sources, queue_review, refresh_known_from, store_agr, store_ports, store_trai
from .sectors import place_companies


def _known(session: Session, source_id: str) -> set[str]:
    return set(session.scalars(select(Document.url).where(Document.source_id == source_id)))


def refresh_trai(session: Session, fetcher: Fetcher, limit: int = 3) -> dict:
    """Load releases not seen yet, and re-check the newest one for a silent replacement."""
    found = trai.parse_listing(fetcher.get(trai.LISTING_URL).text)
    if not found:
        raise ValueError("the publication directory no longer matches the parser")
    found.sort(key=lambda p: p.period_end, reverse=True)
    known = _known(session, "trai-tsd")
    todo = [p for p in found if p.url not in known][:limit]
    if found[0] not in todo:
        todo.append(found[0])
    added = 0
    for item in sorted(todo, key=lambda p: p.period_end):
        file = fetcher.get(item.url)
        if session.scalar(select(Document.id).where(Document.url == item.url, Document.checksum == file.checksum)):
            continue
        result = trai.extract(file.path, item.period_end)
        added += store_trai(
            session,
            url=item.url,
            title=item.title,
            period_end=item.period_end,
            published=item.published,
            checksum=file.checksum,
            problems=result.problems,
            cells=[
                dict(
                    metric=c.metric,
                    operator=c.operator,
                    area=c.area,
                    raw=c.raw,
                    page=c.page,
                    period_end=c.period_end,
                    value=c.value,
                )
                for c in result.cells
            ],
        )
    return {
        "listed": len(found),
        "checked": len(todo),
        "observations_added": added,
        "newest_period": str(found[0].period_end),
    }


def refresh_agr(session: Session, fetcher: Fetcher, limit: int = 2) -> dict:
    listed = [
        p for p in trai.parse_listing(fetcher.get(trai_finance.LISTING_URL).text) if "yearly" not in p.title.lower()
    ]
    if not listed:
        raise ValueError("the list of performance reports no longer matches the parser")
    known = _known(session, "trai-performance")
    added = 0
    for item in sorted(listed, key=lambda p: p.period_end, reverse=True)[:limit]:
        if item.url in known:
            continue
        file = fetcher.get(item.url)
        table = trai_finance.extract(file.path, item.period_end)
        for problem in table.problems:
            queue_review(session, "trai-performance", item.title, problem)
        if table.cells:
            added += store_agr(
                session,
                url=item.url,
                title=item.title,
                period_end=item.period_end,
                published=item.published,
                checksum=file.checksum,
                cells=[(c.entity_id, c.period_end, c.value, c.raw, c.page) for c in table.cells],
            )
    return {"listed": len(listed), "observations_added": added, "newest_period": str(max(p.period_end for p in listed))}


def refresh_filings(session: Session, fetcher: Fetcher, limit: int = 0) -> dict:
    """New results that the sister application has read since this copy was made."""
    tables = {}
    for name, path in filings.FILES.items():
        rows = read_csv_text(fetcher.get(f"{filings.BASE}/{path}").text)
        if not rows:
            raise ValueError(f"{path} is empty")
        tables[name] = filings.trim(name, rows)
    result = filings.store(session, tables)
    if result["observations"]:
        place_companies(session)
    return {
        "listed": len(tables["reports"]),
        "observations_added": result["observations"],
        "newest_period": max(r["period_end"] for r in tables["reports"]),
        "problems": result["errors"],
    }


def refresh_news(session: Session, fetcher: Fetcher, limit: int = 0) -> dict:
    """Headlines of the past week about the companies whose results we follow."""
    companies = read_csv_text(fetcher.get(f"{filings.BASE}/{filings.FILES['companies']}").text)
    symbols = dict(session.execute(select(Listing.symbol, Listing.entity_id).where(Listing.exchange == "NSE")).all())
    rows, problems = news.fetch(fetcher, companies)
    rows = news.merge([], rows, utcnow().date())
    return {"listed": len(rows), "observations_added": news.store(session, rows, symbols), "problems": problems}


def parse_ports_listing(page: str) -> list[tuple[str, str]]:
    """(title, page address) for major-port cargo reports in English."""
    out = {}
    for path, inner in re.findall(r'<a[^>]*href="(/en/content/[^"]+)"[^>]*>(.*?)</a>', page, re.S):
        title = re.sub(r"\s+", " ", html.unescape(re.sub("<[^>]+>", " ", inner))).strip()
        if re.search("cargo|traffic", title, re.I) and not re.search(
            "hindi|non[- ]?major|read more", title + path, re.I
        ):
            out[urljoin("https://shipmin.gov.in", path)] = title
    return [(t, u) for u, t in out.items()]


def pdf_created_on(content: bytes) -> date | None:
    with pdfplumber.open(io.BytesIO(content)) as pdf:
        stamp = re.search(r"(\d{8})", str(pdf.metadata.get("CreationDate", "")))
    try:
        return datetime.strptime(stamp.group(1), "%Y%m%d").date() if stamp else None
    except ValueError:
        return None


def port_report_link(page: str) -> str | None:
    """The report on major ports among the files of one release."""
    for link in re.findall(r'href="([^"]+\.pdf)"', page):
        name = link.lower()
        if re.search("cargo|port", name.split("/")[-1]) and "non-major" not in name and "captive" not in name:
            return urljoin("https://shipmin.gov.in/", link)
    return None


def refresh_ports(session: Session, fetcher: Fetcher, limit: int = 3) -> dict:
    entries = []
    for title, address in parse_ports_listing(fetcher.get(ports.LISTING_URL).text):
        period = ports.period_from_title(title)
        if period:
            entries.append((period, title, address))
    if not entries:
        raise ValueError("the ministry listing no longer matches the parser")
    known = _known(session, "shipmin-major")
    added = 0
    for period, title, address in sorted(entries, reverse=True)[:limit]:
        link = port_report_link(fetcher.get(address).text)
        if link is None or link in known:
            continue
        file = fetcher.get(link)
        result = ports.extract(file.path, period)
        added += store_ports(
            session,
            url=link,
            title=title,
            period_end=period,
            created=pdf_created_on(file.content),
            checksum=file.checksum,
            problems=result.problems,
            rows=[
                dict(port=r.port, kind=r.kind, period_end=r.period_end, tonnes=r.tonnes, raw=r.raw, page=r.page)
                for r in result.rows
            ],
        )
    return {"listed": len(entries), "observations_added": added, "newest_period": str(max(entries)[0])}


def refresh_exchange(session: Session, fetcher: Fetcher, limit: int = 0) -> dict:
    """NSE's public issuer files. BSE offers no open file, so its list is an upload."""
    out = {}
    for name, url in exchange.NSE_FILES.items():
        report = exchange.import_listing(session, fetcher.get(url).text, "NSE", url, board=name)
        out[name] = report
    out["industries"] = exchange.import_industries(
        session, fetcher.get(exchange.NSE_INDUSTRY_FILE).text, "NSE", exchange.NSE_INDUSTRY_FILE
    )
    return out


# NSE's terms forbid automated collection without permission, so this runs only when it is asked for by name.
ON_REQUEST = {"nse-issuers"}
ADAPTERS = {
    "trai-tsd": refresh_trai,
    "trai-performance": refresh_agr,
    "shipmin-major": refresh_ports,
    filings.SOURCE_ID: refresh_filings,
    news.SOURCE_ID: refresh_news,
    "nse-issuers": refresh_exchange,
}


def refresh(session: Session, only: list[str] | None = None, fetcher: Fetcher | None = None) -> dict:
    ensure_registered_sources(session)
    fetcher = fetcher or Fetcher()
    results = {}
    for source_id, adapter in ADAPTERS.items():
        if source_id not in only if only else source_id in ON_REQUEST:
            continue
        source = session.get(Source, source_id)
        if not source.enabled:
            results[source_id] = {"status": "disabled"}
            continue
        source.last_attempt_at = utcnow()
        try:
            with session.begin_nested():
                results[source_id] = {"status": "ok", **adapter(session, fetcher)}
            source.last_success_at, source.last_error = utcnow(), None
        except Exception as exc:  # noqa: BLE001  isolation between sources is the point
            source.last_error = f"{type(exc).__name__}: {exc}"[:500]
            results[source_id] = {"status": "failed", "error": source.last_error}
    if "nse-issuers" in results:
        place_companies(session)
    refresh_known_from(session)
    results["forecasts_scored"] = score_issued(session)
    results["forecasts_issued"] = issue_all(session)
    audit(session, "refresh", "refresh", ",".join(only or ADAPTERS), results=results)
    return results


def issue_all(session: Session, fresh: bool = False) -> int:
    """Store a forecast for every group that can support one. ``fresh`` skips the saved studies."""
    issued = 0
    for code in session.scalars(select(IndustryNode.code).where(IndustryNode.scheme == "research")).all():
        for metric in forecast_measures(session, code):
            result = (evaluate if fresh else study)(session, code, metric=metric)
            if result["status"] == "ok":
                issued += save_issued(session, result)
    return issued
