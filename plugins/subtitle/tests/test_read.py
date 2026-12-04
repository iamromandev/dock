"""src/subs/read.py: decoding, parsing SRT and WebVTT, limits and writing the clean file."""

import pytest
from subs import read
from subs.read import Cue, SubsError

SRT = "1\n00:00:01,000 --> 00:00:02,500\nHello\nthere\n\n2\n00:01:00,000 --> 01:00:01,001\n<i>Bye</i>\n"


def put(tmp_path, name, data):
    p = tmp_path / name
    p.write_bytes(data if isinstance(data, bytes) else data.encode())
    return p


def test_srt_with_bom_and_crlf_parses_to_cues(tmp_path):
    # Bug caught: a BOM or CR stays in the first timestamp or the text.
    p = put(tmp_path, "a.srt", b"\xef\xbb\xbf" + SRT.replace("\n", "\r\n").encode())
    kind, cues = read.load(p)
    assert kind == "srt"
    assert cues == [Cue(1000, 2500, "Hello\nthere"), Cue(60000, 3601001, "<i>Bye</i>")]


def test_vtt_skips_header_notes_and_settings_and_takes_short_times(tmp_path):
    # Bug caught: the WEBVTT header, a NOTE block or cue settings become cues or break timestamps.
    p = put(tmp_path, "a.vtt", "WEBVTT - title\n\nNOTE a comment\n--> not a cue\n\nintro\n00:01.000 --> 00:02.000 align:start\n<b>Hi</b>\n")
    kind, cues = read.load(p)
    assert kind == "vtt" and cues == [Cue(1000, 2000, "<b>Hi</b>")]


def test_cp1252_fallback_decodes_curly_quotes_and_never_crashes(tmp_path):
    # Bug caught: a Windows-1252 file decodes as latin-1 (control chars instead of quotes) or crashes on an undefined byte.
    head = b"1\n00:00:01,000 --> 00:00:02,000\n"
    assert read.load(put(tmp_path, "a.srt", head + b"\x93hi\x94\n"))[1][0].text == "\u201chi\u201d"
    assert "\ufffd" in read.load(put(tmp_path, "b.srt", head + b"a\x81b\n"))[1][0].text


@pytest.mark.parametrize("bom", ["utf-16-le", "utf-16-be"])
def test_utf16_with_a_bom_parses(tmp_path, bom):
    # Bug caught: a UTF-16 file is read as cp1252 and has no cues.
    body = "1\n00:00:01,000 --> 00:00:02,000\ncaf\u00e9 \u4f60\n"
    data = ({"utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff"}[bom]) + body.encode(bom)
    assert read.load(put(tmp_path, "u.srt", data))[1] == [Cue(1000, 2000, "caf\u00e9 \u4f60")]


def test_no_cues_names_the_file(tmp_path):
    # Bug caught: an empty or text-less file passes and ffmpeg fails later.
    p = put(tmp_path, "empty.srt", "1\n00:00:01,000 --> 00:00:02,000\n\n\n")
    with pytest.raises(SubsError, match=r"empty\.srt"):
        read.load(p)


def test_bad_timestamp_names_its_line(tmp_path):
    # Bug caught: the error has no line number, or a bad time is accepted.
    p = put(tmp_path, "bad.srt", "1\n00:00:01,000 --> 00:00:02,000\nok\n\n2\n00:00:0x,000 --> 00:00:04,000\nno\n")
    with pytest.raises(SubsError, match=r"bad\.srt: line 6"):
        read.load(p)


def test_oversized_file_and_too_many_cues_are_refused(tmp_path, monkeypatch):
    # Bug caught: a huge file is parsed in memory, or the cue count is unbounded.
    p = put(tmp_path, "a.srt", SRT)
    monkeypatch.setattr(read, "MAX_BYTES", 10)
    with pytest.raises(SubsError, match=r"a\.srt.*bytes"):
        read.load(p)
    monkeypatch.setattr(read, "MAX_BYTES", 5_000_000)
    monkeypatch.setattr(read, "MAX_CUES", 1)
    with pytest.raises(SubsError, match=r"a\.srt.*cues"):
        read.load(p)
    assert (read.MAX_BYTES, read.MAX_CUES) == (5_000_000, 1)


@pytest.mark.parametrize("kind", ["srt", "vtt"])
def test_write_then_load_round_trips_in_either_kind(tmp_path, kind):
    # Bug caught: the written file uses the wrong time separator or header, so it does not parse back.
    cues = [Cue(1000, 2500, "Hello\nthere"), Cue(3723004, 3800000, "x")]
    path = read.write(cues, kind, tmp_path)
    assert path == tmp_path / f"subs.{kind}"
    assert read.load(path) == (kind, cues)
    assert ("WEBVTT" in path.read_text()) == (kind == "vtt")


@pytest.mark.parametrize(("kind", "raw"), [
    ("srt", "{\\fs200}{\\pos(-500,-500)}hi"), ("srt", '<font size="90" face="X">hi</font>'), ("srt", "<i>hi</i>"),
    ("vtt", "<c.yellow>hi</c>"), ("vtt", "<b>h</b>{\\an8}i")])
def test_write_for_burning_leaves_no_markup_or_override_tags(tmp_path, kind, raw):
    # Bug caught: an SRT override tag or HTML tag reaches libass and moves, resizes or draws as text.
    assert read.load(read.write([Cue(0, 1000, raw)], kind, tmp_path, burn=True))[1][0].text == "hi"
    assert read.load(read.write([Cue(0, 1000, raw)], kind, tmp_path))[1][0].text == raw


def test_write_for_burning_replaces_stray_braces_and_keeps_text(tmp_path):
    # Bug caught: a lone { or } is treated as an override block start by libass, or the text is dropped.
    text = read.load(read.write([Cue(0, 1000, "a } b { c a < b & d")], "srt", tmp_path, burn=True))[1][0].text
    assert "{" not in text and "}" not in text and "a < b & d" in text and text.startswith("a ")


def test_write_escapes_srt_text_for_webvtt_and_keeps_basic_tags(tmp_path):
    # Bug caught: & and < in SRT text become broken WebVTT, or other tags (font) stay in the webm track.
    cues = [Cue(0, 1000, '<i>Tom & Jerry</i> 1 < 2 <font color="red">x</font>')]
    text = read.write(cues, "vtt", tmp_path, escape_text=True).read_text()
    assert "<i>Tom &amp; Jerry</i> 1 &lt; 2 x" in text


@pytest.mark.parametrize(("stamp", "start"), [("00:00:01,5", 1500), ("00:00:01.50", 1500), ("00:00:01,057", 1057)])
def test_srt_fraction_takes_one_to_three_digits_and_either_separator(tmp_path, stamp, start):
    # Bug caught: "1,5" is rejected or read as 5 ms, or "." is refused in SRT.
    cues = read.load(put(tmp_path, "a.srt", f"1\n{stamp} --> 00:00:02,000\nx\n"))[1]
    assert (cues[0].start_ms, cues[0].end_ms) == (start, 2000)


@pytest.mark.parametrize("times", ["1000:00:01,000 --> 1000:00:02,000", "24:00:01,000 --> 24:00:02,000",
                                   "00:00:05,000 --> 00:00:02,000", "00:00:01,000 --> 25:00:00,000"])
def test_cue_times_past_24h_or_ending_before_they_start_are_refused_with_file_and_line(tmp_path, times):
    # Bug caught: a huge or reversed time reaches ffmpeg or crashes the plugin.
    with pytest.raises(SubsError, match=r"t\.srt: line 2"):
        read.load(put(tmp_path, "t.srt", f"1\n{times}\nx\n"))


def test_whitespace_only_line_inside_a_cue_does_not_split_it_but_separates_cues(tmp_path):
    # Bug caught: a "  " line cuts a two-paragraph cue and drops the rest, or a spaced separator glues two cues.
    data = "1\n00:00:01,000 --> 00:00:02,000\nfirst\n  \nsecond\n\n2\n00:00:03,000 --> 00:00:04,000\nthird\n   \n3\n00:00:05,000 --> 00:00:06,000\nfourth\n"
    cues = read.load(put(tmp_path, "w.srt", data))[1]
    assert [c.text for c in cues] == ["first\n  \nsecond", "third", "fourth"]


@pytest.mark.parametrize("head", ["NOTE", "NOTE\tx", "NOTE ", "STYLE", "REGION"])
def test_vtt_note_style_and_region_blocks_are_skipped_with_any_whitespace_or_alone(tmp_path, head):
    # Bug caught: "NOTE" alone or "NOTE<tab>" is treated as a cue block (and a timestamp inside it breaks parsing).
    data = f"WEBVTT\n\n{head}\n00:00:00.000 --> 00:00:01.000\nhidden\n\n00:00:01.000 --> 00:00:02.000\nshown\n"
    assert [c.text for c in read.load(put(tmp_path, "n.vtt", data))[1]] == ["shown"]


