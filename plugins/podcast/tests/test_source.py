"""The source text: decoding, cue text of subtitles, nothing-to-talk-about, chunks."""

import pytest

from plugkit.cancel import Failure
from text import source

SRT = """﻿1
00:00:01,000 --> 00:00:02,500
Hello there.

2
00:00:02,500 --> 00:00:04,000
Hello there.

3
00:00:04,000 --> 00:00:06,000
42
how are
you?
"""

VTT = """WEBVTT - a header

NOTE a comment

intro
00:00.000 --> 00:02.000 align:start
<v Anna>Hello <c.loud>there</c>, <00:01.000>friend.

00:04.000 --> 00:06.000
Second line
of the cue
"""


def test_decode_drops_bom_and_normalises_newlines_and_refuses_non_utf8():
    # catches: a BOM left in the text, CRLF kept, or latin-1 bytes accepted
    assert source.decode(b"\xef\xbb\xbfa\r\nb\rc") == "a\nb\nc"
    with pytest.raises(Failure, match="not UTF-8"):
        source.decode(b"caf\xe9")


def test_srt_keeps_only_cue_text():
    # catches: cue numbers, times or repeated cues reaching the model (a numeric text line stays)
    assert source.clean(source.decode(SRT.encode()), ".SRT") == "Hello there. 42 how are you?"


def test_vtt_keeps_only_cue_text():
    # catches: header, notes, ids, times or tags reaching the model
    assert source.clean(VTT, ".vtt") == "Hello there, friend. Second line of the cue"


def test_txt_and_md_keep_their_paragraphs():
    # catches: paragraph breaks collapsed (chunking cuts at them)
    assert source.clean("a\n\nb\n", ".md") == "a\n\nb"


@pytest.mark.parametrize(("text", "suffix"), [("", ".txt"), (" \n ", ".md"), ("... !!!", ".txt"),
                                                ("1\n00:00:01,000 --> 00:00:02,000\n", ".srt")])
def test_nothing_with_a_letter_or_digit_is_nothing_to_talk_about(text, suffix):
    # catches: an empty source reaching the model
    with pytest.raises(Failure, match="nothing to talk about"):
        source.clean(text, suffix)


def test_chunks_cut_at_paragraphs_and_lose_no_word():
    # catches: a cut inside a window that loses words, or a chunk over the limit
    text = ("word " * 13000).strip()
    parts = source.chunk(text)
    assert len(parts) == 4 and all(len(p) <= source.LIMIT for p in parts)
    assert " ".join(parts).split() == text.split()
    assert source.chunk("aaaa bbbb cccc dddd.\n\neeee ffff. gggg", 34, 5000) == ["aaaa bbbb cccc dddd.", "eeee ffff. gggg"]
    assert source.fits("word " * 1000) and not source.fits("字" * 15_000)
