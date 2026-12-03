"""doc.py and run.py in process: the text-layer scan, the size report, the guards, cancels and leaks."""

import zlib
from types import SimpleNamespace

import pikepdf
import pytest
from commands import run
from pdf import doc
from pikepdf import Array, Dictionary, Name
from plugkit.cancel import Call, Cancelled, Failure


def font(pdf):
    return pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica))


def page_with(pdf, content, *, resources=True):
    page = pdf.add_blank_page(page_size=(200, 300))
    if resources:
        page.Resources = Dictionary(Font=Dictionary(F1=font(pdf)))
    page.Contents = pdf.make_stream(content if isinstance(content, bytes) else content.encode())
    return page


def form(pdf, content, *, inner=None):
    stream = pdf.make_stream(content.encode())
    stream.Type, stream.Subtype, stream.BBox = Name.XObject, Name.Form, Array([0, 0, 100, 100])
    stream.Resources = Dictionary(Font=Dictionary(F1=font(pdf)), XObject=Dictionary(Inner=inner) if inner else Dictionary())
    return stream


# bug caught: a text operator other than Tj/TJ (the quote operators) is not seen as text
@pytest.mark.parametrize("op", ["(x) Tj", "[(x)] TJ", "(x) '", "1 2 (x) \""])
def test_every_text_showing_operator_counts(op):
    pdf = pikepdf.new()
    page_with(pdf, f"BT /F1 12 Tf 10 10 Td {op} ET")
    assert doc.text_layer(pdf) == "yes"


# bug caught: text drawn inside a Form XObject is missed, or forms nested deeper than one level are followed
def test_text_in_a_form_xobject_counts_only_one_level_down():
    pdf = pikepdf.new()
    inner = form(pdf, "BT /F1 12 Tf (x) Tj ET")
    outer = form(pdf, "/Inner Do", inner=inner)
    page = page_with(pdf, "/Fm Do")
    page.Resources = Dictionary(XObject=Dictionary(Fm=form(pdf, "BT /F1 12 Tf (x) Tj ET")))
    assert doc.text_layer(pdf) == "yes"
    page.Resources = Dictionary(XObject=Dictionary(Fm=outer))
    assert doc.text_layer(pdf) == "no"  # the text is two forms deep


# bug caught: /Resources inherited from the /Pages node are ignored, so a text page reads as having none
def test_inherited_resources_are_used():
    pdf = pikepdf.new()
    page = page_with(pdf, "BT /F1 12 Tf (x) Tj ET")
    pdf.Root.Pages.Resources = page.Resources
    del page.obj["/Resources"]
    assert doc.text_layer(pdf) == "yes"


# bug caught: the sample steps by count // 10 and never reaches the last pages
def test_sample_is_spread_from_the_first_page_to_the_last():
    pdf = pikepdf.new()
    for i in range(25):
        page_with(pdf, "BT /F1 12 Tf (x) Tj ET" if i == 24 else "q Q")
    assert doc.text_layer(pdf) == "mixed"
    assert doc.sample_indexes(1) == [0] and doc.sample_indexes(4) == [0, 1, 2, 3]
    assert doc.sample_indexes(25)[0] == 0 and doc.sample_indexes(25)[-1] == 24 and len(doc.sample_indexes(25)) == 10


# bug caught: a content stream that inflates to a huge size is parsed, or counts as no text
def test_a_huge_decoded_stream_is_skipped_and_unknown():
    pdf = pikepdf.new()
    page = page_with(pdf, b"")
    bomb = pdf.make_stream(zlib.compress(b" " * (doc.MAX_STREAM_BYTES + 1) + b"BT (x) Tj ET"))
    bomb.Filter = Name.FlateDecode
    page.Contents = bomb
    assert doc.text_layer(pdf) == "unknown"
    page_with(pdf, "BT /F1 12 Tf (x) Tj ET")
    assert doc.text_layer(pdf) == "yes"  # the unknown page does not count against the readable one


# bug caught: a stream whose declared /Length is over the limit is still read
def test_a_stream_longer_than_the_limit_is_skipped(monkeypatch):
    monkeypatch.setattr(doc, "MAX_STREAM_BYTES", 50)
    pdf = pikepdf.new()
    page_with(pdf, b"BT /F1 12 Tf (" + b"x" * 100 + b") Tj ET")
    assert doc.text_layer(pdf) == "unknown"


# bug caught: the reported size ignores /Rotate (also inherited) and /UserUnit
def test_size_applies_rotate_and_user_unit():
    pdf = pikepdf.new()
    page = page_with(pdf, "q Q")
    assert (doc.describe(pdf)["width_pt"], doc.describe(pdf)["height_pt"]) == (200, 300)
    pdf.Root.Pages.Rotate = 90  # inherited by the page
    assert (doc.describe(pdf)["width_pt"], doc.describe(pdf)["height_pt"]) == (300, 200)
    page.obj["/Rotate"] = 180
    assert (doc.describe(pdf)["width_pt"], doc.describe(pdf)["height_pt"]) == (200, 300)
    page.obj["/UserUnit"] = 2
    facts = doc.describe(pdf)
    assert (facts["width_pt"], facts["height_pt"]) == (400, 600)
    assert facts["width_mm"] == round(400 * 25.4 / 72, 1)


# bug caught: control and bidi/format characters reach the terminal in metadata
def test_clean_removes_control_and_format_characters():
    assert doc.clean("Ti\x07tle‮x​") == "Ti tlex"
    pdf = pikepdf.new()
    page_with(pdf, "q Q")
    pdf.docinfo["/Title"] = "Ti\x1b[31mtle‮"
    assert "\x1b" not in doc.describe(pdf)["title"] and "‮" not in doc.describe(pdf)["title"]


# bug caught: the size check stats the path again, so the file checked is not the file parsed
def test_open_checks_the_size_of_the_opened_file_not_the_path(pdfs, tmp_path, monkeypatch):
    ctx = SimpleNamespace(in_dir=str(pdfs), work=None, cwd=str(tmp_path), call=Call())

    real_stat = doc.os.stat

    def no_stat(path, *a, **k):
        if str(path).endswith("a.pdf"):
            raise AssertionError("stat by path")
        return real_stat(path, *a, **k)

    monkeypatch.setattr(doc.os, "stat", no_stat)
    with doc.open_pdf("a.pdf", ctx, 100) as pdf:
        assert len(pdf.pages) == 2
    monkeypatch.setenv("DOCK_PDF_MAX_BYTES", "100")
    with pytest.raises(Failure, match="DOCK_PDF_MAX_BYTES=100"):
        doc.open_pdf("a.pdf", ctx, 100)


def ctx_for(pdfs, cwd, call=None):
    return SimpleNamespace(in_dir=str(pdfs), work=None, cwd=str(cwd), call=call or Call())


class CancelAfter(Call):
    """A call that reports a cancel from its n-th check on."""

    def __init__(self, n):
        super().__init__()
        self.n = n

    def cancelled(self):
        self.n -= 1
        return self.n < 0


# bug caught: a cancel in the middle of a split leaves the half-filled folder behind
def test_cancel_during_split_leaves_no_folder(pdfs, tmp_path):
    with pytest.raises(Cancelled):
        run.split("five.pdf", 1, ctx_for(pdfs, tmp_path, CancelAfter(8)), 100)
    assert list(tmp_path.iterdir()) == []


# bug caught: a cancel in the middle of a merge leaves a file or part behind
def test_cancel_during_merge_leaves_no_file(pdfs, tmp_path):
    ctx = ctx_for(pdfs, tmp_path, CancelAfter(6))
    with pytest.raises(Cancelled):
        run.write(ctx, "m", lambda: run.merge(["five.pdf", "five.pdf"], ctx, 100))
    assert list(tmp_path.iterdir()) == []


# bug caught: the result document of merge/pages is not closed when the build fails
def test_the_result_document_is_closed_when_the_build_fails(pdfs, tmp_path, monkeypatch):
    made = []
    real = pikepdf.new

    def spy():
        pdf = real()
        close = pdf.close
        pdf.__dict__.update(closed=False, close=lambda: (pdf.__dict__.update(closed=True), close())[1])
        made.append(pdf)
        return pdf

    monkeypatch.setattr(pikepdf, "new", spy)
    monkeypatch.setenv("DOCK_PDF_MAX_PAGES", "4")
    ctx = ctx_for(pdfs, tmp_path)
    with pytest.raises(Failure):
        run.merge(["a.pdf", "b.pdf"], ctx, 4)  # 2 + 3 pages
    with pytest.raises(Failure):
        run.pages("five.pdf", "9", ctx, 100)
    assert len(made) == 2 and all(p.__dict__["closed"] for p in made)


# bug caught: an input with only an owner password opens but the output drops its restrictions without a word
def test_owner_only_input_is_flagged(pdfs, tmp_path, capsys):
    run.edit_pdf("owner.pdf", ctx_for(pdfs, tmp_path), 100).close()
    assert "owner.pdf had owner restrictions (printing/copying); the new file has none" in capsys.readouterr().out
    run.edit_pdf("a.pdf", ctx_for(pdfs, tmp_path), 100).close()
    assert capsys.readouterr().out == ""

