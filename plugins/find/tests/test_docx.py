"""Word text, read by the real child process."""

import io
import zipfile

import pytest
from plugkit.cancel import Call

from files.skip import Skip
from work import child

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
STYLES = (f'<w:styles xmlns:w="{W}">'
          '<w:style w:styleId="H1"><w:name w:val="heading 1"/></w:style>'
          '<w:style w:styleId="T"><w:name w:val="Title"/></w:style>'
          '<w:style w:styleId="Part"><w:name w:val="Part"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr></w:style>'
          "</w:styles>")


def p(text, style=None, extra=""):
    props = f'<w:pStyle w:val="{style}"/>' if style else ""
    return f"<w:p><w:pPr>{props}{extra}</w:pPr><w:r><w:t>{text}</w:t></w:r></w:p>"


def document(body, prolog=""):
    mc = "http://schemas.openxmlformats.org/markup-compatibility/2006"
    return f'{prolog}<w:document xmlns:w="{W}" xmlns:mc="{mc}"><w:body>{body}</w:body></w:document>'


def docx(body="", prolog="", parts=None, method=zipfile.ZIP_DEFLATED):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", method) as z:
        for name, text in (parts or {"word/document.xml": document(body, prolog),
                                     "word/styles.xml": STYLES}).items():
            z.writestr(name, text)
    return out.getvalue()


def read(tmp_path, raw):
    path = tmp_path / "a.docx"
    path.write_bytes(raw)
    return child.extract("docx", str(path), Call())


def reason(tmp_path, raw):
    with pytest.raises(Skip) as caught:
        read(tmp_path, raw)
    return str(caught.value)


def test_table_cells_are_read_in_order_under_their_heading(tmp_path):  # AC24
    cells = "".join(f"<w:tc>{p(text)}</w:tc>" for text in ("rent", "900"))
    body = p("Intro") + p("Costs", "H1") + f"<w:tbl><w:tr>{cells}</w:tr></w:tbl>"
    assert read(tmp_path, docx(body)) == [["", "Intro"], ["Costs", "rent"], ["Costs", "900"]]


def test_title_and_outline_levels_are_headings(tmp_path):  # R19
    body = (p("Plan", "T") + p("one") + p("Scope", "Part") + p("two")
            + p("Dates", extra='<w:outlineLvl w:val="0"/>') + p("three")
            + p("not a heading", extra='<w:outlineLvl w:val="9"/>'))  # 9 is Word's "body text"
    assert read(tmp_path, docx(body)) == [
        ["Plan", "one"], ["Scope", "two"], ["Dates", "three"], ["Dates", "not a heading"]]


def test_a_heading_with_no_text_under_it_is_kept(tmp_path):
    body = p("Report", "T") + p("Costs", "H1") + p("rent") + p("End", "H1")
    assert read(tmp_path, docx(body)) == [["Report", ""], ["Costs", "rent"], ["End", ""]]
    assert read(tmp_path, docx(p("Only a heading", "H1"))) == [["Only a heading", ""]]


def test_tabs_and_breaks_are_spaces_and_a_text_box_is_read_once(tmp_path):
    runs = "<w:r><w:t>a</w:t><w:tab/><w:t>b</w:t><w:br/><w:t>c</w:t></w:r>"
    tab_stops = '<w:pPr><w:tabs><w:tab w:val="left" w:pos="720"/></w:tabs></w:pPr>'
    box = f"<w:txbxContent>{p('boxed')}</w:txbxContent>"
    twice = f"<w:r><mc:AlternateContent><mc:Choice>{box}</mc:Choice><mc:Fallback>{box}</mc:Fallback></mc:AlternateContent></w:r>"
    assert read(tmp_path, docx(f"<w:p>{tab_stops}{runs}{twice}</w:p>")) == [["", "boxed"], ["", "a b c"]]


def test_a_zip_bomb_stops_at_the_expanded_limit(tmp_path):  # AC25
    path = tmp_path / "bomb.docx"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        with z.open("word/document.xml", "w") as part:
            part.write(document(p("words"))[: -len("</w:body></w:document>")].encode())
            for _ in range(201):
                part.write(b" " * 1_000_000)
            part.write(b"</w:body></w:document>")
    assert path.stat().st_size < 1_000_000
    with pytest.raises(Skip) as caught:
        child.extract("docx", str(path), Call())
    assert str(caught.value) == "has too much text"


def test_many_tiny_paragraphs_count_as_more_than_their_letters(tmp_path, monkeypatch):
    monkeypatch.setattr(child, "TEXT_LIMIT", 1000)
    assert reason(tmp_path, docx(p("a") * 30)) == "has too much text"


def test_moved_away_and_deleted_text_is_left_out_and_a_hard_hyphen_is_kept(tmp_path):
    runs = ("<w:moveFrom><w:r><w:t>old place </w:t></w:r></w:moveFrom>"
            "<w:r><w:t>e</w:t><w:noBreakHyphen/><w:t>mail co</w:t><w:softHyphen/><w:t>op</w:t></w:r>"
            "<w:del><w:r><w:delText>gone</w:delText><w:noBreakHyphen/></w:r></w:del>")
    assert read(tmp_path, docx(f"<w:p>{runs}</w:p>")) == [["", "e-mail coop"]]


def test_an_external_reference_is_not_followed(tmp_path):  # AC25
    secret = tmp_path / "secret.txt"
    secret.write_text("PLANTED-SECRET")
    link = f'<Relationships><Relationship Id="r1" Target="{secret.as_uri()}" TargetMode="External"/></Relationships>'
    parts = {"word/document.xml": document(p("words")), "word/_rels/document.xml.rels": link}
    assert read(tmp_path, docx(parts=parts)) == [["", "words"]]
    entity = f'<!DOCTYPE w:document [<!ENTITY x SYSTEM "{secret.as_uri()}">]>'
    assert reason(tmp_path, docx(p("&x;"), prolog=entity)) == "damaged"


def encrypted_flag(raw):
    """`raw` with the "encrypted" bit set in every central directory entry."""
    out = bytearray(raw)
    at = out.find(b"PK\x01\x02")
    while at >= 0:
        out[at + 8] |= 1
        at = out.find(b"PK\x01\x02", at + 4)
    return bytes(out)


def test_a_locked_word_file_needs_a_password(tmp_path):  # AC25
    office = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(504)
    for raw in (office, encrypted_flag(docx(p("words")))):  # Office's encryption, a zip's
        assert reason(tmp_path, raw) == "needs a password", raw[:4]


def test_a_broken_word_file_is_damaged(tmp_path):  # AC25
    broken = {
        "no zip": b"not a zip",
        "cut off": docx(p("words"))[:200],
        "no document part": docx(parts={"other.xml": "<a/>"}),
        "bad XML": docx("<w:p>"),  # does not close
        "bzip2": docx(p("words"), method=zipfile.ZIP_BZIP2),  # Word never does; its blocks have no size bound
    }
    for name, raw in broken.items():
        assert reason(tmp_path, raw) == "damaged", name


def test_a_word_file_without_words_has_no_text(tmp_path):
    assert reason(tmp_path, docx(p("  ") + p("---"))) == "no text"
