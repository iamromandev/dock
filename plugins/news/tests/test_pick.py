"""search.pick: window, dedupe, order, cap, cleaning."""

from datetime import UTC, datetime, timedelta

import pytest

from search.pick import pick, undated
from search.searx import Item

NOW = datetime(2026, 12, 4, 12, tzinfo=UTC)


def item(n=1, hours=2, url=None, title=None, content="c"):
    return Item(title or f"title {n}", url or f"https://e.com/{n}", content,
                None if hours is None else NOW - timedelta(hours=hours), "e.com")


def test_window_keeps_2h_drops_30h_and_undated():
    # catches: wrong window, undated kept
    got = pick([item(1, 2), item(2, 30), item(3, None)], NOW, 24, 20)
    assert [i.url for i in got] == ["https://e.com/1"]


def test_future_beyond_an_hour_dropped():
    # catches: no upper bound
    assert [i.url for i in pick([item(1, -0.5), item(2, -3)], NOW, 24, 20)] == ["https://e.com/1"]


def test_duplicate_urls_and_titles_keep_newest():
    # catches: dupes kept, oldest kept
    items = [item(1, 5, url="https://E.com/a?utm_source=x#f", title="First"),
             item(2, 1, url="https://e.com/a/", title="Other"),
             item(3, 4, url="https://e.com/b", title="Same"),
             item(4, 6, url="https://e.com/d", title="  same\n"),
             item(5, 3, url="https://e.com/c?id=1", title="E"),
             item(6, 2, url="https://e.com/c?id=2", title="F")]
    assert [i.title for i in pick(items, NOW, 24, 20)] == ["Other", "F", "E", "Same"]


def test_cap_newest_first():
    # catches: wrong order or cap
    items = [item(n, hours=n % 20 + 1 + n / 100) for n in range(40)]
    got = pick(items, NOW, 24, 20)
    assert len(got) == 20
    assert [i.published for i in got] == sorted((i.published for i in got), reverse=True)
    assert got[0].published == max(i.published for i in items if i.published)


def test_non_http_url_dropped():
    # catches: javascript: links reaching the output
    assert pick([item(1, url="javascript:alert(1)"), item(2, url="ftp://x/y")], NOW, 24, 20) == []


def test_control_chars_removed_and_content_capped():
    # catches: control chars passed to the prompt, long content
    got = pick([item(1, title="a\x00b\x1b[0m‮c", content="x" * 900)], NOW, 24, 20)
    assert got[0].title == "ab[0mc"
    assert len(got[0].content) == 500


@pytest.mark.parametrize("url", ["https://a.com/x) [evil](http://e.com", "https://a.com/x\ny", "https://a.com/<x>",
                                 'https://a.com/"x', "https://a.com/`x", "https://a.com/x\x07"])
def test_url_with_whitespace_control_or_markup_chars_dropped(url):
    # catches: a URL that could break out of a Markdown link reaching the output
    assert pick([item(1, url=url)], NOW, 24, 20) == []


def test_empty_title_after_cleaning_dropped_and_undated_counted():
    # catches: blank-titled items kept; undated count wrong
    items = [item(1, title="\x00 \x1b"), item(2, None), item(3, None), item(4)]
    assert [i.url for i in pick(items, NOW, 24, 20)] == ["https://e.com/4"]
    assert undated(items) == 2
