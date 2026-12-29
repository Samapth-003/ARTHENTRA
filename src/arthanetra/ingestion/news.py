"""Headlines about the larger companies, from the open GDELT news index.

A headline is a pointer, not a fact: it is stored with its site and link, marked "reported" and
"secondary", and never feeds a figure or a forecast. Share tips and price moves are left out.
"""

from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timedelta
from urllib.parse import quote, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..catalogue.service import key_of
from ..models import Event, Membership
from .fetch import Fetcher, FetchError
from .importer import PackImporter

SOURCE_ID = "gdelt-news"
API = "https://api.gdeltproject.org/api/v2/doc/doc"
COLUMNS = ["symbol", "title", "site", "url", "published_on"]
KEEP_DAYS, PER_COMPANY, GROUP, PAUSE = 90, 6, 7, 8.0
BUDGET = 720  # seconds; a busy index must not hold up the figures that were collected before it
# The everyday name, where the registered one is not what headlines use.
SHORT = {
    "ADANIPORTS": "Adani Ports", "APOLLOHOSP": "Apollo Hospitals", "AUBANK": "AU Small Finance Bank",
    "BEL": "Bharat Electronics", "BHARTIARTL": "Airtel", "BHEL": "BHEL", "CROMPTON": "Crompton Greaves",
    "DRREDDY": "Dr Reddy", "ETERNAL": "Zomato", "FEDERALBNK": "Federal Bank", "GAIL": "GAIL",
    "HCLTECH": "HCLTech", "HDFCLIFE": "HDFC Life", "HINDALCO": "Hindalco", "HINDPETRO": "Hindustan Petroleum",
    "INDIGO": "IndiGo", "IOC": "Indian Oil", "IRFC": "IRFC", "LT": "Larsen & Toubro", "M&M": "Mahindra & Mahindra",
    "MARUTI": "Maruti Suzuki", "MAXHEALTH": "Max Healthcare", "MOTHERSON": "Samvardhana Motherson", "NBCC": "NBCC",
    "NYKAA": "Nykaa", "ONGC": "ONGC", "PNB": "Punjab National Bank", "POWERGRID": "Power Grid", "SAIL": "SAIL",
    "SBILIFE": "SBI Life", "SBIN": "State Bank of India", "SUNPHARMA": "Sun Pharma", "TATACONSUM": "Tata Consumer",
    "TCS": "TCS", "TITAN": "Titan Company", "TMPV": "Tata Motors", "ULTRACEMCO": "UltraTech",
}  # fmt: skip
# Names that are everyday words or that belong to other bodies too: their headlines cannot be told apart.
SKIP = {"BSE", "SAIL", "TRENT", "ITC"}
_NOISE = re.compile(
    r"(?i)\b(shares?|stocks?|target price|price target|buy|sell|hold|sensex|nifty|multibagger|dividend stocks?|rally|"
    r"rallies|spikes?|jumps?|surges?|tumbles?|"
    r"trade spotlight|how should you trade|brokerages?|jefferies|goldman|"
    r"upgrades?|downgrades?|intraday|options?|futures|52[- ]week|horoscope|"
    r"arrest(ed)?|murder|suicide|rape|cricket|ipl|coupons?|discount codes?|recharge plans?|live updates)\b"
)
TOPICS = {
    "results": r"results?|q[1-4]|net profit|revenue|ebitda|quarter",
    "deal": r"acquir\w+|merger|stake|joint venture|partners?(hip)?|tie[- ]?up|mou",
    "order": r"orders?|contracts?|wins?|bags?|tender",
    "expansion": r"plants?|capacity|expan\w+|invest\w*|capex|launch\w*|opens?",
    "regulation": r"sebi|rbi|trai|cci|court|tribunal|penalt\w+|fine[ds]?|tax|gst|usfda|fda|approv\w+",
    "people": r"appoint\w*|ceo|cfo|chairman|resign\w*|managing director",
}


# "Union Bank of India" and "Reserve Bank of India" are not news about Bank of India.
_OTHER_BANK = r"(?<!union )(?<!central )(?<!state )(?<!reserve )"
_SMALL = set(
    "a after an and as at by for from has how in into is its of on or over says the to up what why will with".split()
)


def search_name(symbol: str, name: str) -> str:
    return SHORT.get(symbol, name.partition(" (")[0])


def topic(title: str) -> str:
    return next((k for k, words in TOPICS.items() if re.search(rf"(?i)\b({words})\b", title)), "headline")


def _tidy(title: str) -> str:
    """The index puts spaces around punctuation: "2 , 088" and "H - 1B"."""
    title = re.sub(r"(?<=\d) ([,.]) (?=\d)", r"\1", title)
    title = re.sub(r"\s+([,.;:?!%’')])", r"\1", re.sub(r"(?<=\w) - (?=\w)", "-", title))
    return re.sub(r"\s+", " ", title).strip()[:300]


def _term(name: str) -> str:
    """The index refuses a short word in quotation marks, and needs them around several words."""
    return name if name.isalnum() else f'"{name}"'


def read(text: str, names: dict[str, str]) -> list[dict[str, str]]:
    """Articles whose title names exactly one of the companies searched for."""
    rows = []
    if not text.lstrip().startswith("{"):
        raise FetchError(f"the news index said: {text.strip()[:120] or 'nothing'}")
    for item in json.loads(text, strict=False).get("articles", []):
        title, url = _tidy(str(item.get("title", ""))), str(item.get("url", ""))
        about = [s for s, n in names.items() if re.search(rf"{_OTHER_BANK}(?<!\w){re.escape(n)}(?!\w)", title, re.I)]
        if len(about) != 1 or _NOISE.search(title) or urlsplit(url).scheme != "https" or len(title) < 25:
            continue
        try:
            day = datetime.strptime(item["seendate"][:8], "%Y%m%d").date()
        except (KeyError, ValueError):
            continue
        site = str(item.get("domain", "")) or urlsplit(url).netloc
        rows.append({"symbol": about[0], "title": title, "site": site, "url": url, "published_on": day.isoformat()})
    return rows


def fetch(fetcher: Fetcher, companies: list[dict[str, str]], days: int = 7) -> tuple[list[dict[str, str]], list[str]]:
    """Search in small groups. The index allows one request every five seconds and is often busy."""
    names = {c["symbol"]: search_name(c["symbol"], c["company_name"]) for c in companies if c["symbol"] not in SKIP}
    symbols, rows, problems = sorted(names), [], []
    starts = list(range(0, len(symbols), GROUP))
    # Each day begins with another group, so that a short search does not always miss the same companies.
    first = date.today().toordinal() % max(len(starts), 1)
    end = time.monotonic() + BUDGET
    for start in starts[first:] + starts[:first]:
        if time.monotonic() > end:
            problems.append("the time for headlines ran out")
            break
        group = {s: names[s] for s in symbols[start : start + GROUP]}
        query = "(" + " OR ".join(_term(n) for n in group.values()) + ") sourcecountry:IN sourcelang:english"
        url = f"{API}?query={quote(query)}&mode=artlist&format=json&maxrecords=200&timespan={days}d&sort=datedesc"
        fetcher.sleep(PAUSE)
        try:
            rows += read(fetcher.get(url, attempts=3).text, group)
        except (FetchError, json.JSONDecodeError) as exc:
            problems.append(f"{', '.join(group)}: {str(exc)[-120:]}")
    if problems and not rows:
        raise FetchError(f"the news index did not answer: {problems[0]}")
    return rows, problems


def _story(row: dict[str, str]) -> set[str]:
    """The words that tell one story from another."""
    return set(key_of(row["title"].lower().replace("cyber security", "cybersecurity")).split()) - _SMALL


def _same(a: set[str], b: set[str]) -> bool:
    return len(a & b) * 2 >= min(len(a), len(b))


def merge(old: list[dict[str, str]], new: list[dict[str, str]], today: date) -> list[dict[str, str]]:
    """Newest first, one row for each story, a few for each company, nothing older than 90 days."""
    kept: list[dict[str, str]] = []
    stories: dict[str, list[set[str]]] = {}
    for row in sorted([*old, *new], key=lambda r: (r["published_on"], r["title"]), reverse=True):
        words, told = _story(row), stories.setdefault(row["symbol"], [])
        if _NOISE.search(row["title"]) or any(_same(words, other) for other in told):
            continue
        if row["published_on"] < (today - timedelta(days=KEEP_DAYS)).isoformat():
            continue
        if len(told) >= PER_COMPANY:
            continue
        told.append(words)
        kept.append({c: row[c] for c in COLUMNS})
    return sorted(kept, key=lambda r: (r["symbol"], r["published_on"], r["title"]))


def store(session: Session, rows: list[dict[str, str]], by_symbol: dict[str, str]) -> int:
    importer = PackImporter(session, "news", "parsed")
    known = set(session.scalars(select(Event.url)))
    nodes: dict[str, str] = {}
    for entity_id, code in session.execute(
        select(Membership.entity_id, Membership.node_code).order_by(Membership.node_code.desc())
    ):
        if "." in code:
            nodes.setdefault(entity_id, code)
    added = 0
    for row in rows:
        entity_id = by_symbol.get(row["symbol"])
        if entity_id not in nodes or row["url"] in known:
            continue
        known.add(row["url"])
        added += importer._events(
            dict(
                entity_id=entity_id,
                node_code=nodes[entity_id],
                title=row["title"],
                category=topic(row["title"]),
                stage="reported",
                event_date="",
                published_on=row["published_on"],
                url=row["url"],
                source_name=row["site"],
                group_key="",
            )
        )
    session.flush()
    return added
