"""Which files denoise takes and where the clean file goes."""

import pytest

from files import names
from plugkit.cancel import Failure


def test_supported_extension_is_lowercased():
    assert names.extension("Talk.WAV") == ".wav"


def test_unsupported_extension_lists_the_supported_ones():
    with pytest.raises(Failure) as e:
        names.extension("notes.txt")
    assert all(ext in str(e.value) for ext in names.SUPPORTED)


def test_output_name_is_stem_clean_ext(tmp_path):
    assert names.output("a", ".wav", str(tmp_path)) == str(tmp_path / "a.clean.wav")


def test_collisions_count_up_and_never_overwrite(tmp_path):
    (tmp_path / "a.clean.wav").write_bytes(b"x")
    assert names.output("a", ".wav", str(tmp_path)) == str(tmp_path / "a.clean-2.wav")
    (tmp_path / "a.clean-2.wav").write_bytes(b"x")
    assert names.output("a", ".wav", str(tmp_path)) == str(tmp_path / "a.clean-3.wav")


def test_override_is_used_and_gets_the_extension_when_missing(tmp_path):
    assert names.output("a", ".mp3", str(tmp_path), "out") == str(tmp_path / "out.mp3")
    assert names.output("a", ".mp3", str(tmp_path), "out.MP3") == str(tmp_path / "out.MP3")


def test_override_with_a_folder_is_refused(tmp_path):
    with pytest.raises(Failure):
        names.output("a", ".wav", str(tmp_path), "../x.wav")
