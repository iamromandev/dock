"""The picture command, driven over stdio as dock does it."""

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import pytest
from PIL import Image

from test_hidden import DATE, MAKER, PLANTED, SERIAL, XMP, full_exif, full_jpeg, full_png, full_webp, photo, saved, upright

SRC = Path(__file__).resolve().parent.parent / "src"
FORMATS = {"jpg": "JPEG", "png": "PNG", "webp": "WEBP", "avif": "AVIF"}
SAVING = {"convert": {}, "resize": {"size": "20"}, "compress": {}, "crop": {"shape": "1:1"}, "rotate": {"turn": 90}}


class Result:
    def __init__(self, messages, stderr):
        self.everything = "".join(json.dumps(m) for m in messages) + stderr
        params = {name: [m["params"] for m in messages if m.get("method") == name] for name in ("log", "bar", "table")}
        self.log = "".join(f"{x['level']}: {x['message']}\n" for x in params["log"])
        self.bars, self.tables = params["bar"], params["table"]
        answer = next(m for m in messages if m.get("id") == 2)
        self.error = answer.get("error")
        self.exit_code = answer.get("result", {}).get("exit_code")
        self.outputs = answer.get("result", {}).get("outputs")


def animated():
    return saved(photo(), "WEBP", save_all=True, append_images=[photo()])


class Picture(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp(prefix="dock-picture-")).resolve()
        self.addCleanup(shutil.rmtree, base)
        self.base, self.inn, self.out, self.work = base, base / "Downloads", base / "out", base / "work"
        for folder in (self.inn, self.out, self.work):
            folder.mkdir()

    def put(self, name, content=None, root=None):
        path = (root or self.inn) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(saved(photo(), "PNG") if content is None else content)
        return str(path)

    def listing(self, root=None):
        root = root or self.out
        return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if not p.is_dir())

    def picture(self, action, *files, env=None, instead=None, started=None, **inputs):
        """Runs the command. `instead` is a script that takes the place of the child process; `started` is called
        after the invoke was sent, with a function that sends another message."""
        clean = {k: v for k, v in os.environ.items() if not k.startswith("DOCK_PICTURE")}
        code = f"import runpy, sys\nsys.path.insert(0, {str(SRC)!r})\n"
        if instead:
            code += f"from work import child\nchild.PICTURE = {str(instead)!r}\n"
        code += f"runpy.run_path({str(SRC / 'main.py')!r}, run_name='__main__')"
        proc = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env={**clean, **(env or {})})
        guard = threading.Timer(60, proc.kill)  # a hung plugin fails the test instead of blocking it
        guard.start()
        try:
            assert proc.stdin and proc.stdout

            def send(**msg):
                assert proc.stdin
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
                proc.stdin.flush()

            given = {"action": action, "files": list(files), **{k.replace("_", "-"): v for k, v in inputs.items()}}
            send(id=1, method="initialize", params={})
            send(id=2, method="invoke", params={"command": "picture", "inputs": given, "cwd": str(self.out),
                                                "in_dir": str(self.inn), "work": str(self.work)})
            if started:
                started(send)
            messages = []
            for line in proc.stdout:
                messages.append(json.loads(line))
                if messages[-1].get("id") == 2:
                    break
            _, stderr = proc.communicate()
        finally:
            guard.cancel()
            proc.kill()
            proc.wait()
        return Result(messages, stderr)

    def stand_in(self, marked, code):
        """A script that runs `code` for the image of `marked` bytes, and is the real child for any other."""
        script = self.base / "stand_in.py"
        script.write_text(f"import os, runpy, socket, sys\nif os.fstat(0).st_size == {marked}:\n"
                          + "".join(f"    {line}\n" for line in code)
                          + f"else:\n    runpy.run_path({str(SRC / 'work' / 'picture.py')!r}, run_name='__main__')\n")
        return script

    def test_info_tells_the_size_as_seen_and_that_there_is_a_location_but_never_which(self):  # AC4
        # Catches the stored size shown for a turned photo, and a coordinate, date or serial number in a message.
        self.put("photo.jpg", full_jpeg())
        self.put("plain.png")
        self.put("bad.png", b"\x89PNG\r\n\x1a\n" + b"".join(PLANTED))
        result = self.picture("info", "photo.jpg", "plain.png", "bad.png")
        self.assertEqual((result.exit_code, result.outputs), (0, {"count": 2}), result.everything)
        [table] = result.tables
        self.assertEqual(table["columns"], ["name", "format", "pixels", "size", "location", "hidden data"])
        size = os.path.getsize(self.inn / "photo.jpg")
        self.assertEqual(table["rows"][0], ["photo.jpg", "JPEG", "48 x 64", f"{-(-size // 100) / 10} KB", "yes", "yes"])
        self.assertEqual(table["rows"][1][4:], ["no", "no"])
        self.assertIn("warn: bad.png: damaged", result.log)
        for secret in ("48123457", "48.12", "2031", SERIAL.decode(), "5512", "7731"):
            self.assertNotIn(secret, result.everything)
        self.assertEqual(self.listing(), [])

    def results(self, action, **more):
        """(what was done, bytes of each result) for each output format, from an image full of hidden data."""
        names = ["b.png"]
        self.put("b.png", full_png())
        if action != "compress":  # a small noisy JPEG, WEBP or HEIC would grow as a PNG
            names += ["a.jpg", "c.webp", "d.heic"]
            self.put("a.jpg", full_jpeg())
            self.put("c.webp", full_webp())
            self.put("d.heic", saved(photo(), "HEIF", exif=full_exif(), xmp=XMP))
        for to, format in FORMATS.items():
            result = self.picture(action, *names, to=to, **SAVING[action], **more)
            self.assertEqual(result.outputs and result.outputs["count"], len(names), (action, to, result.log))
            for path in result.outputs["files"]:
                data = Path(path).read_bytes()
                self.assertEqual(Image.open(io.BytesIO(data)).format, format)
                yield (action, os.path.basename(path)), data

    def test_no_result_of_any_action_and_format_holds_hidden_data(self):  # AC9, R9
        # Catches one path through the actions that hands the old metadata to the new file.
        for action in SAVING:
            for what, data in self.results(action):
                self.assertEqual([value for value in PLANTED if value in data], [], what)
                with Image.open(io.BytesIO(data)) as image:
                    self.assertEqual(dict(image.getexif()), {}, what)
                    self.assertFalse({"xmp", "comment", "Comment", "photoshop", "XML:com.adobe.xmp"} & set(image.info), what)

    def test_keep_metadata_keeps_date_and_place_but_not_the_preview(self):  # AC9
        # Catches a turn applied twice, a preview of the uncropped photo, and --keep-metadata ignored by an action.
        for action in SAVING:
            for what, data in self.results(action, keep_metadata=True):
                self.assertEqual([v for v in (MAKER, b"PREVIEW-3307", b"IPTC-9914", b"COMMENT-4471", b"AFTER-6620")
                                  if v in data], [], what)
                self.assertIn(b"XMP-5512", data, what)
                with Image.open(io.BytesIO(data)) as image:
                    exif = image.getexif()
                    self.assertEqual(exif.get(0x0112, 1), 1, what)
                    self.assertEqual(exif.get_ifd(0x8769)[0x9003], DATE.decode(), what)
                    self.assertAlmostEqual(float(exif.get_ifd(0x8825)[2]), 48.1233, 3, what)

    def test_strip_keeps_the_pixels_and_refuses_what_it_cannot_do(self):  # AC20
        # Catches a strip that re-saves, a result under the name of another format, and a HEIC not sent to convert.
        originals = {"a.jpg": full_jpeg(), "b.png": full_png(), "c.webp": full_webp()}
        for name, data in originals.items():
            self.put(name, data)
        self.put("d.heic", saved(photo(), "HEIF"))
        self.put("cut.jpg", full_jpeg()[:-3000] + b"\xff\xd9")  # taken apart without trouble, but no whole picture
        result = self.picture("strip", *originals, "d.heic", "cut.jpg")
        self.assertEqual([os.path.basename(p) for p in result.outputs["files"]], ["a-clean.jpg", "b-clean.png", "c-clean.webp"])
        for path, data in zip(result.outputs["files"], originals.values()):
            clean = Path(path).read_bytes()
            self.assertEqual([value for value in PLANTED if value in clean], [], path)
            self.assertEqual(upright(clean), upright(data), path)
        self.assertRegex(result.log, r"warn: d.heic: .*use convert")
        self.assertIn("warn: cut.jpg: damaged", result.log)
        other = self.picture("strip", "a.jpg", out="x.png")
        self.assertEqual(other.exit_code, 1)
        self.assertIn("keeps the format", other.log)
        self.assertEqual(self.picture("strip", "a.jpg", "b.png", out="x.png").outputs["count"], 2)  # names a folder

    def test_names_of_results(self):  # AC12, R12, R16
        # Catches a suffix on the wrong action, -o ignored or used for the wrong thing, and an existing file replaced.
        self.put("photo.heic", saved(photo(), "HEIF"))
        self.put("photo.png")
        for action, name in (("convert", "photo.jpg"), ("resize", "photo-resized.png"), ("compress", "photo-compressed.png"),
                             ("crop", "photo-cropped.png"), ("rotate", "photo-rotated.png"), ("strip", "photo-clean.png")):
            with self.subTest(action):
                source = "photo.png"
                if action == "compress":  # it needs something to gain
                    source = "sub/photo.png"
                    self.put(source, full_png())
                result = self.picture(action, source, **SAVING.get(action, {}))
                self.assertEqual(result.outputs, {"files": [str(self.out / name)], "file": str(self.out / name), "count": 1},
                                 result.log)
        old = (self.out / "photo.jpg").read_bytes()
        both = self.picture("convert", "photo.heic", "photo.png").outputs
        self.assertEqual(both["files"], [str(self.out / "photo-2.jpg"), str(self.out / "photo-3.jpg")])
        self.assertNotIn("folder", both)
        self.assertEqual((self.out / "photo.jpg").read_bytes(), old)
        for out, name, format in (("a.webp", "a.webp", "WEBP"), ("b.JPEG", "b.JPEG", "JPEG"), ("v1.2", "v1.2.jpg", "JPEG")):
            path = self.picture("convert", "photo.png", out=out).outputs["file"]
            self.assertEqual((path, Image.open(path).format), (str(self.out / name), format))
        several = self.picture("convert", "photo.heic", "gone.png", "photo.png", out="set").outputs
        self.assertEqual(several["folder"], str(self.out / "set"))
        self.assertEqual(self.listing(self.out / "set"), ["photo-2.jpg", "photo.jpg"])

    def test_one_bad_image_does_not_stop_the_others(self):  # AC13
        # Catches a run that ends at the first failure, one that hides it, and success without any result.
        good = saved(photo(), "PNG")
        self.put("good.png", good)
        self.put("damaged.png", good[:-200])
        self.put("moving.webp", animated())
        result = self.picture("convert", "damaged.png", "moving.webp", "good.png")
        self.assertEqual((result.exit_code, result.outputs["files"]), (0, [str(self.out / "good.jpg")]), result.log)
        written = os.path.getsize(self.out / "good.jpg")
        self.assertRegex(result.log, r"wrote 1 of 3 images: [\d.]+ KB before, [\d.]+ KB after")
        self.assertGreater(written, 0)
        for log in (result.log, (bad := self.picture("convert", "damaged.png", "moving.webp")).log):
            self.assertIn("warn: damaged.png: damaged", log)
            self.assertRegex(log, "warn: moving.webp: animated")
        self.assertEqual((bad.exit_code, bad.outputs), (1, None))
        self.assertIn("error: picture: no image was written", bad.log)
        self.assertEqual(self.listing(), ["good.jpg"])

    def test_the_next_step_of_a_flow_can_use_the_file(self):  # AC14
        # Catches a relative or a part file's path in the outputs.
        self.put("photo.heic", saved(photo(), "HEIF"))
        self.out = self.work / "s1"
        self.out.mkdir()
        file = self.picture("convert", "photo.heic").outputs["file"]
        self.assertTrue(os.path.isabs(file) and os.path.isfile(file))
        self.assertEqual(self.picture("info", file).tables[0]["rows"][0][:3], ["photo.jpg", "JPEG", "64 x 48"])

    def test_a_folder_goes_into_one_new_folder(self):  # AC15
        # Catches results mixed into the out folder, lost subfolders, and a suffix on names that need none.
        for name in ("a.png", "b.PNG", "sub/a.png", ".hidden.png"):
            self.put(name)
        self.put("notes.txt", b"words")
        os.symlink(self.put("other.png", root=self.base), self.inn / "link.png")
        top = self.picture("convert", ".")
        self.assertEqual(self.listing(), ["Downloads-converted/a.jpg", "Downloads-converted/b.jpg"], top.log)
        self.assertEqual(top.outputs["folder"], str(self.out / "Downloads-converted"))
        self.assertEqual(top.outputs["file"], str(self.out / "Downloads-converted" / "a.jpg"))
        self.assertIn("1 file of another type", top.log)
        self.assertIn("Downloads-converted", top.log)
        locked = self.inn / "locked"
        locked.mkdir(mode=0)
        self.addCleanup(locked.chmod, 0o700)
        deep = self.picture("resize", ".", size="20", subfolders=True)
        self.assertIn("warn: locked: folder cannot be read", deep.log)
        self.assertIn("wrote 3 of 3 images", deep.log)  # a folder is not an image
        self.assertEqual(self.listing(self.out / "Downloads-resized"), ["a.png", "b.png", "sub/a.png"], deep.log)
        self.assertEqual(self.picture("resize", "sub", size="20", out="mine").outputs["files"], [str(self.out / "mine" / "a.png")])

    def test_a_folder_and_a_file_need_a_name_for_the_new_folder(self):  # AC15, R19
        # Catches a folder run without a clear place for its results, and an empty folder that counts as a success.
        self.put("a.png")
        self.put("sub/b.png")
        self.put("words/notes.txt", b"words")
        mixed = self.picture("convert", "a.png", "sub")
        self.assertEqual(mixed.error and mixed.error["code"], -32602)
        self.assertIn("-o", mixed.error["message"])
        self.assertEqual(os.listdir(self.out), [])
        self.assertEqual(self.picture("info", "a.png", "sub").outputs, {"count": 2})  # writes nothing, so needs no name
        self.assertEqual(self.picture("convert", "a.png", "sub", out="set").exit_code, 0)
        self.assertEqual(self.listing(), ["set/a.jpg", "set/b.jpg"])
        empty = self.picture("convert", "words")
        self.assertEqual(empty.exit_code, 1)
        self.assertIn("no images", empty.log)
        self.assertEqual(os.listdir(self.out), ["set"])

    def test_a_wrong_use_or_too_many_images_writes_nothing(self):  # AC1, AC16
        # Catches a limit that is looked at only after some images were written.
        for n in range(4):
            self.put(f"{n}.png")
        many = self.picture("convert", ".", env={"DOCK_PICTURE_MAX_FILES": "3"})
        self.assertEqual(many.exit_code, 1)
        self.assertIn("DOCK_PICTURE_MAX_FILES", many.log)
        above = self.picture("info", "0.png", env={"DOCK_PICTURE_MAX_FILES": "10001"})  # more rows than a table takes
        self.assertEqual(above.exit_code, 1)
        self.assertRegex(above.log, "DOCK_PICTURE_MAX_FILES .*10,000")
        for action, inputs in (("sharpen", {}), ("convert", {"size": "20"})):
            wrong = self.picture(action, "0.png", **inputs)
            self.assertEqual(wrong.error and wrong.error["code"], -32602, action)
        self.assertEqual(os.listdir(self.out), [])

    def test_progress_ends_at_the_number_of_images_and_ten_failures_are_named(self):  # AC17, R14
        # Catches a bar that stops short when images fail, and hundreds of lines for a folder of broken files.
        for n in range(12):
            self.put(f"bad{n:02}.png", b"words")
        for n in range(3):
            self.put(f"good{n}.png", saved(photo(mode="RGBA").convert("RGBA"), "PNG"))
        result = self.picture("convert", ".", to="jpg")
        self.assertEqual(result.outputs["count"], 3)
        last = result.bars[-1]
        self.assertEqual((last["percent"], last["done"]), (100, True))
        self.assertIn("15 of 15", last["message"])
        self.assertIn("0 of 15", result.bars[0]["message"])
        self.assertIn("bad00.png", result.bars[0]["message"])
        self.assertEqual(result.log.count("not a supported image"), 10)
        self.assertIn("and 2 more", result.log)
        self.assertIn("3 images: transparent parts became white", result.log)

    def test_a_single_failure_is_the_runs_message(self):  # AC8, R6
        # Catches "no image was written" without the reason, and a larger file from `compress`.
        self.put("small.jpg", saved(photo((640, 480)), "JPEG", quality=25))  # the lowest that picture itself uses
        result = self.picture("compress", "small.jpg")
        self.assertEqual(result.exit_code, 1)
        self.assertRegex(result.log, "^error: picture: small.jpg: already small")
        self.assertEqual(self.listing(), [])
        self.put("a.png")
        self.assertIn("--quality has no effect", self.picture("convert", "a.png", to="png", quality="low").log)

    def test_a_cancel_ends_the_run_and_leaves_the_out_folder_as_it_was(self):  # AC22
        # Catches the first results, a half-written part or the new folder left behind.
        self.put("a.png")
        marked = len(Path(self.put("b.png", saved(photo((30, 30)), "PNG"))).read_bytes())
        self.put("Downloads-converted/mine.txt", b"mine", root=self.out)
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        server.settimeout(20)
        script = self.stand_in(marked, [
            "os.write(int(sys.argv[2]), b'half a picture')",
            f"s = socket.create_connection(('127.0.0.1', {server.getsockname()[1]}))",
            "r, w = os.pipe()", "os.read(r, 1)"])
        for names in (["b.png"], ["."]):  # one image, and a folder of which one image is done already
            with self.subTest(names):
                times = []

                def cancel(send):
                    working, _ = server.accept()  # the child runs and has written something
                    self.addCleanup(working.close)
                    self.assertGreater(len(self.listing()), 1)
                    times.append(time.monotonic())
                    send(method="cancel")

                result = self.picture("convert", *names, instead=script, started=cancel)
                self.assertLess(time.monotonic() - times[0], 2)
                self.assertEqual(result.error and result.error["code"], -32800)
                self.assertEqual(self.listing(), ["Downloads-converted/mine.txt"])
                self.assertEqual(os.listdir(self.out), ["Downloads-converted"])

    def test_a_full_disk_ends_the_run_and_leaves_the_out_folder_as_it_was(self):  # AC22
        # Catches a run that goes on image by image on a full disk, or keeps a part of the results.
        self.put("a.png")
        marked = len(Path(self.put("b.png", saved(photo((30, 30)), "PNG"))).read_bytes())
        self.put("c.png")
        script = self.stand_in(marked, ["print('{\"error\": \"full\"}')"])
        for names in (["a.png", "b.png", "c.png"], ["."]):
            result = self.picture("convert", *names, instead=script)
            self.assertEqual(result.exit_code, 1)
            self.assertIn("error: picture: the disk is full", result.log)
            self.assertEqual(os.listdir(self.out), [])


if __name__ == "__main__":
    pytest.main([__file__])
