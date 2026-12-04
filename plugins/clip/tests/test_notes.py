"""notes.render: the Markdown notes file of the clips."""

from notes import render
from pick.ask import Moment
from text.segments import Seg


def test_each_clip_is_a_numbered_entry_with_its_time_range_file_and_reason():
    # Bug caught: wrong numbering, a time range of the wrong segments or in the wrong format, a missing file name.
    segs = [Seg(1, 3.0, 40.0, "x"), Seg(2, 40.0, 3700.5, "x")]
    out = render("talk.mp4", [(Moment(0, 0, "First", "Why one", 0), "talk-clip-1.mp4"),
                              (Moment(1, 1, "Second", "Why two", 1), "talk-clip-2.mp4")], segs)
    assert out == ("# Clips: talk.mp4\n"
                   "1. **First**, 00:00:03–00:00:40 (`talk-clip-1.mp4`)\n   Why one\n"
                   "2. **Second**, 00:00:40–01:01:40 (`talk-clip-2.mp4`)\n   Why two\n")


def test_markdown_and_html_in_the_title_and_reason_are_escaped_and_kept_on_one_line():
    # Bug caught: model text opening a heading, a link or a tag in the notes, or breaking the list with a newline.
    segs = [Seg(1, 0.0, 30.0, "x")]
    out = render("a*b.mp4", [(Moment(0, 0, "**bold** <b>x</b> [l](u)", "line one\n# heading\r\n- item & more", 0), "f.mp4")], segs)
    lines = out.splitlines()
    assert lines[0] == "# Clips: a\\*b.mp4"
    assert lines[1].startswith("1. **\\*\\*bold\\*\\* &lt;b&gt;x&lt;/b&gt; \\[l\\]\\(u\\)**")
    assert lines[2] == "   line one \\# heading \\- item &amp; more" and len(lines) == 3


def test_urls_do_not_autolink_a_lone_equals_line_is_escaped_and_backticks_in_a_file_name_stay_in_the_code_span():
    # Bug caught: a model-written URL becoming a live link, "===" turning the line above into a heading, a backtick in the name ending the code span.
    segs = [Seg(1, 0.0, 30.0, "x")]
    out = render("v.mp4", [(Moment(0, 0, "see http://evil.example/x", "===", 0), "a`b-clip-1.mp4")], segs)
    lines = out.splitlines()
    assert "http://" not in lines[1] and "http\\://evil.example/x" in lines[1]
    assert lines[2] == "   \\=\\=\\=" and lines[1].endswith("(``a`b-clip-1.mp4``)")
