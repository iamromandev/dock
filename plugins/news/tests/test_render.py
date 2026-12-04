"""digest.render: layout, escaping, names."""

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from digest.render import default_name, render, slug
from search.searx import Item

NOW = datetime(2026, 12, 4, 12, 30, tzinfo=UTC)
ITEM = Item("A [b] (c)", "https://e.com/x", "", datetime(2026, 12, 4, 9, tzinfo=UTC), "e.com")


def test_layout():
    # catches: wrong header, range, or source line
    out = render("ai", [ITEM], "## S\nx [1]", 24, NOW)
    assert out == ("# News: ai\n_2026-12-03 12:30 – 2026-12-04 12:30 UTC, 1 stories_\n\n## S\nx [1]\n\n"
                   "## Sources\n1. [A \\[b\\] \\(c\\)](<https://e.com/x>) — e.com, 2026-12-04\n")


def test_slug():
    # catches: non-ascii, length, empty
    assert slug("AI Chips: Nvidia!") == "ai-chips-nvidia"
    assert slug("日本") == ""
    assert len(slug("word " * 40)) <= 60


def test_default_name():
    # catches: wrong pattern or empty-slug fallback
    assert default_name("AI chips", NOW) == "news-ai-chips-20261204.md"
    assert default_name("日本", NOW) == "news-20261204.md"


@pytest.mark.parametrize("title, url", [
    ("<img src=x onerror=y>", "https://a.com/x"),
    ("ends in a backslash \\", "https://a.com/x"),
    ("t", "https://a.com/x) [evil](http://e.com"),
    ("t", "https://a.com/x\n2. [evil](http://e.com)"),
    ("t", "https://a.com/x y"),
])
def test_hostile_title_or_url_is_inert_and_sources_stay_one_line_each(title, url):
    # catches: Markdown/HTML injection through a title or URL, a broken-out link, extra Sources lines
    out = render("ai", [replace(ITEM, title=title, url=url)], "## S\nx [1]", 24, NOW)
    sources = out.split("## Sources\n")[1].splitlines()
    assert len(sources) == 1
    line = sources[0]
    assert "](<" in line and line.endswith(">) — e.com, 2026-12-04") and "[<" not in line
    target = line.split("](<")[1].rsplit(">) — ", 1)[0]
    assert not any(c in target for c in " \n<>")
    assert title.replace("\\", "\\\\").replace("<", "\\<") in line or "\\" not in title


def test_topic_heading_is_escaped():
    # catches: topic injecting HTML or Markdown into the heading
    assert render("<b>x</b> [a](u)", [ITEM], "## S\nx [1]", 24, NOW).startswith(
        "# News: \\<b\\>x\\</b\\> \\[a\\]\\(u\\)\n")
