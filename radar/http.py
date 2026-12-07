"""Shared HTTP client with polite defaults.

- one requests.Session with connection pooling
- per-host pacing (minimum interval between requests to the same host)
- retries with backoff on 429/5xx and connection errors (honours Retry-After, seconds or HTTP-date);
  a 429/503 pushes the host's next slot forward for ALL threads and doubles its interval (cap 5s)
- error messages never carry the query string (it can hold API keys / phone numbers)
- a response-size cap so a runaway download can't exhaust memory
- per-source statistics, so the dashboard can show which sources are healthy
"""
from __future__ import annotations

import email.utils
import logging
import random
import threading
import time
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter

log = logging.getLogger("radar.http")

BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
DEFAULT_TIMEOUT = (10, 45)  # (connect, read) seconds
MAX_BYTES = 60 * 1024 * 1024
RETRY_STATUS = {429, 500, 502, 503, 504}
THROTTLE_STATUS = {429, 503}
MAX_BACKOFF_INTERVAL = 5.0


def safe_url(url: str) -> str:
    """URL without query/fragment, for messages and logs (queries can hold keys or a phone number)."""
    return url.split("?", 1)[0].split("#", 1)[0]


class TooLarge(Exception):
    pass


class HttpError(Exception):
    def __init__(self, url: str, status: int, body: str = ""):
        url = safe_url(url)
        super().__init__(f"HTTP {status} for {url}")
        self.url = url
        self.status = status
        self.body = body


def _retry_after(resp: requests.Response) -> float | None:
    value = resp.headers.get("Retry-After")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - datetime.now(timezone.utc)).total_seconds())


class Http:
    def __init__(
        self,
        user_agent: str | None = None,
        min_interval: float = 0.35,
        max_bytes: int = MAX_BYTES,
        host_intervals: dict[str, float] | None = None,
        host_headers: dict[str, dict[str, str]] | None = None,
    ):
        self.session = requests.Session()
        adapter = HTTPAdapter(pool_connections=64, pool_maxsize=64, max_retries=0)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        self.session.headers.update(
            {
                "User-Agent": user_agent or BROWSER_UA,
                "Accept-Language": "en-US,en;q=0.9",
                "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
            }
        )
        self.min_interval = min_interval
        self.max_bytes = max_bytes
        self.host_intervals = dict(host_intervals or {})
        self.host_headers = dict(host_headers or {})
        self._locks: dict[str, threading.Lock] = {}
        self._last: dict[str, float] = {}
        self._glock = threading.Lock()
        self.stats: Counter = Counter()

    # ------------------------------------------------------------------ pacing
    def _host_lock(self, host: str) -> threading.Lock:
        with self._glock:
            return self._locks.setdefault(host, threading.Lock())

    def _pace(self, host: str) -> None:
        with self._host_lock(host):
            interval = self.host_intervals.get(host, self.min_interval)
            wait = self._last.get(host, 0.0) + interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last[host] = time.monotonic()

    def _throttle(self, host: str, delay: float) -> None:
        """Host said slow down (429/503): every thread waits `delay`, and the host's pace halves."""
        with self._host_lock(host):
            self._last[host] = max(self._last.get(host, 0.0), time.monotonic() + delay)
            cur = self.host_intervals.get(host, self.min_interval)
            self.host_intervals[host] = max(cur, min(cur * 2, MAX_BACKOFF_INTERVAL))

    # ----------------------------------------------------------------- request
    def request(
        self,
        method: str,
        url: str,
        *,
        retries: int = 2,
        timeout=DEFAULT_TIMEOUT,
        headers: dict | None = None,
        **kwargs,
    ) -> requests.Response:
        host = urlparse(url).netloc.lower()
        merged = dict(self.host_headers.get(host, {}))
        if headers:
            merged.update(headers)
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            self._pace(host)
            try:
                resp = self.session.request(
                    method, url, timeout=timeout, headers=merged or None, stream=True, **kwargs
                )
                buf = bytearray()
                for chunk in resp.iter_content(65536):
                    buf.extend(chunk)
                    if len(buf) > self.max_bytes:
                        resp.close()
                        raise TooLarge(safe_url(url))
                resp._content = bytes(buf)  # type: ignore[attr-defined]
                resp._content_consumed = True  # type: ignore[attr-defined]
                self.stats[f"{host}:{resp.status_code}"] += 1
                if resp.status_code in THROTTLE_STATUS:
                    delay = min(_retry_after(resp) or (2**attempt) + random.random(), 30)
                    self._throttle(host, delay)  # the next _pace() (any thread) waits it out
                    if attempt < retries:
                        continue
                elif resp.status_code in RETRY_STATUS and attempt < retries:
                    time.sleep((2**attempt) + random.random())
                    continue
                return resp
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_exc = exc
                self.stats[f"{host}:error"] += 1
                if attempt >= retries:
                    break
                time.sleep((2**attempt) + random.random())
        assert last_exc is not None
        # re-raise the same type, but without the URL's query string (requests embeds the full URL)
        try:
            clean = type(last_exc)(f"{type(last_exc).__name__} for {safe_url(url)}")
        except Exception:  # noqa: BLE001
            clean = requests.ConnectionError(f"{type(last_exc).__name__} for {safe_url(url)}")
        raise clean from None

    def get(self, url: str, **kw) -> requests.Response:
        return self.request("GET", url, **kw)

    def post(self, url: str, **kw) -> requests.Response:
        return self.request("POST", url, **kw)

    def get_json(self, url: str, **kw):
        resp = self.get(url, **kw)
        if resp.status_code != 200:
            raise HttpError(url, resp.status_code, resp.text[:300])
        return resp.json()

    def post_json(self, url: str, **kw):
        resp = self.post(url, **kw)
        if resp.status_code not in (200, 201):
            raise HttpError(url, resp.status_code, resp.text[:300])
        return resp.json()

    def get_text(self, url: str, **kw) -> str:
        resp = self.get(url, **kw)
        if resp.status_code != 200:
            raise HttpError(url, resp.status_code, resp.text[:300])
        resp.encoding = resp.encoding or "utf-8"
        return resp.text
