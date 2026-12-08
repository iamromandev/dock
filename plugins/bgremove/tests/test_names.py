"""Which files bgremove takes and where the cutout goes."""

import pytest

from files import names
from plugkit.cancel import Failure


def test_supported_extension_is_lowercased():
    assert names.extension("Me.JPG") == ".jpg"


def test_unsupported_extension_lists_the_supported_ones():
    with pytest.raises(Failure) as e:
        names.extension("anim.gif")
    assert all(ext in str(e.value) for ext in names.SUPPORTED)


def test_output_name_is_stem_nobg_png(tmp_path):
    assert names.output("a", ".png", str(tmp_path)) == str(tmp_path / "a.nobg.png")


def test_collisions_count_up_and_never_overwrite(tmp_path):
    (tmp_path / "a.nobg.png").write_bytes(b"x")
    assert names.output("a", ".png", str(tmp_path)) == str(tmp_path / "a.nobg-2.png")
    (tmp_path / "a.nobg-2.png").write_bytes(b"x")
    assert names.output("a", ".png", str(tmp_path)) == str(tmp_path / "a.nobg-3.png")


def test_override_is_used_and_gets_the_extension_when_missing(tmp_path):
    assert names.output("a", ".png", str(tmp_path), "out") == str(tmp_path / "out.png")
    assert names.output("a", ".png", str(tmp_path), "out.PNG") == str(tmp_path / "out.PNG")


@pytest.mark.parametrize("override", [".png", ".PNG"])
def test_override_that_is_only_an_extension_is_refused(tmp_path, override):
    with pytest.raises(Failure, match="name"):
        names.output("a", ".png", str(tmp_path), override)


def test_override_with_a_folder_is_refused(tmp_path):
    with pytest.raises(Failure):
        names.output("a", ".png", str(tmp_path), "../x.png")


def test_jpeg_output_collisions_count_up_in_the_jpg_extension(tmp_path):
    assert names.output("a", ".jpg", str(tmp_path)) == str(tmp_path / "a.nobg.jpg")
    (tmp_path / "a.nobg.jpg").write_bytes(b"x")
    assert names.output("a", ".jpg", str(tmp_path)) == str(tmp_path / "a.nobg-2.jpg")


def test_override_gets_the_output_extension_and_may_spell_jpeg(tmp_path):
    assert names.output("a", ".jpg", str(tmp_path), "out") == str(tmp_path / "out.jpg")
    assert names.output("a", ".jpg", str(tmp_path), "out.jpeg") == str(tmp_path / "out.jpeg")


@pytest.mark.parametrize("ext,override", [(".png", "o.jpg"), (".jpg", "o.webp"), (".webp", "o.png")])
def test_override_with_another_image_extension_is_a_usage_error(tmp_path, ext, override):
    with pytest.raises(Failure) as e:
        names.output("a", ext, str(tmp_path), override)
    assert e.value.code == names.USAGE
