"""End to end: passwords (decrypt, encrypt, any action), compress and images."""

import io
import json
import random
from typing import cast

import pikepdf
import pytest
from conftest import labels, text_pdf
from pikepdf import Dictionary, Name
from pikepdf.models import PdfImage
from PIL import Image, ImageDraw

USAGE = -32602
PW = "Zq7!hunter2-pw"


def error(r):
    return (r.said("error") or [r.answer.get("error", {}).get("message", "")])[0]


def names(out):
    return sorted(p.name for p in out.iterdir())


def jpeg_bytes(size, quality=92, seed=0):
    """A smooth picture with a few hard edges, like a scan: big as a JPEG at high quality, small once downsampled."""
    rnd = random.Random(seed)
    im = Image.linear_gradient("L").resize(size).convert("RGB")
    draw = ImageDraw.Draw(im)
    for _ in range(60):
        x, y = rnd.randrange(size[0]), rnd.randrange(size[1])
        draw.line((x, y, x + rnd.randrange(300), y + rnd.randrange(300)), fill=(rnd.randrange(256),) * 3, width=3)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def jpeg_page(pdf, data, size, page_size=(612, 792), extra=None):
    page = pdf.add_blank_page(page_size=page_size)
    image = pdf.make_stream(data)
    image.Type, image.Subtype, image.Width, image.Height = Name.XObject, Name.Image, *size
    image.ColorSpace, image.BitsPerComponent, image.Filter = Name.DeviceRGB, 8, Name.DCTDecode
    for key, value in (extra or {}).items():
        image[key] = value
    page.Resources = Dictionary(XObject=Dictionary(Im0=image))
    page.Contents = pdf.make_stream(f"q {page_size[0]} 0 0 {page_size[1]} 0 0 cm /Im0 Do Q".encode())
    return image


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("media")
    scan = pikepdf.new()
    for i in range(20):
        jpeg_page(scan, jpeg_bytes((1700, 2200), seed=i), (1700, 2200))
    scan.save(d / "scan.pdf")
    masked = pikepdf.new()
    image = jpeg_page(masked, jpeg_bytes((1700, 2200)), (1700, 2200))
    image.SMask = masked.make_stream(bytes([255]) * 4)
    image.SMask.Type, image.SMask.Subtype, image.SMask.Width, image.SMask.Height = Name.XObject, Name.Image, 2, 2
    image.SMask.ColorSpace, image.SMask.BitsPerComponent = Name.DeviceGray, 8
    jpeg_page(masked, jpeg_bytes((1700, 2200), seed=1), (1700, 2200))
    masked.save(d / "masked.pdf")
    text_pdf(d / "text.pdf", ["T1", "T2"])
    with pikepdf.open(d / "text.pdf") as pdf:  # already as small as compress makes it
        pdf.save(d / "packed.pdf", compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)
    with pikepdf.open(d / "text.pdf") as pdf:
        pdf.save(d / "enc.pdf", encryption=pikepdf.Encryption(user=PW, owner=PW + "o", aes=True, R=6))
    tilted = Image.new("RGB", (40, 20), (200, 30, 30))  # wide; EXIF orientation 6 makes it tall
    exif = Image.Exif()
    exif[0x0112] = 6
    tilted.save(d / "tilted.jpg", exif=exif)
    Image.new("RGB", (30, 10), (0, 0, 255)).save(d / "plain.jpg")
    rgba = Image.new("RGBA", (8, 8), (255, 0, 0, 0))  # fully transparent
    rgba.save(d / "clear.png")
    Image.new("P", (4, 4)).save(d / "pal.gif")
    Image.new("CMYK", (6, 6), (0, 0, 0, 0)).save(d / "cmyk.jpg")
    return d


# bug caught: the password prompt is wrong (not secret, wrong title), or decrypt leaves the file encrypted
def test_decrypt_asks_a_secret_password_and_writes_an_unencrypted_copy(pdf, media):
    r = pdf({"action": "decrypt", "files": ["enc.pdf"]}, in_dir=media, answers=[PW])
    assert r.code == 0 and r.outputs == {"file": "enc-decrypted.pdf"}, r.answer
    [form] = r.forms
    assert form["title"] == "Password for enc.pdf"
    assert form["fields"] == [{"name": "password", "label": "Password", "type": "text", "secret": True}]
    out = pdf.out / "enc-decrypted.pdf"
    with pikepdf.open(out) as p:  # no password given: it opens
        assert not p.is_encrypted
    assert labels(out) == ["T1", "T2"]


# bug caught: only some actions ask for the password
def test_any_action_asks_for_a_password_when_the_input_needs_one(pdf, media):
    r = pdf({"action": "pages", "files": ["enc.pdf", "2"]}, in_dir=media, answers=[PW])
    assert r.code == 0 and labels(pdf.out / "enc-pages.pdf") == ["T2"]
    r = pdf({"action": "info", "files": ["enc.pdf"]}, in_dir=media, answers=[PW])
    assert r.code == 0 and r.outputs["info"]["encrypted"] is True


# bug caught: a wrong password is retried forever, or not retried at all, or leaves a file behind
def test_a_wrong_password_is_asked_again_up_to_three_times(pdf, media):
    r = pdf({"action": "decrypt", "files": ["enc.pdf"]}, in_dir=media, answers=["no1", "no2", "no3", PW])
    assert r.code == 1 and len(r.forms) == 3 and "wrong password" in error(r)
    assert names(pdf.out) == []
    r = pdf({"action": "decrypt", "files": ["enc.pdf"]}, in_dir=media, answers=["no1", PW])
    assert r.code == 0 and len(r.forms) == 2


# bug caught: a cancelled form is treated as an empty password, or the run goes on
def test_a_cancelled_form_cancels_the_run(pdf, media):
    r = pdf({"action": "decrypt", "files": ["enc.pdf"]}, in_dir=media, answers=[None])
    assert r.error_code == -32800 and names(pdf.out) == []
    r = pdf({"action": "decrypt", "files": ["enc.pdf"]}, in_dir=media, answers=[""])
    assert r.code == 1 and "no password given" in error(r) and names(pdf.out) == []


# bug caught: decrypt of a file that is not encrypted silently copies it
def test_decrypt_refuses_a_file_that_is_not_encrypted(pdf, media):
    r = pdf({"action": "decrypt", "files": ["text.pdf"]}, in_dir=media)
    assert r.code == 1 and "not encrypted" in error(r) and names(pdf.out) == [] and not r.forms


# bug caught: encrypt uses a weak scheme, no user password, or accepts a typo in the confirmation
def test_encrypt_asks_twice_and_the_result_needs_the_password(pdf, media):
    r = pdf({"action": "encrypt", "files": ["text.pdf"]}, in_dir=media, answers=[PW])
    assert r.code == 0 and r.outputs == {"file": "text-encrypted.pdf"}, r.answer
    [form] = r.forms
    assert [(f["name"], f["secret"]) for f in form["fields"]] == [("password", True), ("confirm", True)]
    out = pdf.out / "text-encrypted.pdf"
    with pytest.raises(pikepdf.PasswordError):
        pikepdf.open(out)
    with pikepdf.open(out, password=PW) as p:
        assert p.encryption.R == 6 and p.encryption.bits == 256 and len(p.pages) == 2
    r = pdf({"action": "encrypt", "files": ["text.pdf"]}, in_dir=media,
            answers=[{"password": PW, "confirm": PW + "x"}])
    assert r.code == 1 and "do not match" in error(r) and names(pdf.out) == ["text-encrypted.pdf"]


# bug caught: a password appears in a log line, an error, a result or the output of any action
def test_a_password_never_appears_in_anything_the_plugin_sends(pdf, media):
    runs = [
        ({"action": "decrypt", "files": ["enc.pdf"]}, [PW + "bad", PW]),
        ({"action": "decrypt", "files": ["enc.pdf"]}, [PW + "bad"] * 3),
        ({"action": "encrypt", "files": ["text.pdf"], "out": "e1"}, [PW]),
        ({"action": "encrypt", "files": ["text.pdf"], "out": "e2"}, [{"password": PW, "confirm": PW + "x"}]),
        ({"action": "merge", "files": ["enc.pdf", "text.pdf"]}, [PW]),
    ]
    for inputs, answers in runs:
        r = pdf(inputs, in_dir=media, answers=answers)
        sent = r.raw + json.dumps(r.answer)
        assert PW not in sent and PW + "bad" not in sent and "hunter2" not in sent, inputs
    # the password is not in any output file name either
    assert all("hunter2" not in n for n in names(pdf.out))


def _images(path):
    with pikepdf.open(path) as p:
        return [(("/SMask" in o), int(o.Width), int(o.Height))
                for o in p.objects if isinstance(o, pikepdf.Stream) and o.get("/Subtype") == "/Image"]


# bug caught: compress leaves a scan as big as it was, or loses pages
def test_compress_shrinks_a_scanned_pdf_and_keeps_the_pages(pdf, media):
    before = (media / "scan.pdf").stat().st_size
    r = pdf({"action": "compress", "files": ["scan.pdf"]}, in_dir=media)
    assert r.code == 0 and r.outputs == {"file": "scan-compressed.pdf"}, r.answer
    out = pdf.out / "scan-compressed.pdf"
    assert out.stat().st_size < before * 0.5
    with pikepdf.open(out) as p:
        assert len(p.pages) == 20
    high = pdf({"action": "compress", "files": ["scan.pdf"], "quality": "high", "out": "hq"}, in_dir=media)
    low = pdf({"action": "compress", "files": ["scan.pdf"], "quality": "low", "out": "lq"}, in_dir=media)
    assert high.code == low.code == 0
    assert (pdf.out / "lq.pdf").stat().st_size < (pdf.out / "hq.pdf").stat().st_size


# bug caught: an image with a mask is altered, or the skip is not reported
def test_compress_skips_masked_images_and_says_so(pdf, media):
    r = pdf({"action": "compress", "files": ["masked.pdf"]}, in_dir=media)
    assert r.code == 0, r.answer
    out = pdf.out / "masked-compressed.pdf"
    images = _images(out)
    masked = [i for i in images if i[0]]
    assert len(masked) == 1 and masked[0][1:] == (1700, 2200)  # untouched
    assert any("skipped 1" in m for m in r.said("info"))
    assert any(i[1] < 1700 for i in images if not i[0])  # the unmasked page was downsampled


# bug caught: a result that is not smaller replaces or is written next to the input
def test_compress_writes_nothing_when_the_result_is_not_smaller(pdf, media):
    r = pdf({"action": "compress", "files": ["packed.pdf"]}, in_dir=media)
    assert r.code == 0 and r.outputs == {"file": None} and names(pdf.out) == []
    assert any("no smaller" in m for m in r.said())


# bug caught: --quality accepted with a nonsense value, or on another action
def test_quality_is_checked(pdf, pdfs):
    r = pdf({"action": "compress", "files": ["a.pdf"], "quality": "ultra"})
    assert r.error_code == USAGE and "quality" in error(r)
    r = pdf({"action": "merge", "files": ["a.pdf", "b.pdf"], "quality": "low"})
    assert r.error_code == USAGE and "--quality applies to compress" in error(r)


# bug caught: the one-file actions take several files
@pytest.mark.parametrize("action", ["compress", "decrypt", "encrypt"])
def test_one_file_actions_refuse_other_counts(pdf, pdfs, action):
    r = pdf({"action": action, "files": ["a.pdf", "b.pdf"]})
    assert r.error_code == USAGE and f"{action} takes exactly one file" in error(r)


# bug caught: EXIF orientation ignored, transparency turned black, gif accepted, page order lost
def test_images_become_pages_in_order_upright_and_flattened_on_white(pdf, media):
    r = pdf({"action": "images", "files": ["plain.jpg", "tilted.jpg", "clear.png", "cmyk.jpg"], "out": "album"},
            in_dir=media)
    assert r.code == 0 and r.outputs == {"file": "album.pdf"}, r.answer
    with pikepdf.open(pdf.out / "album.pdf") as p:
        sizes = [(float(pg.mediabox[2]), float(pg.mediabox[3])) for pg in p.pages]
        assert sizes == [(30, 10), (20, 40), (8, 8), (6, 6)]  # the tilted one is tall: 72 dpi, upright
        flat = PdfImage(cast(pikepdf.Stream, next(iter(p.pages[2].get_images().values())))).as_pil_image().convert("RGB")
        assert flat.getpixel((0, 0)) == (255, 255, 255)
        cmyk = next(iter(p.pages[3].get_images().values()))
        assert str(cmyk.ColorSpace) == "/DeviceCMYK" and str(cmyk.Filter) == "/DCTDecode"


def test_images_refuses_a_gif_and_a_non_image_and_writes_nothing(pdf, media):
    r = pdf({"action": "images", "files": ["plain.jpg", "pal.gif"]}, in_dir=media)
    assert r.code == 1 and "gif" in error(r).lower() and names(pdf.out) == []
    r = pdf({"action": "images", "files": ["text.pdf"]}, in_dir=media)
    assert r.code == 1 and "not a supported image" in error(r) and names(pdf.out) == []
