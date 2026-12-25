"""The inputs of one call turned into a Request, or a usage error."""

import unittest

from commands.options import parse
from plugkit.cancel import Failure


def inputs(action="convert", **more):
    return {"action": action, "files": ["a.heic"], **{k.replace("_", "-"): v for k, v in more.items()}}


class Options(unittest.TestCase):
    def refused(self, given, *words):
        with self.subTest(given=given):
            with self.assertRaises(Failure) as caught:
                parse(given)
            self.assertEqual(caught.exception.code, -32602)
            for word in words:
                self.assertIn(word, str(caught.exception))

    def test_defaults_of_each_action(self):
        got = parse(inputs(enlarge=False, keep_metadata=False, subfolders=False))
        self.assertEqual((got.action, got.names, got.to, got.quality, got.quality_given),
                         ("convert", ("a.heic",), None, "high", False))
        self.assertEqual((got.under, got.size, got.shape, got.box, got.turn, got.out), (None,) * 6)
        self.assertEqual((got.enlarge, got.keep, got.subfolders), (False, False, False))
        self.assertEqual(parse(inputs("compress")).quality, "medium")
        chosen = parse(inputs("compress", quality="low", keep_metadata=True, subfolders=True))
        self.assertEqual((chosen.quality, chosen.quality_given, chosen.keep, chosen.subfolders),
                         ("low", True, True, True))

    def test_unknown_action_and_missing_files(self):
        self.refused(inputs("sharpen"), "sharpen", "info", "convert", "strip")
        self.refused({"action": "convert"}, "file")
        self.refused(inputs() | {"files": []}, "file")

    def test_an_option_of_another_action_names_the_right_use(self):
        for action, key, value, right in [
                ("convert", "size", "100", "resize"), ("compress", "enlarge", True, "resize"),
                ("resize", "shape", "1:1", "crop"), ("convert", "box", "0,0,1,1", "crop"),
                ("crop", "turn", 90, "rotate"), ("info", "to", "png", "convert"),
                ("info", "out", "x", "convert"), ("strip", "quality", "low", "convert"),
                ("strip", "keep-metadata", True, "convert")]:
            extra = {"shape": "1:1"} if action == "crop" else {"size": "9"} if action == "resize" else {}
            self.refused(inputs(action) | extra | {key: value}, f"--{key}", right)

    def test_required_options(self):
        self.refused(inputs("resize"), "--size")
        self.refused(inputs("crop"), "--shape", "--box")
        self.refused(inputs("crop", shape="1:1", box="0,0,1,1"), "--shape", "--box")
        self.refused(inputs("rotate"), "--turn")

    def test_size_forms(self):
        for text, want in [("1600", (1600, None, None)), ("1200x", (None, 1200, None)),
                           ("x800", (None, None, 800)), ("1200X800", (None, 1200, 800))]:
            with self.subTest(text):
                self.assertEqual(parse(inputs("resize", size=text)).size, want)
        for bad in ("0", "0x5", "x", "-5", "1.5", "axb", "9" * 5000, "1000000"):
            self.refused(inputs("resize", size=bad), "--size")

    def test_under_counts_a_kilobyte_as_1000_bytes(self):
        for text, want in [("500KB", 500_000), ("2MB", 2_000_000), ("1.5mb", 1_500_000), ("1234", 1234)]:
            with self.subTest(text):
                self.assertEqual(parse(inputs(under=text)).under, want)
        for bad in ("0", "0KB", "-1MB", "1,5MB", "big", "9" * 5000, "99999999MB"):
            self.refused(inputs(under=bad), "--under")
        self.refused(inputs(under="1MB", quality="low"), "--under", "--quality")

    def test_to_and_the_out_extension(self):
        for given, to in [({"to": "jpg"}, "JPEG"), ({"to": "JPEG", "out": "a.jpg"}, "JPEG"),
                          ({"out": "a.WEBP"}, "WEBP"), ({"out": "set"}, None), ({"to": "avif", "out": "v1.2"}, "AVIF")]:
            with self.subTest(given=given):
                got = parse(inputs(**given))
                self.assertEqual((got.to, got.out), (to, given.get("out")))
        self.refused(inputs(to="png", out="a.webp"), "--to", "a.webp")
        self.refused(inputs(to="gif"), "--to")
        for name in ("a.heic", "a.HEIF", "a.tif", "a.tiff", "a.gif"):  # a JPEG under that name would mislead
            self.refused(inputs(out=name), "-o", "jpg, png, webp or avif")
        for action, name in (("convert", ".jpg"), ("convert", "..jpg"), ("strip", ".png"), ("convert", ".heic")):
            self.refused(inputs(action, out=name), "-o", "only an extension")

    def test_out_must_be_a_plain_name(self):
        for bad in ("../a.jpg", "d/a.jpg", "..", "a\nb", "x" * 300, "a\udcff.jpg"):
            self.refused(inputs(out=bad), "out")

    def test_shape_box_and_turn(self):
        self.assertEqual(parse(inputs("crop", shape="16:9")).shape, (16, 9))
        self.assertEqual(parse(inputs("crop", box="0,20,300,400")).box, (0, 20, 300, 400))
        self.assertEqual(parse(inputs("rotate", turn=270)).turn, 270)
        for bad in ("0:1", "1:0", "4", "1:" + "9" * 5000):
            self.refused(inputs("crop", shape=bad), "--shape")
        for bad in ("0,0,0,5", "0,0,5,0", "-1,0,5,5", "1,2,3", "0,0,9999999,1"):
            self.refused(inputs("crop", box=bad), "--box")
        for bad in (0, 45, 360, -90):
            self.refused(inputs("rotate", turn=bad), "--turn")


if __name__ == "__main__":
    unittest.main()
