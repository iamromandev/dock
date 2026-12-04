"""The source rules and the model's JSON answer."""

import json

import pytest

from plugkit.cancel import Failure
from thumb import ask


class Chat:
    """A chat(system, text) that answers `replies` in turn and keeps what it was asked."""

    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def __call__(self, system, text):
        self.calls.append((system, text))
        return self.replies[len(self.calls) - 1]


def j(**kw):
    return json.dumps(kw)


# source rules


def test_a_title_input_is_a_title(tmp_path):
    # catches: a plain title being looked up as a file, or its spaces kept
    assert ask.source("  My trip to Rome ", str(tmp_path), None) == ("title", "My trip to Rome")


@pytest.mark.parametrize("value", ["", "   ", "x" * 81, "bell\x07"])
def test_a_bad_title_is_refused(value, tmp_path):
    # catches: an empty, overlong or control-character title reaching the model
    with pytest.raises(Failure):
        ask.source(value, str(tmp_path), None)


def test_a_title_of_exactly_80_characters_is_accepted(tmp_path):
    # catches: an off-by-one at the limit
    assert ask.source("x" * 80, str(tmp_path), None)[0] == "title"


def test_a_txt_or_md_file_in_the_in_folder_is_a_file(tmp_path):
    # catches: the suffix check being case-sensitive or the file not read
    (tmp_path / "a.txt").write_text("Hello\r\nworld")
    (tmp_path / "B.MD").write_text("# Heading")
    assert ask.source("a.txt", str(tmp_path), None) == ("file", "Hello\nworld")
    assert ask.source("B.MD", str(tmp_path), None) == ("file", "# Heading")


def test_a_missing_md_name_is_refused_but_an_escape_and_a_spaced_name_are_handled(tmp_path):
    # catches: "notes.md" silently becoming a title, a spaced title being refused, or ../ leaving the in folder
    inn = tmp_path / "in"
    inn.mkdir()
    (tmp_path / "secret.txt").write_text("secret")
    with pytest.raises(Failure, match=r"NOTES\.MD: file not found in the in folder; to use it as a title, pass --title"):
        ask.source("NOTES.MD", str(inn), None)
    assert ask.source("Why I love .md", str(inn), None) == ("title", "Why I love .md")
    with pytest.raises(Failure, match="inside the in folder"):
        ask.source("../secret.txt", str(inn), None)


@pytest.mark.parametrize("raw, want", [("a\u00a0b", "a b"), ("a\tb\n c", "a b c"), ("co\u00adop\u200b", "coop")])
def test_check_text_normalises_whitespace_and_drops_invisible_characters(raw, want):
    # catches: NBSP or a tab refused as unprintable, or soft hyphens and zero-width spaces kept
    assert ask.check_text(raw, "title", 80) == want


def test_an_empty_oversized_or_binary_file_is_refused(tmp_path):
    # catches: a blank file, one over 200 KB, or non-text bytes being sent on
    (tmp_path / "empty.txt").write_text(" \n ")
    (tmp_path / "big.txt").write_bytes(b"a" * (200 * 1024 + 1))
    (tmp_path / "bin.txt").write_bytes(b"\xff\xfe\x00bad")
    for name in ("empty.txt", "big.txt", "bin.txt"):
        with pytest.raises(Failure):
            ask.source(name, str(tmp_path), None)


def test_a_file_of_exactly_200_kb_is_cut_to_12000_characters(tmp_path):
    # catches: the 200 KB limit being off by one, or the text not cut for the model
    (tmp_path / "ok.txt").write_bytes(b"a" * (200 * 1024))
    kind, text = ask.source("ok.txt", str(tmp_path), None)
    assert kind == "file" and len(text) == 12000


def test_a_directory_named_like_a_file_is_refused(tmp_path):
    # catches: a directory or FIFO being opened as the source
    (tmp_path / "d.txt").mkdir()
    with pytest.raises(Failure):
        ask.source("d.txt", str(tmp_path), None)


# cleaning


def test_clean_prompt_strips_control_characters_and_caps_at_400():
    # catches: escape codes or a long reply reaching the image server
    assert ask.clean_prompt("a \x1b[31mcat\x00\n on  a mat") == "a [31mcat on a mat"
    assert len(ask.clean_prompt("x" * 900)) == 400


def test_clean_title_strips_quotes_one_period_and_caps_at_80():
    # catches: quotes or a trailing period drawn on the picture, or an overlong title
    assert ask.clean_title('"Open the door."') == "Open the door"
    assert ask.clean_title("“Wait...”") == "Wait.."
    assert len(ask.clean_title("y" * 200)) == 80


# parsing


def test_parse_reads_plain_json_a_fenced_block_and_the_first_object():
    # catches: a fenced or chatty reply being rejected
    want = {"prompt": "a cat", "title": "Cats"}
    assert ask.parse(j(**want)) == want
    assert ask.parse('Here you go:\n```json\n{"prompt": "a cat", "title": "Cats"}\n```\nEnjoy') == want
    assert ask.parse('Sure! {"prompt": "a cat", "title": "Cats"} Hope that helps {x}') == want


@pytest.mark.parametrize("reply", ["", "no json here", "[1, 2]", "{broken", '{"prompt": 5}', '"text"'])
def test_parse_gives_none_for_a_reply_without_a_usable_object(reply):
    # catches: a crash or a non-dict being used
    assert ask.parse(reply) is None


# asking


def test_ask_gives_the_cleaned_prompt_and_title():
    # catches: raw model output used without cleaning, or the input not marked as untrusted data
    chat = Chat(j(prompt="a red door\x07", title='"Open Door."'))
    assert ask.ask(chat, "text about doors", True, True) == {"prompt": "a red door", "title": "Open Door"}
    system, text = chat.calls[0]
    assert "untrusted" in system and "JSON" in system and "text about doors" in text


def test_ask_for_the_prompt_only_does_not_need_a_title():
    # catches: a retry because the title is missing when it was not asked for
    chat = Chat(j(prompt="a cat"))
    assert ask.ask(chat, "x", True, False) == {"prompt": "a cat"}
    assert len(chat.calls) == 1 and "title" not in chat.calls[0][0].split("JSON")[1].lower()


def test_ask_for_the_title_only():
    # catches: the prompt being demanded when --prompt was given
    chat = Chat(j(title="Cats"))
    assert ask.ask(chat, "x", False, True) == {"title": "Cats"}


def test_ask_retries_once_and_then_succeeds():
    # catches: no retry for an empty reply, or two calls when the first is good
    chat = Chat("", j(prompt="a cat"))
    assert ask.ask(chat, "x", True, False) == {"prompt": "a cat"}
    assert len(chat.calls) == 2


def test_ask_fails_after_the_retry_and_names_no_model_text():
    # catches: a third call, or the bad reply quoted back
    chat = Chat("SECRETBAD", j(prompt="   "), j(prompt="third"))
    with pytest.raises(Failure) as e:
        ask.ask(chat, "x", True, False)
    assert len(chat.calls) == 2 and "SECRETBAD" not in str(e.value)
