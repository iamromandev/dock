"""Extraction on hand-made pages shaped like real ones: the article must survive, the page furniture must not."""

import socket
import time
from pathlib import Path

import pytest
from commands.run import bounded
from files import output
from plugkit.cancel import Call, Failure
from text.decode import decode
from text.extract import absolute, clean, extract, line, render

FIXTURES = Path(__file__).parent / "fixtures"
URL = "https://example.com/dir/page.html"


def load(name):
    return (FIXTURES / f"{name}.html").read_text()


# (fixture, sentences that must be in the Markdown, sentences that must not, (title, author, date))
CASES = {
    "blog": (["Cherry tomatoes and dwarf bush types cope well", "A pot of at least twelve litres", "Pinch out side shoots on vine types",
              "## Pick the right container"],
             ["We use cookies", "Popular posts", "Subscribe to get one gardening tip", "Copyright 2025", "My plants never flower",
              "Visit our shop", "Privacy policy"],
             ("Growing Tomatoes on a Balcony", "Mara Lindqvist", "2025-05-14")),
    "news": (["voted late on Tuesday to build a new tram line", "310 million euros", "| Excavation | 2026 |", "> This is the biggest investment"],
             ["Your privacy matters", "Most read", "Advertisement", "Contact the newsroom", "Related stories", "Weather: 14C"],
             ("City Council Approves New Tram Line", "Jonas Berg", "2025-09-02")),
    "docs": (["reads its settings from a file named `widget.toml`", "| `port` | 8080 |", 'theme = "dark"', "no hot reload for configuration"],
             ["This site uses cookies", "Search the docs", "Previous: Installation", "On this page", "Documentation built with Widget Docs"],
             ("Configuration", None, "2025-03-01")),
}


# bug caught: the extractor keeps navigation, banners or comments, or drops part of the article
@pytest.mark.parametrize("name", CASES)
def test_the_article_is_kept_and_the_furniture_is_not(name):
    present, absent, _ = CASES[name]
    doc = extract(load(name), URL, True, True)
    for sentence in present:
        assert sentence in doc.markdown, sentence
    for sentence in absent:
        assert sentence not in doc.markdown, sentence


@pytest.mark.parametrize("name", CASES)
def test_metadata_comes_from_the_page(name):
    doc = extract(load(name), URL, True, True)
    assert (doc.title, doc.author, doc.date) == CASES[name][2]


# bug caught: the flags are ignored, or a test that passes because the page has no links or images at all
def test_links_and_images_are_kept_by_default_and_dropped_by_the_flags():
    full = extract(load("blog"), URL, True, True).markdown
    assert "[complete guide to potting soil](https://example.com/posts/soil-guide)" in full
    assert "![Tomato plants in terracotta pots on a balcony](https://example.com/img/balcony-tomatoes.jpg)" in full
    no_links = extract(load("blog"), URL, False, True).markdown
    assert "[complete guide" not in no_links and "complete guide to potting soil" in no_links
    assert "![Tomato plants" in no_links  # an image stays an image when only links are dropped
    no_images = extract(load("blog"), URL, True, False).markdown
    assert "![" not in no_images and "balcony-tomatoes.jpg" not in no_images
    assert "[complete guide to potting soil](" in no_images
    neither = extract(load("blog"), URL, False, False).markdown
    assert "](http" not in neither and "![" not in neither


def test_header_line_and_body_layout():
    doc = extract(load("blog"), URL, True, True)
    text = render(doc, "https://example.com/final", "fallback")
    head, _, body = text.partition("\n\n")
    assert head == "# Growing Tomatoes on a Balcony"
    source, _, body = body.partition("\n\n")
    assert source == "Source: https://example.com/final · Author: Mara Lindqvist · Date: 2025-05-14"
    assert body.startswith("Anyone with a sunny balcony")  # the page's own h1 is not repeated
    assert "## Pick the right container" in body


def test_header_omits_missing_author_and_date_and_uses_the_fallback_title():
    text = render(extract(load("docs"), URL, True, True)._replace(title=None, date=None), "https://e.com/x", "e.com")
    assert text.startswith("# e.com\n\nSource: https://e.com/x\n\n")


# bug caught: relative links stay relative (useless in a saved file), or a javascript: link is saved as a link
def test_relative_links_and_images_become_absolute():
    md = "[a](../up.html) [b](/root) [c](//cdn.example/x) [d](sub/p?q=1#f) ![i](img/p.png \"t\") [e](https://other.org/z)"
    out = absolute(md, "https://example.com/dir/page.html", True, True)
    assert out == ("[a](https://example.com/up.html) [b](https://example.com/root) [c](https://cdn.example/x) "
                   "[d](https://example.com/dir/sub/p?q=1#f) ![i](https://example.com/dir/img/p.png \"t\") [e](https://other.org/z)")


def test_links_with_other_schemes_keep_only_their_text():
    out = absolute("[click](javascript:alert(1)) [mail](mailto:a@b.org) ![x](data:image/png;base64,AA) ok", URL, True, True)
    assert out == "click [mail](mailto:a@b.org)  ok"


# bug caught: a right-to-left override in a title flips the header line in a terminal
def test_control_characters_are_stripped_except_newline_and_tab_and_bidi_from_header_lines():
    assert clean("a\x07b\tc\nd\x1be\x9ff\x00\r") == "ab\tc\ndef"
    assert line("a\u202eb\u2066c\u200fd\u200e e\u2069") == "abcd e"
    doc = extract(load("docs"), URL, True, True)._replace(title="T\u202eitle", author="A\u2067u", date="2025\u200f")
    assert render(doc, "https://e.com/x\u202e", "e").startswith("# Title\n\nSource: https://e.com/x · Author: Au · Date: 2025\n")


NOSCRIPT = ("We're sorry but this app doesn't work properly without JavaScript enabled. Please enable it to continue.")
NOSCRIPT_SHELL = (f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>App</title></head><body><noscript>{NOSCRIPT}</noscript>'
                  '<div id="root"></div><script>window.x = "a long script body that is not text for the reader at all";</script>'
                  "</body></html>")
SHORT = "<html><body><article><p>Only a few words here.</p></article></body></html>"


# bug caught: a JavaScript-only page is saved as an empty or near-empty file (also when its noscript text is long)
def test_javascript_shells_and_tiny_pages_have_no_readable_content():
    assert len(NOSCRIPT) > 50
    for html in (load("shell"), NOSCRIPT_SHELL, SHORT):
        with pytest.raises(Failure, match=rf"web: no readable content found at {URL}; the page may need JavaScript"):
            extract(html, URL, True, True)


# bug caught: trafilatura fetches a link or canonical URL of the page itself (a request the address check never saw)
def test_extraction_makes_no_network_request():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    srv.settimeout(0.5)
    base = f"http://127.0.0.1:{srv.getsockname()[1]}"
    html = (f'<html><head><title>T</title><link rel="canonical" href="{base}/c"></head><body><article><h1>T</h1>'
            f'<p>{"A paragraph of real text about gardens and tomatoes. " * 4}<a href="{base}/l">a link</a></p>'
            f'<img src="{base}/i.png"></article></body></html>')
    try:
        doc = extract(html, base + "/page", True, True)
        with pytest.raises(OSError):  # nobody connected
            srv.accept()
    finally:
        srv.close()
    assert "A paragraph of real text" in doc.markdown


# bug caught: a stuck extraction holds the plugin for good
def test_a_slow_extraction_is_cut_at_its_deadline():
    started = time.monotonic()
    with pytest.raises(Failure, match=r"web: extracting took longer than 0\.3 s"):
        bounded(0.3, time.sleep, 5)
    assert time.monotonic() - started < 2
    assert bounded(1, str.upper, "ok") == "OK"
    with pytest.raises(ZeroDivisionError):
        bounded(1, lambda: 1 / 0)


# NFR3 asks for 2 s on a quiet machine; the bound is 5 s so a loaded CI machine does not make it flaky
def test_a_one_megabyte_page_is_processed_in_a_few_seconds(tmp_path):
    head, _, rest = load("blog").partition("<article class=\"post\">")
    article, _, tail = rest.partition("</article>")
    paragraphs = "".join(f"<p>Section {i}: balcony gardening note number {i} about watering, feeding and picking tomatoes "
                         f"in pot {i * 7} during week {i % 52} of the season.</p>\n" for i in range(9000))
    html = (head + "<article class=\"post\">" + article + paragraphs + "</article>" + tail).encode()
    assert len(html) > 1_000_000
    started = time.monotonic()
    doc = extract(decode(html, "utf-8"), URL, True, True)
    final = output.pick_name(str(tmp_path), "big")
    part, fd = output.make_part(str(tmp_path), final)
    output.write_part(fd, render(doc, URL, "x"))
    output.publish(part, final, Call(), str(tmp_path), "big")
    assert time.monotonic() - started < 5
    assert "balcony gardening note number 4000" in Path(final).read_text()
