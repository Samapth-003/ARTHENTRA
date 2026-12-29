"""Polite downloads from an allowlist of official hosts."""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import httpx

from ..settings import get_settings

ALLOWED_HOSTS = {
    "www.trai.gov.in",
    "trai.gov.in",
    "shipmin.gov.in",
    "rbi.org.in",
    "www.rbi.org.in",
    "nsearchives.nseindia.com",
    "niftyindices.com",
    "www.niftyindices.com",
    "api.gdeltproject.org",  # an open index of news headlines, see news.py
    "raw.githubusercontent.com",  # only the results lists of the sister application, see filings.py
}
RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_BYTES = 60 * 1024 * 1024


class FetchError(RuntimeError):
    pass


@dataclass(frozen=True)
class Fetched:
    url: str
    content: bytes
    checksum: str
    path: Path

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")


def _check(url: str) -> None:
    parts = urlparse(url)
    if parts.scheme != "https" or parts.hostname not in ALLOWED_HOSTS or parts.port not in {None, 443}:
        raise FetchError(f"address is not on the allowlist: {url}")


class Fetcher:
    def __init__(self, client: httpx.Client | None = None, sleep=time.sleep):
        self.settings = get_settings()
        self.client = client or httpx.Client(
            timeout=90, follow_redirects=False, headers={"User-Agent": self.settings.user_agent}
        )
        self.sleep = sleep
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def _wait(self, host: str) -> None:
        with self._lock:
            pause = self._last.get(host, 0) + self.settings.request_gap_seconds - time.monotonic()
            self._last[host] = time.monotonic() + max(pause, 0)
        if pause > 0:
            self.sleep(pause)

    def get(self, url: str, attempts: int = 4) -> Fetched:
        """Every redirect target is checked too, so a source cannot point us elsewhere."""
        error = "no attempt made"
        for attempt in range(attempts):
            try:
                content = self._once(url)
            except httpx.ProxyError as exc:
                raise FetchError(f"{url}: the network does not allow this host") from exc
            except httpx.TransportError as exc:
                error = type(exc).__name__
            except _Retry as exc:
                error = str(exc)
            else:
                digest = hashlib.sha256(content).hexdigest()
                suffix = Path(urlparse(url).path).suffix.lower()
                path = self.settings.raw_dir / f"{digest}{suffix if suffix in {'.pdf', '.csv', '.xlsx'} else '.html'}"
                if not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(content)
                return Fetched(url, content, digest, path)
            if attempt + 1 < attempts:
                self.sleep(2 ** (attempt + 1))
        raise FetchError(f"{url}: {error} after {attempts} attempts")

    def _once(self, url: str) -> bytes:
        for _ in range(6):
            _check(url)
            self._wait(urlparse(url).hostname)
            with self.client.stream("GET", url) as response:
                if response.is_redirect:
                    url = str(response.next_request.url)
                    continue
                if response.status_code in RETRY_STATUS:
                    raise _Retry(f"HTTP {response.status_code}")
                if response.status_code != 200:
                    raise FetchError(f"{url}: HTTP {response.status_code}")
                chunks, size = [], 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise FetchError(f"{url}: larger than {MAX_BYTES // 1024 // 1024} MB")
                    chunks.append(chunk)
                return b"".join(chunks)
        raise FetchError(f"{url}: too many redirects")


class _Retry(RuntimeError):
    pass
