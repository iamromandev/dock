"""digest.write with a fake chat."""

from datetime import UTC, datetime

import pytest

from digest.write import DigestError, digest
from search.searx import Item

ITEMS = [Item(f"Title {n}", f"https://e{n}.com/x", f"snippet {n}", datetime(2026, 12, 4, n, tzinfo=UTC), f"e{n}.com")
         for n in (1, 2)]


class Chat:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, system, text):
        self.calls.append((system, text))
        return self.answers[len(self.calls) - 1]


def test_bad_citations_removed_and_counted():
    # catches: [0], [3] left in; wrong count
    body, n = digest(Chat("## A\nOne [1] two [3] three [0][2]."), "t", ITEMS)
    assert body == "## A\nOne [1] two  three [2]."
    assert n == 2


def test_sources_section_and_title_dropped():
    # catches: model's own Sources/title kept
    text = "# Title\n\n## A\nx [1]\n\n## Sources\n1. foo\n"
    body, _ = digest(Chat(text), "t", ITEMS)
    assert body == "## A\nx [1]"


def test_retry_then_success():
    # catches: no retry
    chat = Chat("no citations here", "## A\nx [2]")
    body, _ = digest(chat, "t", ITEMS)
    assert len(chat.calls) == 2 and "[2]" in body


def test_retry_then_failure():
    # catches: third call, or wrong error
    chat = Chat("", "only [9]")
    with pytest.raises(DigestError, match="did not write a usable digest"):
        digest(chat, "t", ITEMS)
    assert len(chat.calls) == 2


def test_prompt_holds_only_given_fields():
    # catches: urls leaking into the prompt, missing fields
    chat = Chat("## A\nx [1]")
    digest(chat, "my topic", ITEMS)
    system, text = chat.calls[0]
    assert "[1] Title 1" in text and "e1.com" in text and "2026-12-04" in text and "snippet 1" in text
    assert "https://" not in text
    assert "my topic" in text
    assert "English" in system and "Sources" in system


def test_untrusted_items_are_delimited_and_the_system_prompt_says_so():
    # catches: item text not fenced off from the instructions
    chat = Chat("## A\nx [1]")
    digest(chat, "t", ITEMS)
    system, text = chat.calls[0]
    assert "untrusted" in system and "instructions" in system
    assert text.index("BEGIN ITEMS") < text.index("[1] Title 1") < text.index("END ITEMS")


def test_body_is_sanitised():
    # catches: links, HTML, extra headings or a reworded Sources section from the model reaching the file
    raw = ("## A\nSee [1](http://evil) and [site](http://x) ![p](http://i.png) <script>x</script>"
           "<b>bold</b> <https://auto.link> [2]\n# Title2\n### Deep\n\n## Further Sources\n- [1](u)\n\n## B\ny [1]")
    body, _ = digest(Chat(raw), "t", ITEMS)
    assert "(http" not in body and "<" not in body and "script" not in body
    assert "See [1] and site p bold  [2]" in body
    assert "\n# Title2" not in body and "Title2" in body and "### Deep" not in body and "Deep" in body
    assert "Further Sources" not in body and "## B\ny [1]" in body
