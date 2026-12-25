"""Opening an image of any supported format: upright, in a plain mode, and refused when it can't be used."""

import io
import struct
import unittest
import zlib
from unittest import mock

import pillow_heif
from PIL import Image, ImageCms, PngImagePlugin

from image import load
from image.errors import Refused

pillow_heif.register_heif_opener()

FORMATS = {"HEIC": "HEIF", "JPEG": "JPEG", "PNG": "PNG", "WEBP": "WEBP", "TIFF": "TIFF", "AVIF": "AVIF"}
RED, GREEN, BLUE, GRAY = (220, 30, 30), (30, 200, 30), (30, 30, 220), (128, 128, 128)
SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
XMP = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><a>secret</a></x:xmpmeta>'
STORED_AS = {  # rotation mark -> how the upright picture is turned to be stored under it
    1: None, 2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180, 4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE, 6: Image.Transpose.ROTATE_90, 7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_270,
}


def saved(img, format, **options):
    out = io.BytesIO()
    img.save(out, format, **options)
    return out.getvalue()


def quarters():
    """64x32, red and green on top, blue and gray below."""
    img = Image.new("RGB", (64, 32))
    for at, colour in (((0, 0), RED), ((32, 0), GREEN), ((0, 16), BLUE), ((32, 16), GRAY)):
        img.paste(colour, (*at, at[0] + 32, at[1] + 16))
    return img


def png(width, height, depth, colour, rows=b"", *chunks):
    parts = [(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, colour, 0, 0, 0)), *chunks,
             (b"IDAT", zlib.compress(rows)), (b"IEND", b"")]
    return b"\x89PNG\r\n\x1a\n" + b"".join(
        struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data)) for kind, data in parts)


def tiff(order, bits, photometric, pixels, kind=1):
    """One row of gray pixels, all of the same value, with the tags Pillow won't write."""
    count = len(pixels) * 8 // bits
    tags = ((256, 4, count), (257, 4, 1), (258, 3, bits), (259, 3, 1), (262, 3, photometric), (273, 4, 8 + 2 + 9 * 12 + 4),
            (277, 3, 1), (279, 4, len(pixels)), (339, 3, kind))
    data = (b"II*\0" if order == "<" else b"MM\0*") + struct.pack(order + "IH", 8, len(tags))
    for tag, size, value in tags:
        data += struct.pack(order + "HHI", tag, size, 1) + struct.pack(order + ("HH" if size == 3 else "I"), value, *[0] * (size == 3))
    return data + bytes(4) + pixels


def linear_gray():
    """A colour profile for gray whose values are the light itself: 90 looks like 160 in sRGB."""
    white = b"XYZ " + struct.pack(">4x3i", 63190, 65536, 54061)
    curve = b"curv" + struct.pack(">4xIH2x", 1, 256)
    head = struct.pack(">I4xI", 128 + 4 + 24 + len(white + curve), 0x02100000) + b"mntrGRAYXYZ " + bytes(12) + b"acsp" + bytes(28)
    head = (head + white[8:]).ljust(128, b"\0")
    return head + struct.pack(">I4sII4sII", 2, b"wtpt", 156, 20, b"kTRC", 176, 16) + white + curve


def exif_with(**tags):
    exif = Image.Exif()
    exif[0x010F] = "MakerName"
    exif.get_ifd(0x8769)[0x9003] = "2031:02:03 04:05:06"
    exif.get_ifd(0x8825).update({1: "N", 2: (12.0, 34.0, 56.0)})
    for tag, value in tags.items():
        exif[int(tag[1:])] = value
    return exif.tobytes()  # Pillow's TIFF and HEIC writers lose parts of an Exif object


class Loading(unittest.TestCase):
    def read(self, data):
        return load.read(io.BytesIO(data))

    def refused(self, data, code, *ways):
        for way in ways or (load.read, load.header):
            with self.assertRaises(Refused) as caught:
                way(io.BytesIO(data))
            self.assertEqual(caught.exception.code, code, way.__name__)

    def near(self, pixel, colour, within=25):
        self.assertTrue(all(abs(a - b) <= within for a, b in zip(pixel, colour)), f"{pixel} is not {colour}")

    # Catches a format that isn't opened or is named after Pillow's name for it.
    def test_each_format_is_read_under_its_own_name(self):
        for name, pillow in FORMATS.items():
            with self.subTest(name):
                data = saved(quarters(), pillow)
                loaded, header = self.read(data), load.header(io.BytesIO(data))
                self.assertEqual((loaded.format, loaded.img.size, loaded.img.mode), (name, (64, 32), "RGB"))
                self.assertEqual((header.format, header.width, header.height), (name, 64, 32))
                self.assertEqual((loaded.notes, loaded.profile, loaded.xmp), ([], None, None))

    # Catches a picture turned twice (HEIC, TIFF) or not at all, and a size shown as stored.
    def test_every_rotation_mark_gives_an_upright_picture_in_every_format(self):
        for name, pillow in FORMATS.items():
            for mark, turn in STORED_AS.items():
                with self.subTest(name, mark=mark):
                    img = quarters() if turn is None else quarters().transpose(turn)
                    data = saved(img, pillow, exif=exif_with(_274=mark))
                    loaded, header = self.read(data), load.header(io.BytesIO(data))
                    self.assertEqual((header.width, header.height), (64, 32))
                    self.assertEqual(loaded.img.size, (64, 32))
                    for at, colour in (((8, 6), RED), ((56, 6), GREEN), ((8, 26), BLUE), ((56, 26), GRAY)):
                        self.near(loaded.img.getpixel(at), colour)
                    self.assertEqual(loaded.exif.get(274, 1), 1)
        # An XMP mark doesn't count in an AVIF, and in a HEIC the decoder has followed it. A JPEG whose EXIF can be read
        # but not written again (a resolution unit of the wrong type) is a good picture.
        on_its_side = quarters().transpose(Image.Transpose.ROTATE_90)
        odd = b"II*\0" + struct.pack("<IHHHIHHHHIHHI", 8, 2, 274, 3, 1, 6, 0, 296, 1, 1, 2, 0, 0)
        for name, data in (
            ("AVIF", saved(quarters(), "AVIF", xmp=b'<a tiff:Orientation="6"/>')),
            ("HEIC", saved(on_its_side, "HEIF", xmp=b"<tiff:Orientation>6 </tiff:Orientation>")),
            ("JPEG", saved(on_its_side, "JPEG", exif=b"Exif\0\0" + odd)),
        ):
            with self.subTest(name, mark="told in an odd way"):
                loaded, header = self.read(data), load.header(io.BytesIO(data))
                self.assertEqual((loaded.img.size, (header.width, header.height)), ((64, 32), (64, 32)))
                self.near(loaded.img.getpixel((8, 6)), RED)

    # Catches a profile that is lost, or one that is kept for pixels it doesn't describe, and colours that are described
    # without a profile and change without a word.
    def test_a_profile_is_kept_only_when_it_fits_the_pixels(self):
        for name, pillow in FORMATS.items():
            with self.subTest(name):
                self.assertEqual(self.read(saved(quarters(), pillow, icc_profile=SRGB)).profile, SRGB)
        self.assertIsNone(self.read(saved(quarters().convert("L"), "JPEG", icc_profile=SRGB)).profile)

        def described(primaries, transfer):
            avif = saved(quarters(), "AVIF")
            self.assertIn(b"nclx\0\1\0\x0d", avif)
            return {"HEIC": saved(quarters(), "HEIF", color_primaries=primaries, transfer_characteristics=transfer),
                    "AVIF": avif.replace(b"nclx\0\1\0\x0d", b"nclx" + struct.pack(">HH", primaries, transfer)),
                    "PNG": png(1, 1, 8, 2, bytes(4), (b"cICP", bytes([primaries, transfer, 0, 1])))}

        for name, data in described(12, 13).items():
            with self.subTest(name, colours="Display P3"):
                loaded = self.read(data)
                self.assertEqual(loaded.notes, [])
                self.near(load.to_srgb(Image.new("RGB", (1, 1), (234, 51, 35)), loaded.profile).getpixel((0, 0)), (255, 0, 0), 2)
        gamma, primaries = (b"gAMA", struct.pack(">I", 100_000)), (31270, 32900, 64000, 33000, 30000, 60000, 15000, 6000)
        chroma, adobe = ((b"cHRM", struct.pack(">8I", *points)) for points in (primaries, (*primaries[:4], 21000, 71000, 15000, 6000)))
        for name, data, notes in (
            *((name, data, []) for name, data in described(1, 1).items()),
            *((name, data, ["colour"]) for name, data in described(9, 16).items()),
            *((name, data, ["colour"]) for name, data in described(1, 18).items()),
            ("gamma", png(1, 1, 8, 2, bytes(4), gamma), ["colour"]),
            ("primaries", png(1, 1, 8, 2, bytes(4), adobe), ["colour"]),
            ("as sRGB", png(1, 1, 8, 2, bytes(4), (b"gAMA", struct.pack(">I", 45455)), chroma), []),
            ("overruled", png(1, 1, 8, 2, bytes(4), gamma, (b"sRGB", b"\0")), []),
        ):
            with self.subTest(name, notes=notes):
                loaded = self.read(data)
                self.assertEqual((loaded.notes, loaded.profile), (notes, None))

        gray = linear_gray()
        palette = Image.new("P", (4, 4), 1)  # a profile for gray doesn't count in one, as macOS has it too
        palette.putpalette([0, 0, 0, 90, 90, 90])
        for name, data, alpha in (
            ("gray", saved(Image.new("L", (4, 4), 90), "PNG", icc_profile=gray), None),
            ("gray and alpha", saved(Image.new("LA", (4, 4), (90, 77)), "PNG", icc_profile=gray), 77),
            ("see-through gray", saved(Image.new("L", (4, 4), 90), "PNG", icc_profile=gray, transparency=90), 0),
            ("gray palette", saved(palette, "PNG", icc_profile=gray, transparency=b"\xff\x4d"), 77),
            ("gray palette in a TIFF", saved(palette, "TIFF", icc_profile=gray), None),
        ):
            with self.subTest(name):
                loaded = self.read(data)
                if "palette" in name:
                    self.assertEqual((loaded.profile, loaded.notes), (None, []))
                    self.assertEqual(loaded.img.convert("RGBA").getpixel((0, 0)), (90, 90, 90, alpha or 255))
                elif alpha is None:
                    self.assertEqual((loaded.img.mode, loaded.profile), ("L", gray))
                else:
                    self.assertEqual((loaded.img.mode, loaded.profile, loaded.notes), ("RGBA", None, []))
                    self.near(loaded.img.getpixel((0, 0)), (160, 160, 160, alpha), 2)

    # Catches metadata left on the image, which Pillow would copy into a new file, and a kept file-backed image,
    # which the AVIF writer would rewind to another picture.
    def test_the_image_carries_nothing_of_the_file(self):
        for name, pillow in FORMATS.items():
            with self.subTest(name):
                options = {"comment": b"a comment"} if name == "JPEG" else {}
                loaded = self.read(saved(quarters(), pillow, icc_profile=SRGB, exif=exif_with(), **options))
                self.assertEqual(loaded.img.info, {})
                self.assertIs(type(loaded.img), Image.Image)

    # Catches metadata that isn't handed over, and TIFF's own layout tags passed off as a photo's EXIF.
    def test_exif_and_xmp_are_handed_over(self):
        for name, pillow in FORMATS.items():
            with self.subTest(name):
                options = {"exif": exif_with()}
                if name == "PNG":
                    options["pnginfo"] = info = PngImagePlugin.PngInfo()
                    info.add_itxt("XML:com.adobe.xmp", XMP.decode())
                elif name == "TIFF":
                    options["exif"] = exif_with(_700=XMP)
                else:
                    options["xmp"] = XMP
                data = saved(quarters(), pillow, **options)
                for got in (self.read(data), load.header(io.BytesIO(data))):
                    self.assertEqual(got.xmp, XMP)
                    self.assertEqual(got.exif[0x010F], "MakerName")
                    self.assertEqual(got.exif.get_ifd(0x8769)[0x9003], "2031:02:03 04:05:06")
                    self.assertEqual(got.exif.get_ifd(0x8825)[1], "N")
                    kept = Image.Exif()
                    kept.load(got.exif.tobytes())
                    self.assertEqual(kept.get_ifd(0x8825)[1], "N")
                self.assertFalse({256, 257, 273, 279, 700} & set(self.read(data).exif))  # `info` needs them all

    # Catches a good picture refused because its EXIF block is nonsense.
    def test_broken_exif_does_not_stop_the_picture(self):
        data = saved(quarters(), "JPEG", exif=b"Exif\x00\x00nonsense that is no TIFF header")
        self.assertEqual(self.read(data).img.size, (64, 32))
        self.assertEqual(dict(load.header(io.BytesIO(data)).exif), {})

    # Catches inverted or unnoted CMYK, and a CMYK profile written next to RGB pixels.
    def test_cmyk_becomes_rgb_with_a_note(self):
        for options in ({}, {"icc_profile": SRGB[:16] + b"CMYK" + SRGB[20:]}):  # the second can't be used
            loaded = self.read(saved(Image.new("CMYK", (16, 16), (0, 255, 255, 0)), "JPEG", **options))
            self.assertEqual((loaded.img.mode, loaded.notes, loaded.profile), ("RGB", ["cmyk"], None))
            self.near(loaded.img.getpixel((8, 8)), (255, 0, 0), 60)

    # Catches 16-bit gray clipped to white, and 16-bit colour that is cut to 8 without a word.
    def test_more_than_8_bits_become_8_with_a_note(self):
        gray = png(2, 1, 16, 0, b"\0" + struct.pack(">HH", 40000, 512))
        colour = png(1, 1, 16, 2, b"\0" + struct.pack(">HHH", 65535, 32768, 0))
        for data, mode, pixel in ((gray, "L", 156), (colour, "RGB", (255, 128, 0))):
            loaded = self.read(data)
            self.assertEqual((loaded.img.mode, loaded.img.getpixel((0, 0)), loaded.notes), (mode, pixel, ["bits"]))
        for kind in ("I;16", "I;16B"):
            loaded = self.read(saved(Image.new(kind, (2, 2), 40000), "TIFF"))
            self.assertEqual((loaded.img.mode, loaded.img.getpixel((0, 0)), loaded.notes), ("L", 156, ["bits"]))
        for name, data, pixel in (
            ("12 bits", tiff("<", 12, 1, b"\xc0\x0c\x00"), 191), ("white is 0", tiff("<", 16, 0, struct.pack("<H", 60000)), 22),
            ("white is 0, as fractions", tiff("<", 32, 0, struct.pack("<2f", 0, 1), 3), 255),
        ):
            with self.subTest(name):
                loaded = self.read(data)
                self.assertEqual((loaded.img.mode, loaded.img.getpixel((0, 0)), loaded.notes), ("L", pixel, ["bits"]))
        for order, bits, photometric in (("<", 32, 1), (">", 32, 1), (">", 16, 0)):
            with self.subTest("not supported", order=order, bits=bits):
                self.refused(tiff(order, bits, photometric, bytes(8)), "format")
        out = io.BytesIO()
        pillow_heif.from_bytes("RGB;16", (64, 64), struct.pack("<H", 40000) * 64 * 64 * 3).save(out)
        self.assertEqual(self.read(out.getvalue()).notes, ["bits"])

    # Catches transparency that lives outside an alpha channel and gets lost.
    def test_transparency_of_every_kind_becomes_an_alpha_channel(self):
        palette = quarters().quantize(4)
        clear = palette.getpixel((0, 0))
        cases = {
            "palette": saved(palette, "PNG", transparency=clear),
            "gray and alpha": saved(Image.new("LA", (64, 32), (90, 0)), "PNG"),
            "16-bit gray": png(1, 1, 16, 0, b"\0" + struct.pack(">H", 40000), (b"tRNS", struct.pack(">H", 40000))),
            "16-bit colour": png(1, 1, 16, 2, b"\0" + b"\x12\x34" * 3, (b"tRNS", b"\x12\x34" * 3)),
            "2-bit gray": png(1, 1, 2, 0, b"\0\x80", (b"tRNS", b"\0\x02")),
        }
        for name, data in cases.items():
            with self.subTest(name):
                img = self.read(data).img
                self.assertEqual((img.mode, img.getpixel((0, 0))[3]), ("RGBA", 0))

    # Catches an animation cut to its first frame, a still with a second picture refused, and the wrong HEIC picture.
    def test_animations_and_pages_are_refused_but_a_still_with_extra_pictures_is_not(self):
        first, second = quarters(), Image.new("RGB", (64, 32), BLUE)
        for pillow in ("PNG", "WEBP", "TIFF", "AVIF"):
            with self.subTest(pillow):
                self.refused(saved(first, pillow, save_all=True, append_images=[second]), "frames")
        self.near(self.read(saved(first, "MPO", save_all=True, append_images=[second])).img.getpixel((5, 5)), RED)
        heic = saved(first, "HEIF", save_all=True, append_images=[second], primary_index=1)
        loaded = self.read(heic)
        self.assertEqual(loaded.format, "HEIC")
        self.near(loaded.img.getpixel((5, 5)), BLUE)
        for brand in (b"msf1", b"hevc", b"hevx"):  # a film, whose cover picture is all that would be left
            self.refused(heic[:8] + brand + heic[12:], "frames")
        self.refused(heic + struct.pack(">I", 12) + b"moov" + bytes(4), "frames")

    # Catches a cut-off photo called "not an image", text called "damaged", and a camera RAW saved as its preview.
    def test_damaged_and_unsupported_files_are_told_apart(self):
        for name, pillow in FORMATS.items():
            with self.subTest(name):
                data = saved(Image.effect_noise((64, 64), 90).convert("RGB"), pillow)
                self.refused(data[:len(data) // 2], "damaged", load.read)
                self.refused(data[:20], "damaged")
        raw = Image.Exif()
        raw[254] = 1
        for data in (b"", b"just some text", saved(quarters(), "GIF"), saved(quarters(), "TIFF", tiffinfo=raw)):
            self.refused(data, "format")

    # Catches a bomb that is decoded before its size is looked at, and a lack of memory called damage.
    def test_too_many_pixels_and_too_little_memory(self):
        self.refused(png(10_001, 10_000, 8, 2), "pixels")
        with mock.patch.object(Image.Image, "copy", side_effect=MemoryError):
            self.refused(saved(quarters(), "JPEG"), "memory", load.read)
