"""Writing an image: formats, quality, the size limits, and nothing in the file that wasn't handed over."""

import io
import tempfile
import unittest
from unittest import mock

from PIL import Image, ImageCms, ImageFilter, JpegImagePlugin

from image import load, save
from image.errors import Refused
from work import picture

FORMATS = ("JPEG", "PNG", "WEBP", "AVIF")
LOSSY = ("JPEG", "WEBP", "AVIF")
SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
REQUEST = {"to": None, "quality": "high", "quality_given": False, "under": None, "size": None, "enlarge": False, "shape": None,
           "box": None, "turn": None, "keep": False}
XMP = b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><a>XMP-SECRET</a></x:xmpmeta>'


def exif(text="EXIF-SECRET"):
    made = Image.Exif()
    made[0x010F] = text
    return made.tobytes()


def photo(size=(320, 240)):
    """Something with the detail of a photo."""
    return Image.effect_noise(size, 90).filter(ImageFilter.GaussianBlur(1)).convert("RGB")


class Saving(unittest.TestCase):
    def encode(self, img, format, quality="high", **options):
        data, notes = save.encode(img, format, quality=quality, **options)
        return data, notes, Image.open(io.BytesIO(data))

    def refused(self, *args, **options):
        with self.assertRaises(Refused) as caught:
            save.encode(*args, **{"quality": "high", **options})
        return caught.exception.code, caught.exception.reached

    # Catches a format nobody asked for, such as HEIC in and PNG out of `resize`.
    def test_the_format_follows_the_option_then_the_action_then_the_input(self):
        for source, action, to, format in (
            ("HEIC", "resize", None, "JPEG"), ("TIFF", "resize", None, "PNG"), ("WEBP", "compress", None, "WEBP"),
            ("AVIF", "rotate", None, "AVIF"), ("PNG", "crop", None, "PNG"), ("PNG", "convert", None, "JPEG"),
            ("JPEG", "convert", "AVIF", "AVIF"), ("HEIC", "resize", "WEBP", "WEBP"),
        ):
            self.assertEqual(save.target(source, action, to), format)

    # Catches a pair of formats whose modes don't go together, and a JPEG that is larger for colour its source never had.
    def test_every_input_format_converts_to_every_output_format(self):
        half, full = 2, 0  # as Pillow numbers the ways to store the colour
        for source, options, colour in (("HEIF", {}, half), ("JPEG", {}, half), ("JPEG", {"subsampling": 0}, full),
                                        ("PNG", {}, full), ("WEBP", {}, half), ("TIFF", {}, full), ("AVIF", {}, half),
                                        ("HEIF", {"chroma": 444}, full), ("WEBP", {"lossless": True}, full),
                                        ("WEBP", {"lossless": True, "exif": exif()}, full), ("WEBP", {"exif": exif()}, half),
                                        ("AVIF", {"subsampling": "4:4:4"}, full)):
            out = io.BytesIO()
            photo((64, 40)).save(out, source, **options)
            loaded = load.read(out)
            for format in FORMATS:
                with self.subTest(source, options=sorted(options), to=format):
                    _, notes, result = self.encode(loaded.img, format, halved=loaded.halved)
                    if format == "JPEG":
                        self.assertEqual(JpegImagePlugin.get_sampling(result), colour)
                    result.load()
                    self.assertEqual((result.format, result.size, notes), (format, (64, 40), []))
        out = self.enterContext(tempfile.TemporaryFile())
        photo((64, 40)).save(out, "JPEG")
        for size, enlarge, colour in ((32, False, full), (64, False, half), (128, True, half)):  # a smaller one has colour to spare
            out.seek(0)
            data = picture.change(out, REQUEST | {"action": "resize", "size": (size, None, None), "enlarge": enlarge})[0]
            self.assertEqual(JpegImagePlugin.get_sampling(Image.open(io.BytesIO(data))), colour, size)

    # Catches quality names swapped or ignored, and a PNG that is silent about ignoring them.
    def test_quality_orders_the_sizes_and_png_says_it_has_none(self):
        img = photo()
        for format in LOSSY:
            low, medium, high = (len(self.encode(img, format, quality)[0]) for quality in ("low", "medium", "high"))
            self.assertTrue(low < medium < high, format)
            self.assertEqual(self.encode(img, format, "low", quality_given=True)[1], [])
        self.assertEqual(self.encode(img, "PNG", "low", quality_given=True)[1], ["quality"])
        self.assertEqual(self.encode(img, "PNG", "low")[1], [])

    # Catches a file over the limit, a search that settles far below it, one that encodes too often, and one that makes
    # the file larger than it is without a limit.
    def test_under_keeps_nearly_the_best_quality_that_fits(self):
        img, real = photo(), Image.Image.save
        for format in LOSSY:
            sizes = []
            for quality in range(25, 71, 5):
                out = io.BytesIO()
                img.save(out, format, quality=quality)
                sizes.append(len(out.getvalue()))
            for limit in (sizes[1] + 50, sizes[4] + 50, sizes[8] + 50):
                with self.subTest(format, limit=limit):
                    with mock.patch.object(Image.Image, "save", autospec=True, side_effect=real) as encodes:
                        data, _, result = self.encode(img, format, under=limit)
                    self.assertEqual(result.size, img.size)
                    self.assertLessEqual(len(data), limit)
                    self.assertLessEqual(encodes.call_count, 6)
                    self.assertGreater(len(data), limit * 0.85)
            for quality in ("medium", "high"):
                usual = self.encode(img, format, quality)[0]
                with mock.patch.object(Image.Image, "save", autospec=True, side_effect=real) as encodes:
                    self.assertEqual(self.encode(img, format, quality, under=len(usual) * 3)[0], usual)
                self.assertEqual(encodes.call_count, 1)

    # Catches a file written though it doesn't fit, or a reported size that isn't the smallest one tried.
    def test_under_too_small_names_the_size_reached(self):
        img = photo()
        for format in FORMATS:
            code, reached = self.refused(img, format, under=1000)
            self.assertEqual(code, "under")
            if format != "PNG":
                self.assertLess(reached, len(self.encode(img, format, "low")[0]))
            else:
                self.assertEqual(reached, len(self.encode(img, format)[0]))
            self.assertLessEqual(len(self.encode(img, format, under=reached)[0]), reached)

    # Catches `compress` writing a file as large as the original, and blaming the user's limit for it.
    def test_compress_refuses_a_result_that_is_not_smaller(self):
        img = photo()
        for format in FORMATS:
            size = len(self.encode(img, format, "medium")[0])
            self.assertEqual(self.refused(img, format, quality="medium", below=size)[0], "already")
            self.assertEqual(len(self.encode(img, format, "medium", below=size + 1)[0]), size)
        self.assertEqual(self.refused(img, "JPEG", under=1000, below=500)[0], "already")
        self.assertEqual(self.refused(img, "JPEG", under=500, below=1000)[0], "under")
        self.assertLess(len(self.encode(img, "JPEG", under=10**6, below=9000)[0]), 9000)

    # Catches transparency lost, turned black, or noted where nothing was transparent.
    def test_transparency_stays_or_becomes_white_with_a_note(self):
        half = Image.new("RGBA", (32, 32), (255, 0, 0, 128))
        for format in ("PNG", "WEBP", "AVIF"):
            _, notes, result = self.encode(half, format)
            self.assertAlmostEqual(result.convert("RGBA").getpixel((5, 5))[3], 128, delta=3)
            self.assertEqual(notes, [])
        _, notes, result = self.encode(half, "JPEG")
        for value, wanted in zip(result.getpixel((5, 5)), (255, 127, 127)):
            self.assertAlmostEqual(value, wanted, delta=6)
        self.assertEqual(notes, ["white"])
        self.assertEqual(self.encode(Image.new("RGBA", (32, 32), "red"), "JPEG")[1], [])

    # Catches Pillow copying what an image still carries into the new file.
    def test_what_the_image_carries_is_never_written(self):
        img = photo((64, 40))
        img.info = {"comment": b"COMMENT-SECRET", "icc_profile": SRGB, "exif": exif(), "xmp": XMP, "dpi": (72, 72),
                    "transparency": (1, 2, 3), "XML:com.adobe.xmp": XMP.decode(), "Title": "TEXT-SECRET"}
        for format in FORMATS:
            with self.subTest(format):
                data, _, result = self.encode(img, format)
                result.load()
                self.assertNotIn(b"SECRET", data)
                self.assertFalse({"icc_profile", "exif", "xmp", "comment", "transparency"} & set(result.info))

    # Catches a profile or kept metadata that a format's writer drops.
    def test_what_is_handed_over_is_written_in_every_format(self):
        for format in FORMATS:
            with self.subTest(format):
                _, notes, result = self.encode(photo((64, 40)), format, profile=SRGB, exif=exif(), xmp=XMP)
                result.load()
                self.assertEqual((result.info["icc_profile"], result.info["xmp"], notes), (SRGB, XMP, []))
                self.assertEqual(result.getexif()[0x010F], "EXIF-SECRET")

    # Catches a whole photo failing because its kept metadata doesn't fit into a JPEG.
    def test_metadata_too_long_for_a_jpeg_is_dropped_with_one_note(self):
        long = {"exif": exif("x" * 70_000), "xmp": XMP + b" " * 70_000}
        _, notes, result = self.encode(photo((64, 40)), "JPEG", **long)
        self.assertEqual((notes, set(result.info) & {"exif", "xmp"}), (["xmp"], set()))
        self.assertEqual(self.encode(photo((64, 40)), "WEBP", **long)[1], [])

    # Catches a noisy photo that overflows Pillow's JPEG buffer, and encoder limits that come out as a crash.
    def test_what_the_encoders_can_not_take(self):
        noise = Image.merge("RGB", [Image.effect_noise((600, 400), 200) for _ in range(3)])
        self.assertEqual(self.encode(noise, "JPEG")[2].size, (600, 400))
        self.assertEqual(self.refused(Image.new("L", (16_384, 1)), "WEBP")[0], "pixels")
        self.assertEqual(self.refused(Image.new("L", (65_501, 1)), "JPEG")[0], "pixels")
        for format, error in (("AVIF", RuntimeError("Failed to encode")), ("JPEG", MemoryError())):
            with mock.patch.object(Image.Image, "save", side_effect=error):
                self.assertEqual(self.refused(photo((8, 8)), format)[0], "memory")

    # Catches a gray profile written into a WEBP, which only holds colour.
    def test_a_gray_picture_becomes_plain_colour_in_webp(self):
        gray = SRGB[:16] + b"GRAY" + SRGB[20:]
        img = Image.new("L", (16, 16), 100)
        _, _, result = self.encode(img, "WEBP", profile=gray)
        self.assertNotIn("icc_profile", result.info)
        self.assertAlmostEqual(result.getpixel((8, 8))[1], 100, delta=3)
        self.assertEqual(self.encode(img, "PNG", profile=gray)[2].info["icc_profile"], gray)
