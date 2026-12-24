"""PDF text, read by the real child process."""

from pathlib import Path

import pytest
from plugkit.cancel import Call

from files.skip import Skip
from work import child

LOCKED = Path(__file__).parent / "data" / "locked.pdf"  # made with pikepdf; its password is "secret"


def pdf(*pages):
    """The bytes of a PDF with one page per string; an empty string is a page without text."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects = [b"<</Type/Catalog/Pages 2 0 R>>",
               f"<</Type/Pages/Kids[{kids}]/Count {len(pages)}>>".encode(),
               b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    for i, text in enumerate(pages):
        stream = f"BT /F 12 Tf 72 720 Td ({text}) Tj ET".encode() if text else b""
        objects.append(f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents {5 + 2 * i} 0 R"
                       "/Resources<</Font<</F 3 0 R>>>>>>".encode())
        objects.append(b"<</Length %d>>stream\n%s\nendstream" % (len(stream), stream))
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return bytes(out)


def read(tmp_path, raw):
    path = tmp_path / "a.pdf"
    path.write_bytes(raw)
    return child.extract("pdf", str(path), Call())


def reason(tmp_path, raw):
    with pytest.raises(Skip) as caught:
        read(tmp_path, raw)
    return str(caught.value)


def test_each_page_gives_its_own_text_in_order(tmp_path):  # AC21
    assert read(tmp_path, pdf("the cover", "beta ships in March", "the end")) == [
        "the cover", "beta ships in March", "the end"]


def test_a_word_hyphenated_at_a_line_end_is_whole(tmp_path):
    two_lines = "we are ship-) Tj 0 -14 Td (ping now"  # ends the first line and starts a second
    assert read(tmp_path, pdf(two_lines)) == ["we are shipping now"]


def test_a_pdf_without_a_letter_or_digit_needs_ocr(tmp_path):  # AC22
    assert reason(tmp_path, pdf("", "--- ...")) == "no text, run ocr on it first"


def test_a_locked_pdf_needs_a_password(tmp_path):  # AC22
    assert reason(tmp_path, LOCKED.read_bytes()) == "needs a password"


def test_a_broken_pdf_is_damaged(tmp_path):  # AC22
    for raw in (pdf("some words here")[:120], b"%PDF-1.4\njunk", b""):  # cut off, junk, empty
        assert reason(tmp_path, raw) == "damaged", raw


def test_a_pdf_with_more_text_than_the_limit_is_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(child, "TEXT_LIMIT", 20)
    assert reason(tmp_path, pdf("twelve chars", "twelve chars")) == "has too much text"
