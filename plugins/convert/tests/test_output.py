"""output_path: naming, never overwriting, plain -o names."""

import pytest

from files.output import output_path
from plugkit.cancel import Failure


def touch(path):
    path.write_bytes(b"x")
    return path


def test_default_is_stem_dot_target(tmp_path):
    assert output_path(str(tmp_path), "clip", "mp3", None, "/in/clip.mp4") == str(tmp_path / "clip.mp3")


def test_existing_files_give_numbered_names(tmp_path):
    # Bug caught: an existing output is overwritten, or the counter restarts at the wrong number.
    touch(tmp_path / "clip.mp3")
    assert output_path(str(tmp_path), "clip", "mp3", None, "/in/clip.mp4") == str(tmp_path / "clip-1.mp3")
    touch(tmp_path / "clip-1.mp3")
    assert output_path(str(tmp_path), "clip", "mp3", None, "/in/clip.mp4") == str(tmp_path / "clip-2.mp3")


def test_dangling_symlink_counts_as_existing(tmp_path):
    # Bug caught: os.path.exists follows the link, so a dangling link is treated as free and written through.
    (tmp_path / "clip.mp3").symlink_to(tmp_path / "nowhere")
    assert output_path(str(tmp_path), "clip", "mp3", None, "/in/clip.mp4").endswith("clip-1.mp3")


@pytest.mark.parametrize(("name", "expected"), [("song", "song.mp3"), ("song.mp3", "song.mp3"), ("Song.MP3", "Song.MP3"), ("a.b", "a.b.mp3")])
def test_named_output_gets_the_extension_if_missing(tmp_path, name, expected):
    assert output_path(str(tmp_path), "clip", "mp3", name, "/in/clip.mp4") == str(tmp_path / expected)


@pytest.mark.parametrize("name", ["a/b", "../x", "..", "x\\y", "a\nb"])
def test_named_output_must_be_a_plain_name(tmp_path, name):
    # Bug caught: -o escapes the out folder.
    with pytest.raises(Failure):
        output_path(str(tmp_path), "clip", "mp3", name, "/in/clip.mp4")


def test_output_equal_to_the_input_gets_a_suffix(tmp_path):
    # Bug caught: converting a.mp3 to mp3 in the same folder overwrites its own input.
    src = touch(tmp_path / "a.mp3")
    assert output_path(str(tmp_path), "a", "mp3", None, str(src)) == str(tmp_path / "a-1.mp3")


def test_a_long_stem_is_cut_to_fit(tmp_path):
    path = output_path(str(tmp_path), "é" * 200, "mp3", None, "/in/x.mp4")
    assert len(path.rsplit("/", 1)[1].encode()) <= 200


def test_given_name_over_the_byte_limit_is_an_error_not_truncated(tmp_path):
    # Bug caught: a long -o name is silently cut, so the file gets a name the user did not ask for.
    with pytest.raises(Failure, match="too long"):
        output_path(str(tmp_path), "clip", "mp3", "a" * 160, "/in/clip.mp4")
    assert len(output_path(str(tmp_path), "b" * 300, "mp3", None, "/in/x.mp4")) < 400  # a long input stem is still cut
