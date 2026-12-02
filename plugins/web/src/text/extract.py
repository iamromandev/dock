"""The main content of an HTML page as Markdown (trafilatura), with absolute links and a header line."""

import re
import urllib.parse
from typing import NamedTuple

import lxml.html
import trafilatura

from plugkit.cancel import Failure

MIN_CHARS = 50
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
BIDI = re.compile("[\u202a-\u202e\u2066-\u2069\u200e\u200f]")
SKIPPED = "//noscript | //script | //style | //template"
LINK = re.compile(r"(!?)\[((?:[^\[\]]|\[[^\]]*\])*)\]\(\s*(<[^>]*>|(?:[^()\s]|\([^()\s]*\))*)((?:\s+\"[^\"]*\")?)\s*\)")
LINK_SCHEMES = ("http", "https", "mailto")
IMAGE_SCHEMES = ("http", "https")


class Doc(NamedTuple):
    title: str | None
    author: str | None
    date: str | None
    markdown: str


def clean(text):
    """`text` without control characters, except newline and tab."""
    return CONTROL.sub("", text)


def line(text):
    """One cleaned line of metadata: whitespace collapsed, bidi controls dropped; None if nothing is left."""
    return " ".join(BIDI.sub("", clean(text or "")).split()) or None


def absolute(markdown, url, links, images):
    """Makes every link and image URL absolute against `url`. A link with a scheme other than http, https or mailto
    keeps only its text, an image with another scheme than http(s) is dropped; links=False keeps only the link text and
    images=False drops the images."""

    def repl(m):
        bang, text, href, title = m.groups()
        href = href.strip("<>")
        scheme = urllib.parse.urlsplit(urllib.parse.urljoin(url, href)).scheme.lower()
        if bang:
            if not images or scheme not in IMAGE_SCHEMES:
                return ""
            return f"![{text}]({urllib.parse.urljoin(url, href)}{title})"
        text = LINK.sub(repl, text)
        if not text.strip():
            return ""
        if not links or scheme not in LINK_SCHEMES or not href:
            return text
        return f"[{text}]({urllib.parse.urljoin(url, href)}{title})"

    return LINK.sub(repl, markdown)


def without_scripts(html):
    """The parsed page without its noscript, script, style and template elements (what a reader sees once the page's
    JavaScript has not run is not content); the text itself if it cannot be parsed."""
    try:
        tree = lxml.html.fromstring(html)
        for element in tree.xpath(SKIPPED):
            element.drop_tree()
        return tree
    except Exception:
        return html


def extract(html, url, links, images):
    """The Doc for `html`, a page fetched from `url`. Raises Failure when there is no readable content."""
    html = without_scripts(html)
    try:
        body = trafilatura.extract(html, url=url, output_format="markdown", include_links=links, include_images=images,
                                   include_tables=True, include_comments=False)
        meta = trafilatura.extract_metadata(html, default_url=url) if body else None
    except Exception:
        body = meta = None
    body = absolute(clean(body or ""), url, links, images).strip()
    if len(body) < MIN_CHARS:
        raise Failure(f"web: no readable content found at {url}; the page may need JavaScript")
    title = line(meta.title) if meta else None
    first, _, rest = body.partition("\n")
    heading = re.fullmatch(r"# (.+)", first.strip())
    if heading and (title is None or line(heading.group(1)) == title):
        title = title or line(heading.group(1))
        body = rest.strip()
    return Doc(title, line(meta.author) if meta else None, line(meta.date) if meta else None, body)


def render(doc, url, fallback_title):
    """The file's text: # title, the source line (with author and date when known), then the body."""
    source = f"Source: {line(url)}"
    if doc.author:
        source += f" · Author: {line(doc.author)}"
    if doc.date:
        source += f" · Date: {line(doc.date)}"
    return f"# {line(doc.title or fallback_title)}\n\n{source}\n\n{doc.markdown}\n"
