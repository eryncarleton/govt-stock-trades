"""Polite HTTP session shared by all scrapers: browser-like UA, retries, rate limit."""
from __future__ import annotations

import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36 govt-stock-trades/0.1 (personal research)"
)

_last_request = 0.0
MIN_INTERVAL = 1.0  # seconds between requests; be kind to small government servers


def session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT})
    retry = Retry(total=4, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504))
    s.mount("https://", HTTPAdapter(max_retries=retry))
    return s


def get(s: requests.Session, url: str, **kw) -> requests.Response:
    global _last_request
    wait = MIN_INTERVAL - (time.monotonic() - _last_request)
    if wait > 0:
        time.sleep(wait)
    r = s.get(url, timeout=60, **kw)
    _last_request = time.monotonic()
    r.raise_for_status()
    return r
