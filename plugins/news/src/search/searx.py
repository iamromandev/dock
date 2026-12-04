"""The SearXNG client: one news search, with every failure told in a message the user can act on."""

import http.client
import json
import os
import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import UTC, datetime

URL_VAR = "DOCK_NEWS_SEARX_URL"
DEFAULT_URL = "http://host.docker.internal:7866"
TIMEOUT = 20  # seconds, for connecting and for each read
MAX_BYTES = 5 * 1024 * 1024
DATE_ONLY = re.compile(r"\d{4}-\d{2}-\d{2}")


class SearchError(Exception):
    """The search failed; the message is for the user."""


@dataclass
class Item:
    title: str
    url: str
    content: str
    published: datetime | None
    domain: str


@dataclass
class Result:
    items: list[Item] = field(default_factory=list)
    unresponsive: list[str] = field(default_factory=list)


def base_url():
    """The SearXNG address from DOCK_NEWS_SEARX_URL or the default. Raises SearchError when it is not http(s)."""
    url = (os.environ.get(URL_VAR) or DEFAULT_URL).rstrip("/")
    try:
        p = urllib.parse.urlsplit(url)
        ok = p.scheme in ("http", "https") and bool(p.hostname) and (p.port or 1) > 0
    except ValueError:
        ok = False
    if not ok:
        raise SearchError(f"{URL_VAR} is not a valid http(s) URL: {url}")
    return url


def parse_date(value):
    """An aware UTC datetime from an ISO date or date-time, or None. No zone means UTC (the server runs with
    TZ=UTC); a date without a time means noon UTC."""
    if not isinstance(value, str):
        return None
    try:
        value = value.strip()
        when = datetime.fromisoformat(value)
        if DATE_ONLY.fullmatch(value):
            when = when.replace(hour=12)
        return when.replace(tzinfo=UTC) if when.tzinfo is None else when.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def text(value):
    return value if isinstance(value, str) else ""


def parse_item(raw):
    url = text(raw.get("url"))
    return Item(text(raw.get("title")), url, text(raw.get("content")), parse_date(raw.get("publishedDate")),
                (urllib.parse.urlsplit(url).hostname or "").lower())


def parse(data):
    try:
        doc = json.loads(data)
        results, engines = doc.get("results", []), doc.get("unresponsive_engines", [])
        if not isinstance(results, list) or not isinstance(engines, list):
            raise TypeError
        items = [parse_item(r) for r in results if isinstance(r, dict)]
        names = [str(e[0]) for e in engines if isinstance(e, list) and e]
    except (ValueError, TypeError, AttributeError, RecursionError):
        raise SearchError("the news server sent an answer that is not valid search JSON") from None
    return Result(items, names)


def search(base, topic, since_h):
    """The news results for `topic` of the last `since_h` hours. Raises SearchError."""
    query = urllib.parse.urlencode({"q": topic, "categories": "news", "format": "json",
                                    "time_range": "day" if since_h <= 24 else "week"})
    parts = urllib.parse.urlsplit(base)
    conn = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=TIMEOUT)
    try:
        conn.request("GET", f"{parts.path.rstrip('/')}/search?{query}", headers={"Accept": "application/json"})
        resp = conn.getresponse()
        data = resp.read(MAX_BYTES + 1)
        status = resp.status
    except TimeoutError:
        raise SearchError(f"the news server at {base} timed out after {TIMEOUT:g} s") from None
    except ConnectionError, http.client.HTTPException:
        raise SearchError(f"cannot reach the news server at {base}: the news server is not running") from None
    except OSError as e:
        raise SearchError(f"cannot reach the news server at {base}: {e.strerror or type(e).__name__}; "
                          "the news server is not running") from None
    finally:
        conn.close()
    if status != 200:
        raise SearchError(f"the news server at {base} answered HTTP {status}")
    if len(data) > MAX_BYTES:
        raise SearchError("the news server's answer is too large")
    return parse(data)
