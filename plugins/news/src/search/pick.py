"""Which found items are kept: http(s) links, dated inside the window, no duplicates, newest first."""

import re
import urllib.parse
from dataclasses import replace
from datetime import timedelta

MAX_CONTENT = 500
UNSAFE = re.compile(r'[\s\x00-\x1f\x7f-\x9f<>"`]')  # would break out of a Markdown link
SLACK = timedelta(hours=1)  # clocks differ a little


def clean(value, limit=None):
    value = "".join(c for c in " ".join(value.split()) if c.isprintable())
    return value[:limit].strip() if limit else value.strip()


def normal_url(url):
    """The URL without fragment, utm_* parameters and trailing slash, host in lower case."""
    p = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True) if not k.lower().startswith("utm_")]
    return urllib.parse.urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"),
                                    urllib.parse.urlencode(query), ""))


def web(url):
    if UNSAFE.search(url):
        return False
    try:
        p = urllib.parse.urlsplit(url)
        return p.scheme in ("http", "https") and bool(p.hostname)
    except ValueError:
        return False


def undated(items):
    """How many items have no date."""
    return sum(i.published is None for i in items)


def pick(items, now, since_h, max_n):
    start, end = now - timedelta(hours=since_h), now + SLACK
    dated = [i for i in items if web(i.url) and i.published is not None and start <= i.published <= end]
    dated.sort(key=lambda i: i.published, reverse=True)
    seen_urls, seen_titles, kept = set(), set(), []
    for i in dated:
        title = clean(i.title)
        if not title:
            continue
        key_url, key_title = normal_url(i.url), title.casefold()
        if key_url in seen_urls or key_title in seen_titles:
            continue
        seen_urls.add(key_url)
        seen_titles.add(key_title)
        kept.append(replace(i, title=title, content=clean(i.content, MAX_CONTENT)))
    return kept[:max_n]
