"""The name of the page, and that it never replaces another file."""

from plugkit.cancel import Call
from plugkit.files import Outputs

from files import result


# Catches the wrong default name, a doubled extension and a folder name that breaks the file name.
def test_the_name_of_the_page():  # AC12
    for output, folder, name in (
            (None, "Holiday", "Holiday-similar"),
            (None, None, "similar"),
            ("trip", "Holiday", "trip"),
            ("trip.HTML", None, "trip"),
            (".html", None, ".html"),
            (None, "two\nlines\x1b", "two lines-similar"),
            (None, "é" * 120, "é" * 93 + "-similar")):  # with .html at most 200 bytes, and no half letter
        assert result.stem(output, folder) == name, name


# Catches an older page that is replaced, and the number put after the extension.
def test_a_taken_name_gets_the_next_free_number(tmp_path):  # AC12
    (tmp_path / "Holiday-similar.html").write_text("mine")
    with Outputs() as outputs:
        path = result.save(outputs, str(tmp_path), "Holiday-similar", b"<p>new</p>", Call())
    assert path == str(tmp_path / "Holiday-similar-2.html")
    assert (tmp_path / "Holiday-similar-2.html").read_bytes() == b"<p>new</p>"
    assert (tmp_path / "Holiday-similar.html").read_text() == "mine"
