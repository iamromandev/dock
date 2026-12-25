"""Geometry: the sizes `resize` gives, and which pixels `crop` and `rotate` leave where."""

import io
import unittest

from PIL import Image, ImageDraw

from image import edit, load
from image.errors import Refused

RED, WHITE = (255, 0, 0), (255, 255, 255)


class Editing(unittest.TestCase):
    def refused(self, code, edit_it, *args):
        with self.assertRaises(Refused) as caught:
            edit_it(*args)
        self.assertEqual(caught.exception.code, code)

    # Catches a side measured wrongly, a small image enlarged without being asked, and a side rounded down to 0.
    def test_one_side_given_keeps_the_proportions(self):
        for start, size, enlarge, end in (
            ((4000, 3000), (1600, None, None), False, (1600, 1200)),
            ((3000, 4000), (1600, None, None), False, (1200, 1600)),
            ((4000, 3000), (None, 1200, None), False, (1200, 900)),
            ((4000, 3000), (None, None, 600), False, (800, 600)),
            ((800, 600), (1600, None, None), False, (800, 600)),
            ((800, 600), (1600, None, None), True, (1600, 1200)),
            ((3000, 1), (100, None, None), False, (100, 1)),
            ((1, 3000), (None, None, 100), False, (1, 100)),
        ):
            with self.subTest(start=start, size=size, enlarge=enlarge):
                self.assertEqual(edit.resize(Image.new("L", start), size, enlarge).size, end)

    # Catches an exact size reached by stretching, or by cutting only one end off.
    def test_an_exact_size_is_covered_from_the_middle_and_not_stretched(self):
        img = Image.new("RGB", (400, 300), WHITE)
        ImageDraw.Draw(img).ellipse((100, 50, 300, 250), fill=RED)
        for size in ((100, 100), (100, 50)):
            out = edit.resize(img, (None, *size), False)
            self.assertEqual(out.size, size)
            row = [x for x in range(size[0]) if out.getpixel((x, size[1] // 2))[1] < 128]
            column = [y for y in range(size[1]) if out.getpixel((size[0] // 2, y))[1] < 128]
            self.assertAlmostEqual((row[0] + row[-1]) / 2, (size[0] - 1) / 2, delta=1)
            if size == (100, 100):
                self.assertAlmostEqual(len(row), 67, delta=1)
                self.assertAlmostEqual(len(column), 67, delta=1)

    # Catches an exact size that enlarges silently, also when only one side is too small.
    def test_an_exact_size_over_the_image_needs_enlarge(self):
        for start in ((800, 600), (2000, 600)):
            self.refused("small", edit.resize, Image.new("L", start), (None, 1000, 1000), False)
            self.assertEqual(edit.resize(Image.new("L", start), (None, 1000, 1000), True).size, (1000, 1000))

    # Catches an enlargement that takes all memory.
    def test_enlarging_past_the_pixel_limit_is_refused(self):
        self.refused("pixels", edit.resize, Image.new("L", (10, 10)), (50_000, None, None), True)

    # Catches a shape taken from a corner, one that isn't the largest, and a side of 0.
    def test_a_shape_is_the_largest_area_from_the_middle(self):
        img = Image.new("L", (400, 300))
        img.paste(255, (50, 0, 350, 300))
        square = edit.crop_shape(img, (1, 1))
        self.assertEqual((square.size, square.getextrema()), ((300, 300), (255, 255)))
        for start, shape, end in (((400, 300), (16, 9), (400, 225)), ((400, 300), (9, 16), (169, 300)),
                                  ((3, 400), (1000, 1), (3, 1)), ((400, 3), (1, 1000), (1, 3))):
            self.assertEqual(edit.crop_shape(Image.new("L", start), shape).size, end)

    # Catches a box counted on the picture as stored instead of as seen, and one past the edge filled with black.
    def test_a_box_is_exactly_those_pixels_of_the_picture_as_seen(self):
        seen = Image.linear_gradient("L").resize((80, 60)).convert("RGB")
        seen.paste(RED, (10, 20, 40, 60))
        out, mark = io.BytesIO(), Image.Exif()
        mark[274] = 6
        seen.transpose(Image.Transpose.ROTATE_90).save(out, "PNG", exif=mark)
        img = load.read(out).img
        self.assertEqual(edit.crop_box(img, (5, 6, 30, 40)).tobytes(), seen.crop((5, 6, 35, 46)).tobytes())
        self.assertEqual(edit.crop_box(img, (0, 0, 80, 60)).size, (80, 60))
        for box in ((51, 0, 30, 10), (0, 21, 10, 40), (-1, 0, 10, 10), (0, 0, 0, 10), (80, 0, 1, 1)):
            self.refused("box", edit.crop_box, img, box)

    # Catches turning the wrong way round.
    def test_turning_is_clockwise(self):
        img = Image.new("RGB", (4, 2), WHITE)
        img.putpixel((0, 0), RED)
        for degrees, size, corner in ((90, (2, 4), (1, 0)), (180, (4, 2), (3, 1)), (270, (2, 4), (0, 3))):
            out = edit.turn(img, degrees)
            self.assertEqual((out.size, out.getpixel(corner)), (size, RED))
