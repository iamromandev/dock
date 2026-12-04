"""The Markdown file: title, period, the model's body and a Sources list written from the search data."""

import re
import unicodedata
import urllib.parse
from datetime import timedelta

MAX_SLUG = 60
RANGE_DASH = "\u2013"  # en dash, spelled out so it is not mistaken for a hyphen


def slug(topic):
    """Lower-case ASCII words joined with -, at most 60 characters; empty when nothing is left."""
    ascii_text = unicodedata.normalize("NFKD", topic).encode("ascii", "ignore").decode().lower()
    return "-".join(re.findall(r"[a-z0-9]+", ascii_text))[:MAX_SLUG].strip("-")


def default_name(topic, now):
    s = slug(topic)
    return f"news-{s + '-' if s else ''}{now:%Y%m%d}.md"


def escape(text):
    """`text` with the Markdown and HTML special characters backslash-escaped."""
    return re.sub(r"([\\\[\]()<>*_`!|#])", r"\\\1", text)


def target(url):
    """The link target: whitespace and angle brackets percent-encoded, wrapped in <>."""
    return "<" + re.sub(r"[\s<>]", lambda m: urllib.parse.quote(m.group()), url) + ">"


def render(topic, items, body, since_h, now):
    start = now - timedelta(hours=since_h)
    head = f"# News: {escape(topic)}\n_{start:%Y-%m-%d %H:%M} {RANGE_DASH} {now:%Y-%m-%d %H:%M} UTC, {len(items)} stories_\n\n"
    sources = "\n".join(f"{n}. [{escape(i.title)}]({target(i.url)}) — {escape(i.domain)}, {i.published:%Y-%m-%d}"
                        for n, i in enumerate(items, 1))
    return f"{head}{body}\n\n## Sources\n{sources}\n"
