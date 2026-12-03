"""Review fixes: stream and form walking limits, pictures, passwords and the gaps in the compress/images tests."""

import io
import signal
import zlib
from contextlib import contextmanager
from types import SimpleNamespace
from typing import cast

import pikepdf
import pytest
from commands import run
from pdf import doc, pictures, shrink
from pikepdf import Array, Dictionary, Name
from pikepdf.models import PdfImage
from PIL import Image
from plugkit.cancel import Cancelled, Failure
from test_doc import CancelAfter, ctx_for
from test_phase2 import PW, error, jpeg_bytes, jpeg_page, names


@contextmanager
def deadline(seconds):
    def boom(*_):
        raise TimeoutError(f"still running after {seconds} s")

    old = signal.signal(signal.SIGALRM, boom)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def flate_bomb(megabytes):
    """A small Flate stream that inflates to `megabytes` MB of zeros."""
    c = zlib.compressobj()
    chunk = bytes(1 << 20)
    return b"".join(c.compress(chunk) for _ in range(megabytes)) + c.flush()


def set_image(stream, width, height, space=Name.DeviceRGB):
    stream.Type, stream.Subtype, stream.Width, stream.Height = Name.XObject, Name.Image, width, height
    stream.ColorSpace, stream.BitsPerComponent = space, 8


def image_page(pdf, image, content=b"q 100 0 0 100 0 0 cm /Im0 Do Q"):
    page = pdf.add_blank_page(page_size=(200, 300))
    page.Resources = Dictionary(XObject=Dictionary(Im0=image))
    page.Contents = pdf.make_stream(content)
    return page


class Spy:
    def __init__(self, monkeypatch, owner, name):
        self.calls = 0
        real = getattr(owner, name)

        def wrapper(*a, **k):
            self.calls += 1
            return real(*a, **k)

        monkeypatch.setattr(owner, name, wrapper)


# bug caught (C1): a small Flate stream that inflates to megabytes is decoded as an image
def test_compress_does_not_inflate_an_image_bomb(monkeypatch):
    pdf = pikepdf.new()
    image = pdf.make_stream(flate_bomb(40))
    set_image(image, 10, 10)
    image.Filter = Name.FlateDecode
    image_page(pdf, image)
    decoded = Spy(monkeypatch, PdfImage, "as_pil_image")
    with deadline(20):
        assert shrink.shrink(pdf, "medium", lambda: None) == (0, 1, 0)
    assert decoded.calls == 0


# bug caught (C1): a page content stream that inflates past the limit is parsed
def test_compress_does_not_parse_a_content_stream_bomb(monkeypatch):
    pdf = pikepdf.new()
    image = pdf.make_stream(bytes(300))
    set_image(image, 10, 10)
    page = image_page(pdf, image)
    page.Contents = pdf.make_stream(flate_bomb(40))
    page.Contents.Filter = Name.FlateDecode
    parsed = Spy(monkeypatch, pikepdf, "parse_content_stream")
    with deadline(20):
        assert shrink.shrink(pdf, "medium", lambda: None) == (0, 0, 0)
    assert parsed.calls == 0


# bug caught (C2): nested forms that each draw the next one ten times are walked once per path, not once per form
def test_a_fan_out_form_chain_is_walked_once_per_form():
    pdf = pikepdf.new()
    image = pdf.make_stream(bytes(300))
    set_image(image, 10, 10)
    inner = pdf.make_stream(b"q /Im0 Do Q")
    inner.Type, inner.Subtype, inner.BBox = Name.XObject, Name.Form, Array([0, 0, 1, 1])
    inner.Resources = Dictionary(XObject=Dictionary(Im0=image))
    for _ in range(12):
        outer = pdf.make_stream(b"")
        outer.Type, outer.Subtype, outer.BBox = Name.XObject, Name.Form, Array([0, 0, 1, 1])
        outer.Resources = Dictionary(XObject=Dictionary({f"/F{i}": inner for i in range(10)}))
        inner = outer
    page = pdf.add_blank_page(page_size=(200, 300))
    page.Resources = Dictionary(XObject=Dictionary(Im0=image, F0=inner))
    page.Contents = pdf.make_stream(b"q 100 0 0 100 0 0 cm /Im0 Do Q /F0 Do")
    with deadline(10):
        assert shrink.shrink(pdf, "medium", lambda: None) == (0, 1, 0)  # the image is also drawn in a form: skipped


# bug caught (S5): compress ignores a cancel between pages, so a document of image-less pages runs to the end
def test_cancel_during_compress_leaves_no_file(pdfs, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    ctx = ctx_for(pdfs, out, CancelAfter(2))
    with pytest.raises(Cancelled):
        run.compress("thirty.pdf", "medium", "t", ctx, 100)
    assert list(out.iterdir()) == []


# bug caught (S3): an image without /Width is an internal error instead of being left alone
def test_compress_leaves_an_image_without_a_width_alone():
    pdf = pikepdf.new()
    image = pdf.make_stream(bytes(300))
    set_image(image, 10, 10)
    del image["/Width"]
    image_page(pdf, image)
    assert shrink.shrink(pdf, "medium", lambda: None) == (0, 0, 0)


# bug caught (S6): the recompressed image has the wrong size or turns gray into RGB
def test_a_recompressed_gray_image_stays_gray_at_the_capped_resolution():
    pdf = pikepdf.new()
    data = io.BytesIO()
    Image.open(io.BytesIO(jpeg_bytes((1700, 2200)))).convert("L").save(data, "JPEG", quality=95)
    image = pdf.make_stream(data.getvalue())
    set_image(image, 1700, 2200, Name.DeviceGray)
    image.Filter = Name.DCTDecode
    image_page(pdf, image, b"q 612 0 0 792 0 0 cm /Im0 Do Q")
    assert shrink.shrink(pdf, "medium", lambda: None) == (1, 0, 0)
    pic = PdfImage(image).as_pil_image()
    assert pic.mode == "L" and pic.size == (1275, 1650)  # 200 dpi capped to 150


# bug caught (S6): compress of an encrypted input fails, asks twice or keeps the encryption
def test_compress_of_an_encrypted_scan_writes_an_unencrypted_smaller_file(pdf, tmp_path):
    src = tmp_path / "in"
    src.mkdir()
    scan = pikepdf.new()
    jpeg_page(scan, jpeg_bytes((1700, 2200)), (1700, 2200))
    scan.save(src / "s.pdf", encryption=pikepdf.Encryption(user=PW, owner=PW, aes=True, R=6))
    r = pdf({"action": "compress", "files": ["s.pdf"]}, in_dir=src, answers=[PW])
    assert r.code == 0 and r.outputs == {"file": "s-compressed.pdf"}, r.answer
    assert len(r.forms) == 1
    with pikepdf.open(pdf.out / "s-compressed.pdf") as p:
        assert not p.is_encrypted


# bug caught (S6): cancelling the password form half way through a merge leaves a file
def test_password_cancel_mid_merge(pdf, pdfs):
    r = pdf({"action": "merge", "files": ["a.pdf", "enc.pdf"]}, answers=[None])
    assert r.error_code == -32800 and names(pdf.out) == []


# bug caught (S6): a cancel while images are being built leaves a file behind
def test_cancel_during_images_leaves_no_file(tmp_path):
    src, out = tmp_path / "in", tmp_path / "out"
    src.mkdir()
    out.mkdir()
    for i in range(4):
        Image.new("RGB", (8, 8)).save(src / f"p{i}.png")
    ctx = ctx_for(src, out, CancelAfter(2))
    files = [f"p{i}.png" for i in range(4)]
    with pytest.raises(Cancelled):
        run.write(ctx, "i", lambda: pictures.build(files, ctx, 100, lambda: run.checkpoint(ctx)))
    assert list(out.iterdir()) == []


# bug caught (S6): a picture over 100 million pixels is read instead of refused
def test_images_refuses_a_picture_over_100_million_pixels(pdf, tmp_path):
    src = tmp_path / "in"
    src.mkdir()
    Image.new("L", (10001, 10001)).save(src / "huge.png")
    r = pdf({"action": "images", "files": ["huge.png"]}, in_dir=src)
    assert r.code == 1 and "not a readable image" in error(r) and names(pdf.out) == []


# bug caught (C3): pictures are kept as raw pixels, or stacking them has no bound
def test_pictures_are_flate_compressed_and_their_total_is_capped(pdf, tmp_path):
    src = tmp_path / "in"
    src.mkdir()
    for i in range(3):
        Image.new("RGB", (20, 20), (10, 20, 30)).save(src / f"p{i}.png")  # 1200 raw bytes each
    files = [f"p{i}.png" for i in range(3)]
    r = pdf({"action": "images", "files": files, "out": "ok"}, in_dir=src)
    assert r.code == 0, r.answer
    with pikepdf.open(pdf.out / "ok.pdf") as p:
        stream = next(iter(p.pages[0].get_images().values()))
        assert str(stream.Filter) == "/FlateDecode" and len(stream.read_raw_bytes()) < 1200
        assert PdfImage(cast(pikepdf.Stream, stream)).as_pil_image().getpixel((0, 0)) == (10, 20, 30)
    r = pdf({"action": "images", "files": files, "out": "big"}, in_dir=src, env={"DOCK_PDF_MAX_PICTURE_BYTES": "2500"})
    assert r.code == 1 and "DOCK_PDF_MAX_PICTURE_BYTES=2500" in error(r) and names(pdf.out) == ["ok.pdf"]


# bug caught (S1): 16-bit gray clips to white
def test_a_16_bit_gray_picture_keeps_its_mid_gray(pdf, tmp_path):
    src = tmp_path / "in"
    src.mkdir()
    Image.new("I;16", (4, 4), 32768).save(src / "deep.png")
    r = pdf({"action": "images", "files": ["deep.png"]}, in_dir=src)
    assert r.code == 0, r.answer
    with pikepdf.open(pdf.out / "deep.pdf") as p:
        stream = next(iter(p.pages[0].get_images().values()))
        assert PdfImage(cast(pikepdf.Stream, stream)).as_pil_image().getpixel((0, 0)) == 128


# bug caught (S2): a camera's MPO file is refused as an unsupported format
def test_an_mpo_picture_is_accepted_as_a_jpeg(pdf, tmp_path):
    src = tmp_path / "in"
    src.mkdir()
    im = Image.new("RGB", (8, 8), (200, 0, 0))
    im.save(src / "cam.mpo", "MPO", save_all=True, append_images=[im])
    r = pdf({"action": "images", "files": ["cam.mpo"]}, in_dir=src)
    assert r.code == 0, r.answer


# bug caught (S4): the new password prompt reads like the open prompt, and a restriction warning is misleading
def test_encrypt_titles_its_prompt_and_does_not_warn_about_restrictions(pdf, pdfs):
    r = pdf({"action": "encrypt", "files": ["owner.pdf"]}, answers=[PW])
    assert r.code == 0, r.answer
    assert [f["title"] for f in r.forms] == ["New password for owner.pdf"]
    assert not any("restrictions" in m for m in r.said())


def ask_with(values):
    return SimpleNamespace(ask=lambda kind, params: {"values": values})


# bug caught (nit): a password with a lone surrogate is reported as "no password given"
def test_a_password_that_cannot_be_encoded_gets_its_own_error():
    with pytest.raises(Failure) as e:
        doc.ask_password(ask_with({"password": "\ud800"}), "x.pdf")
    assert "no password given" not in str(e.value) and "password" in str(e.value) and "\ud800" not in str(e.value)


# bug caught (nit): the recovery re-parse asks for a password the user already typed
def test_recovery_reuses_the_accepted_password(pdfs, tmp_path, monkeypatch):
    real = pikepdf.open
    asked = []

    def fake(fh, password="", attempt_recovery=False):
        if password != PW:
            raise pikepdf.PasswordError("password")
        if not attempt_recovery:
            raise pikepdf.PdfError("damaged")
        return real(pdfs / "a.pdf")

    monkeypatch.setattr(doc.pikepdf, "open", fake)
    ctx = ctx_for(pdfs, tmp_path)
    ctx.ask = lambda kind, params: asked.append(params) or {"values": {"password": PW}}
    pdf, recovered = doc.open_recovering("a.pdf", ctx, 100)
    pdf.close()
    assert recovered and len(asked) == 1


# bug caught (nit): a MemoryError while recompressing is counted as a skipped image
def test_a_memory_error_is_not_swallowed(monkeypatch):
    pdf = pikepdf.new()
    image = pdf.make_stream(bytes(300))
    set_image(image, 10, 10)
    image_page(pdf, image)
    monkeypatch.setattr(shrink, "_recompress", lambda *a: (_ for _ in ()).throw(MemoryError()))
    with pytest.raises(MemoryError):
        shrink.shrink(pdf, "medium", lambda: None)
