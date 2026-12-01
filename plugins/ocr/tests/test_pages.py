"""Page images of PDF (poppler mocked, and fake poppler scripts for the real subprocess path), WEBP and TIFF."""

import io
import math
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from commands.check import MAX_IMAGE
from files import pages
from plugkit.cancel import Call, Cancelled, Failure

PNG = b"\x89PNG\r\n\x1a\n"


def info(text, rc=0, err=""):
    return (rc, text.encode(), err)


def doc(*sizes):
    """pdfinfo's output for pages of the given (width, height) in points."""
    lines = [f"Pages:          {len(sizes)}"]
    lines += [f"Page {n:4} size:      {w} x {h} pts" for n, (w, h) in enumerate(sizes, 1)]
    return "\n".join(lines) + "\n"


LETTER = (612, 792)


class Pdf(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(pages, "_run")
        self.run_mock = patch.start()
        self.addCleanup(patch.stop)
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = work.name

    def load(self, runs):
        self.run_mock.reset_mock()
        self.run_mock.side_effect = runs
        return pages.load("pdf", b"%PDF-1.7", "a.pdf", self.work, Call())

    def test_page_count_comes_from_pdfinfo_even_for_an_encrypted_pdf(self):
        src = self.load([info("Title: x\nEncrypted:      yes (print:yes copy:no)\nPages:          7\n")])
        self.assertEqual(src.count, 7)

    def test_bad_pdfs_fail_clearly_before_rendering(self):
        for out, text in [(info("", 1), "damaged"), (info("", 1, "Syntax Error: no"), "damaged"),
                          (info("", 1, "Command Line Error: Incorrect password"), "a.pdf is password-protected"),
                          (info("Pages: 0\n"), "no pages"), (info("Pages: 101\n"), "100 pages")]:
            with self.subTest(text), self.assertRaises(Failure) as cm:
                self.load([out])
            self.assertIn(text, str(cm.exception))
            self.assertEqual(self.run_mock.call_count, 1)  # nothing is rendered

    def test_pages_render_one_at_a_time_in_order(self):
        def render(cmd, call, timeout):
            if cmd[0] == "pdfinfo":
                return info(doc(LETTER, LETTER, LETTER))
            n = int(cmd[cmd.index("-f") + 1])
            self.assertEqual(cmd[cmd.index("-l") + 1], str(n))
            self.assertEqual(cmd[cmd.index("-r") + 1], "150")
            with open(cmd[-1] + ".png", "wb") as fh:
                fh.write(PNG + b"%d" % n)
            return (0, b"", "")
        self.assertEqual(list(self.load(render)), [PNG + b"1", PNG + b"2", PNG + b"3"])

    def test_a_failed_or_oversize_page_names_the_page(self):
        for size, rc, err, text in [(10, 1, "", "cannot render page 1"), (MAX_IMAGE + 1, 0, "", "page 1"),
                                    (10, 1, "Incorrect password", "password-protected")]:
            with self.subTest(text):
                def render(cmd, call, timeout):
                    if cmd[0] == "pdfinfo":
                        return info(doc(LETTER))
                    with open(cmd[-1] + ".png", "wb") as fh:
                        fh.truncate(size)
                    return (rc, b"", err)
                with self.assertRaises(Failure) as cm:
                    list(self.load(render))
                self.assertIn(text, str(cm.exception))

    def test_a_huge_page_is_rendered_at_a_lower_resolution(self):
        side = 200 * 72  # a 200 inch square page is 30,000 pixels a side at 150 dpi
        runs = []

        def render(cmd, call, timeout):
            runs.append(cmd)
            if cmd[0] == "pdfinfo":
                return info(doc((side, side), (side * 3, side // 3), LETTER))
            with open(cmd[-1] + ".png", "wb") as fh:
                fh.write(PNG)
            return (0, b"", "")
        self.assertEqual(len(list(self.load(render))), 3)
        for (w, h), cmd in zip([(side, side), (side * 3, side // 3), LETTER], runs[1:]):
            dpi = float(cmd[cmd.index("-r") + 1])
            px = (math.ceil(w * dpi / 72), math.ceil(h * dpi / 72))
            self.assertLessEqual(px[0] * px[1], pages.MAX_PIXELS)
            self.assertLessEqual(max(px), pages.MAX_SIDE)
        self.assertEqual(runs[3][runs[3].index("-r") + 1], "150")  # a normal page keeps the full resolution

    def test_a_page_too_big_for_any_sensible_resolution_fails_naming_the_page(self):
        def render(cmd, call, timeout):
            if cmd[0] == "pdfinfo":
                return info(doc(LETTER, (72 * 5000, 72 * 5000)))
            with open(cmd[-1] + ".png", "wb") as fh:
                fh.write(PNG)
            return (0, b"", "")
        with self.assertRaises(Failure) as cm:
            list(self.load(render))
        self.assertIn("page 2", str(cm.exception))

    def test_a_page_without_a_size_fails(self):
        with self.assertRaises(Failure) as cm:
            list(self.load([info("Pages: 1\n")]))
        self.assertIn("size of page 1", str(cm.exception))


FAKE = """#!/bin/sh
printf '%s\\n' "$(basename "$0") $*" >> "$LOG"
"""


class Subprocess(unittest.TestCase):
    """The real _run, with fake pdfinfo and pdftoppm scripts first on PATH."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bin = Path(tmp.name, "bin")
        self.bin.mkdir()
        self.work = Path(tmp.name, "work")
        self.work.mkdir()
        self.log = Path(tmp.name, "log")
        env = mock.patch.dict(os.environ, {"PATH": f"{self.bin}:{os.environ['PATH']}", "LOG": str(self.log)})
        env.start()
        self.addCleanup(env.stop)
        self.pdfinfo(doc(LETTER, LETTER))
        self.pdftoppm()

    def script(self, name, body):
        path = self.bin / name
        path.write_text(FAKE + body)
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def pdfinfo(self, text, tail=""):
        self.script("pdfinfo", f"cat <<'EOF'\n{text}EOF\n{tail}")

    def pdftoppm(self):
        self.script("pdftoppm", 'for a; do last=$a; done\n[ -e "$last.png" ] && echo leftover >> "$LOG"\n'
                                'printf "\\211PNG" > "$last.png"\n')

    def load(self, call=None):
        return pages.load("pdf", b"%PDF-1.7", "a.pdf", str(self.work), call or Call())

    def calls(self):
        return self.log.read_text().splitlines()

    def test_poppler_gets_an_absolute_pdf_path_and_a_page_range(self):
        list(self.load())
        info_call, *renders = [line.split() for line in self.calls()]
        self.assertEqual(info_call[:4], ["pdfinfo", "-f", "1", "-l"])
        self.assertTrue(os.path.isabs(info_call[-1]))
        self.assertEqual(len(renders), 2)
        for n, call in enumerate(renders, 1):
            self.assertEqual(call[:2], ["pdftoppm", "-r"])
            self.assertEqual(call[call.index("-f") + 1], str(n))
            self.assertTrue(os.path.isabs(call[-2]) and call[-2].endswith("in.pdf"))
            self.assertEqual(call[-2], info_call[-1])

    def test_each_rendered_page_is_deleted_before_the_next_and_on_early_close(self):
        gen = iter(self.load())
        self.assertEqual(next(gen), b"\x89PNG")
        self.assertEqual(next(gen), b"\x89PNG")
        self.assertNotIn("leftover", self.calls())  # page 1 was gone when page 2 was rendered
        self.assertEqual(len(list(self.work.rglob("page.png"))), 1)
        gen.close()
        self.assertEqual(list(self.work.rglob("page.png")), [])

    def test_a_poppler_run_over_the_timeout_fails(self):
        self.pdfinfo("", "exec sleep 30\n")
        with mock.patch.object(pages, "TIMEOUT", 0.3), self.assertRaises(Failure) as cm:
            self.load()
        self.assertIn("pdfinfo took too long", str(cm.exception))

    def test_a_missing_poppler_fails_naming_it(self):
        with mock.patch.dict(os.environ, {"PATH": str(self.work)}), self.assertRaises(Failure) as cm:
            self.load()
        self.assertIn("cannot run pdfinfo", str(cm.exception))

    def test_a_cancel_propagates(self):
        call = Call()
        call.stopped = True
        with self.assertRaises(Cancelled):
            self.load(call)

    def test_only_the_first_4kb_of_stderr_is_kept(self):
        self.pdfinfo("", "head -c 1000000 /dev/zero | tr '\\0' x >&2\nexit 1\n")
        code, _, err = pages._run(["pdfinfo"], Call(), 10)
        self.assertEqual((code, len(err)), (1, pages.MAX_STDERR))


def tiff(*frames, **kw):
    out = io.BytesIO()
    frames[0].save(out, "TIFF", save_all=True, append_images=list(frames[1:]), **kw)
    return out.getvalue()


def make(kind, data):
    return pages.load(kind, data, "a." + kind, "/unused", Call())


class Pillow(unittest.TestCase):
    def test_tiff_modes_that_png_cannot_hold_are_converted(self):
        palette = Image.new("P", (4, 4))
        palette.info["transparency"] = 0
        for img in (Image.new("CMYK", (4, 4)), Image.new("I;16", (4, 4)), palette, Image.new("1", (4, 4))):
            with self.subTest(img.mode):
                (body,) = list(make("tiff", tiff(img)))
                self.assertTrue(body.startswith(PNG))

    def test_an_oversize_frame_fails_naming_the_limit_and_frame(self):
        big = Image.new("1", (7000, 7000))  # 49 MP, tiny on disk, under Pillow's own 2x limit
        out = io.BytesIO()
        big.save(out, "TIFF", compression="group4")
        cases = [("first TIFF frame", "tiff", out.getvalue(), "frame 1"),
                 ("later TIFF frame", "tiff", tiff(Image.new("1", (4, 4)), big,compression="group4"), "frame 2")]
        solid = io.BytesIO()
        Image.new("RGB", (7000, 7000)).save(solid, "WEBP")
        cases.append(("WEBP", "webp", solid.getvalue(), "frame 1"))
        for label, kind, data, frame in cases:
            with self.subTest(label), self.assertRaises(Failure) as cm:
                list(make(kind, data))
            self.assertIn(frame, str(cm.exception))
            self.assertIn("40 megapixels", str(cm.exception))

    def test_a_tiff_over_the_page_cap_fails_before_decoding_any_frame(self):
        data = tiff(*[Image.new("1", (1, 1)) for _ in range(pages.MAX_PAGES + 1)])
        with mock.patch.object(pages, "png") as converted, self.assertRaises(Failure) as cm:
            make("tiff", data)
        self.assertIn("101 pages", str(cm.exception))
        converted.assert_not_called()

    def test_any_decoder_error_is_a_cannot_be_decoded_failure(self):
        good = tiff(Image.new("RGB", (4, 4)))
        for where, target, attr in [("open", Image, "open"), ("convert", pages, "png")]:
            with self.subTest(where), mock.patch.object(target, attr, side_effect=RuntimeError("x")):
                with self.assertRaises(Failure) as cm:
                    list(make("tiff", good))
                self.assertIn("cannot be decoded as TIFF", str(cm.exception))
        self.assertRaises(Failure, make, "tiff", b"II*\x00garbage")


if __name__ == "__main__":
    unittest.main()
