"""Output names: the slug of the title, the URL fallbacks, -o rules and never replacing a file."""

import os

import pytest
from files import output
from net.address import check_url
from plugkit.cancel import Call, Cancelled, Failure

T = check_url("https://example.com/blog/my-post.html")


# bug caught: non-ASCII or punctuation in the title leaks into the file name, or the 80-character cap is missed
@pytest.mark.parametrize("text,expected", [
    ("Hello, World!", "hello-world"),
    ("Café Münchën — a guide", "cafe-munchen-a-guide"),
    ("  --Spaces & Dashes--  ", "spaces-dashes"),
    ("日本語", ""),
])
def test_slug(text, expected):
    assert output.slug(text) == expected


def test_slug_is_at_most_80_characters_without_a_trailing_dash():
    s = output.slug("word " * 40)
    assert len(s) <= 80 and not s.endswith("-") and s.startswith("word-word")


# bug caught: an untitled page gets an empty or unusable name
def test_stem_falls_back_to_the_path_segment_then_the_host():
    assert output.stem_for("A Title", T, None) == "a-title"
    assert output.stem_for(None, T, None) == "my-post"
    assert output.stem_for("日本語", check_url("https://example.com/"), None) == "example-com"
    assert output.stem_for(None, check_url("https://example.com/a/b/"), None) == "b"


# bug caught: -o accepts a path, or adds a second .md
@pytest.mark.parametrize("name,expected", [("notes", "notes"), ("notes.md", "notes"), ("Notes.MD", "Notes"), ("a.b", "a.b")])
def test_dash_o_name_gets_md(name, expected):
    assert output.stem_for("Title", T, name) == expected


@pytest.mark.parametrize("name", ["../x", "a/b", "..", "a\\b", "x" * 300])
def test_dash_o_must_be_a_plain_name(name):
    with pytest.raises(Failure):
        output.stem_for("Title", T, name)


# bug caught: an existing file is overwritten instead of getting -1, -2
def test_pick_name_never_reuses_a_name(tmp_path):
    assert output.pick_name(str(tmp_path), "post") == str(tmp_path / "post.md")
    (tmp_path / "post.md").write_text("x")
    (tmp_path / "post-1.md").write_text("x")
    assert output.pick_name(str(tmp_path), "post") == str(tmp_path / "post-2.md")


def test_publish_links_the_part_and_does_not_overwrite_a_racing_file(tmp_path):
    final = output.pick_name(str(tmp_path), "post")
    part, fd = output.make_part(str(tmp_path), final)
    output.write_part(fd, "hello")
    (tmp_path / "post.md").write_text("someone else")  # appeared after the name was picked
    got = output.publish(part, final, Call(), str(tmp_path), "post")
    assert os.path.basename(got) == "post-1.md"
    assert (tmp_path / "post.md").read_text() == "someone else"
    assert (tmp_path / "post-1.md").read_text() == "hello"
    assert sorted(os.listdir(tmp_path)) == ["post-1.md", "post.md"]  # the part is gone


def test_publish_after_a_cancel_writes_nothing(tmp_path):
    final = output.pick_name(str(tmp_path), "post")
    part, fd = output.make_part(str(tmp_path), final)
    os.close(fd)
    call = Call()
    call.stop()
    with pytest.raises(Cancelled):
        output.publish(part, final, call, str(tmp_path), "post")
    assert not (tmp_path / "post.md").exists()


def test_make_part_in_a_missing_folder_fails_cleanly(tmp_path):
    with pytest.raises(Failure, match=r"web: cannot write post.md"):
        output.make_part(str(tmp_path / "nope"), str(tmp_path / "nope" / "post.md"))
