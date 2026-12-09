import pytest

from files import names
from plugkit.cancel import Failure


@pytest.mark.parametrize("name", ["v.mp4", "V.MOV", "v.mkv", "v.webm"])
def test_supported_video_extensions_are_lowercased(name):
    assert names.video_extension(name) == "." + name.rsplit(".", 1)[1].lower()


@pytest.mark.parametrize(
    ("name", "pick", "listed"),
    [
        ("v.gif", names.video_extension, ".mp4"),
        ("a.txt", names.audio_extension, ".flac"),
        ("v", names.video_extension, ".webm"),
    ],
)
def test_unsupported_files_are_refused_with_the_supported_list(name, pick, listed):
    # catches: a refusal that does not tell which formats work (AC1)
    with pytest.raises(Failure, match=listed) as e:
        pick(name)
    assert e.value.code == -32602


def test_audio_extensions_are_lowercased():
    assert [names.audio_extension(n) for n in ("a.WAV", "a.mp3", "a.m4a", "a.flac", "a.ogg")] == [
        ".wav",
        ".mp3",
        ".m4a",
        ".flac",
        ".ogg",
    ]


def test_output_is_stem_lipsync_ext_then_numbered_and_never_an_existing_file(tmp_path):
    # catches: overwriting a result or skipping a free number (AC1, AC7)
    assert names.output("v", ".mp4", tmp_path) == str(tmp_path / "v.lipsync.mp4")
    (tmp_path / "v.lipsync.mp4").write_bytes(b"x")
    assert names.output("v", ".mp4", tmp_path) == str(tmp_path / "v.lipsync-2.mp4")
    (tmp_path / "v.lipsync-2.mp4").symlink_to(tmp_path / "gone")  # a dangling link is a taken name too
    assert names.output("v", ".mp4", tmp_path) == str(tmp_path / "v.lipsync-3.mp4")


def test_override_name_gets_the_extension_and_is_numbered_when_taken(tmp_path):
    assert names.output("v", ".mp4", tmp_path, "dubbed") == str(tmp_path / "dubbed.mp4")
    (tmp_path / "dubbed.mp4").write_bytes(b"x")
    assert names.output("v", ".mp4", tmp_path, "dubbed.mp4") == str(tmp_path / "dubbed-2.mp4")


@pytest.mark.parametrize("override", ["../x.mp4", "a/b", "x.mov", ".mp4"])
def test_override_that_is_a_path_or_names_another_video_format_is_refused(tmp_path, override):
    # catches: -o escaping the out folder, or a .mov name on mp4 data
    with pytest.raises(Failure):
        names.output("v", ".mp4", tmp_path, override)


def test_long_stems_are_cut_so_the_part_name_fits(tmp_path):
    path = names.output("é" * 200, ".mp4", tmp_path)
    assert len(path.rsplit("/", 1)[1].encode()) <= 200
