"""The describe command, driven over stdio as dock does it. The test is the host, so it also answers for the model."""

import base64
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
from unittest import mock

from PIL import Image

from commands import run as command
from text.entry import Entry

SRC = Path(__file__).resolve().parent.parent / "src"
OFF = "cannot reach the Ollama server at http://host.docker.internal:11434: refused. Start it with: ollama serve"
SECRET = "PLANTED-4711"


def picture(n=0, format="PNG", **options):
    """The bytes of an image; each `n` gives another one."""
    out = io.BytesIO()
    Image.new("RGB", (40 + n, 30), (200, 30, 30)).save(out, format, **options)
    return out.getvalue()


def answer(description="A red drum on a floor.", **more):
    return {"description": description, "keywords": ["drum", "red", "music"], "text": "", **more}


def numbered(number, params):
    """The answer of a model that works: the number of the call is in the description."""
    return answer(f"A red drum with the number {number}.")


class Result:
    def __init__(self, messages, stderr, calls):
        self.calls = calls  # the params of each llm.chat
        params = {name: [m["params"] for m in messages if m.get("method") == name] for name in ("log", "bar", "output")}
        self.log = "".join(f"{x['level']}: {x['message']}\n" for x in params["log"])
        self.bars = [bar["message"] for bar in params["bar"]]
        self.last_bar = params["bar"][-1] if params["bar"] else None
        self.printed = "".join(x["text"] for x in params["output"])
        reply = next(m for m in messages if m.get("id") == 2)
        self.error = reply.get("error")
        self.exit_code = reply.get("result", {}).get("exit_code")
        self.outputs = reply.get("result", {}).get("outputs")
        self.told = self.log + "".join(self.bars) + json.dumps(self.error) + stderr  # what can end up in a log


class Describe(unittest.TestCase):
    def setUp(self):
        self.base = base = Path(tempfile.mkdtemp(prefix="dock-describe-")).resolve()
        self.addCleanup(shutil.rmtree, base)
        self.inn, self.out, self.work, self.data = base / "Holiday", base / "out", base / "work", base / "data"
        for folder in (self.inn, self.out, self.work, self.data):
            folder.mkdir()

    def put(self, *names, content=None):
        """One image for each name, all different."""
        for name in names:
            path = self.inn / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(picture(len(list(self.inn.rglob("*")))) if content is None else content)

    def describe(self, *files, model_says=numbered, env=None, hang=False, data=True, **inputs):
        """Runs the command. `model_says(number of the call, params)` gives what the model answers, a message (str) for a
        failure, a dict with `raw` for the whole answer, or None to cancel the run instead. With `hang`
        the child process is one that never ends, and a cancel is sent once it runs."""
        clean = {k: v for k, v in os.environ.items() if not k.startswith("DOCK_DESCRIBE")}
        code = f"import runpy, sys\nsys.path.insert(0, {str(SRC)!r})\n"
        if hang:
            server = socket.create_server(("127.0.0.1", 0))
            self.addCleanup(server.close)
            server.settimeout(20)
            (self.base / "child.py").write_text(
                f"import os, socket\ns = socket.create_connection(('127.0.0.1', {server.getsockname()[1]}))\n"
                "r, w = os.pipe()\nos.read(r, 1)\n")
            code += f"from work import child\nchild.SHRINK = {str(self.base / 'child.py')!r}\n"
        code += f"runpy.run_path({str(SRC / 'main.py')!r}, run_name='__main__')"
        proc = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env={**clean, **(env or {})})
        guard = threading.Timer(60, proc.kill)  # a hung plugin fails the test instead of blocking it
        guard.start()
        self.cancelled_at = None
        messages, calls = [], []
        try:
            assert proc.stdin and proc.stdout

            def send(**msg):
                assert proc.stdin
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
                proc.stdin.flush()

            def cancel():
                self.cancelled_at = time.monotonic()
                send(method="cancel")

            send(id=1, method="initialize", params={"data_dir": str(self.data)} if data else {})
            given = {"files": list(files), **inputs} if files else inputs
            send(id=2, method="invoke", params={"command": "describe", "inputs": given, "cwd": str(self.out),
                                                "in_dir": str(self.inn), "work": str(self.work)})
            if hang:
                self.addCleanup(server.accept()[0].close)
                cancel()
            for line in proc.stdout:
                messages.append(message := json.loads(line))
                if message.get("method") == "llm.chat":
                    calls.append(message["params"])
                    says = model_says(len(calls), message["params"])
                    if says is None:
                        cancel()
                    elif isinstance(says, str):
                        send(id=message["id"], error={"code": -32000, "message": says})
                    else:
                        raw = says.get("raw") or {"content": json.dumps(says), "image": True}
                        send(id=message["id"], result=raw)
                if message.get("id") == 2:
                    break
            _, stderr = proc.communicate()
        finally:
            guard.cancel()
            proc.kill()
            proc.wait()
        return Result(messages, stderr, calls)

    def headings(self, name):
        return [line[3:] for line in (self.out / name).read_text().splitlines() if line.startswith("## ")]

    def listing(self):
        return sorted(os.listdir(self.out))

    def test_one_image_is_described_printed_and_saved_and_nothing_private_is_told(self):  # AC12, AC13, AC17, AC21
        # Catches a photo's location sent to the model, and a description in a log line.
        exif = Image.Exif()
        exif[0x010F] = SECRET
        exif.get_ifd(0x8825).update({1: "N", 2: (48.0, 7.0, 24.0), 29: SECRET})
        self.put("sign.jpg", content=picture(format="JPEG", exif=exif))
        self.assertIn(SECRET.encode(), (self.inn / "sign.jpg").read_bytes())
        result = self.describe("sign.jpg", model_says=lambda *_: answer("A quiet lighthouse by the sea.", text="NORDKAPP"))
        entry = "## sign.jpg\n\nA quiet lighthouse by the sea.\n\nKeywords: drum, red, music\n\nText: NORDKAPP\n"
        path = self.out / "sign-description.md"
        self.assertEqual((result.exit_code, result.outputs), (0, {"file": str(path), "count": 1}), result.told)
        self.assertEqual((result.printed, path.read_text()), (entry, entry))
        self.assertIn("sign-description.md", result.log)
        [call] = result.calls
        sent = base64.b64decode(call["image"])
        self.assertEqual((call["model"], sent[:3]), ("qwen2.5vl:7b", b"\xff\xd8\xff"))
        self.assertNotIn(SECRET.encode(), sent)
        self.assertEqual(dict(Image.open(io.BytesIO(sent)).getexif()), {})
        for private in (SECRET, "lighthouse", "NORDKAPP", "Describe this", call["image"][:40]):
            self.assertNotIn(private, result.told)
        [kept] = [p for p in self.data.rglob("*") if p.is_file()]
        for private in ("sign", "Holiday", SECRET):
            self.assertNotIn(private, str(kept.relative_to(self.data)) + kept.read_text())

    def test_progress_of_several_images(self):  # AC12, R16
        # Catches a bar that names the image before during a call of 25 s, and hundreds of descriptions on the screen.
        self.put(*(f"{n}.png" for n in range(1, 6)))
        result = self.describe(".")
        self.assertEqual(result.outputs, {"file": str(self.out / "Holiday-descriptions.md"), "count": 5}, result.told)
        self.assertEqual(result.printed, "")
        self.assertNotIn("A red drum", result.told)
        for n in range(1, 6):
            shown = [bar for bar in result.bars if f"now {n}.png" in bar]
            self.assertIn(f"{n - 1} of 5 done", shown[-1])
            self.assertEqual("left" in shown[-1], n >= 3, shown)
        assert result.last_bar
        self.assertEqual((result.last_bar["percent"], result.last_bar["done"]), (100, True))
        self.assertIn("5 of 5", result.last_bar["message"])
        self.assertIn("described 5 of 5 images", result.log)
        self.assertNotIn("memory", result.log)

    def test_the_time_left_counts_only_the_time_of_the_model(self):  # R16
        # Catches an estimate that remembered images, done in no time, make far too short.
        with mock.patch.object(command.ui, "bar") as bar:
            progress = command.Progress(200)
            for number, seconds in enumerate((20, 30, None)):  # the third comes from memory
                progress.now(number, "a.png")
                if seconds:
                    progress.asked(seconds)
            progress.now(8, "b.png")
            progress.show()
        self.assertEqual(bar.call_args.kwargs["message"], "8 of 200 done, now b.png, about 1 h 20 min left")
        for seconds, words in ((20, "less than a minute left"), (45, "about 1 min left"), (3570, "about 1 h 0 min left"),
                               (100, "about 2 min left")):
            self.assertEqual(command.left(seconds), words)

    def test_one_bad_image_does_not_stop_the_others(self):  # AC11, R14
        # Catches a run that ends at the first failure, one that hides it, and a file without an entry.
        self.put("good.png")
        self.put("damaged.png", content=picture()[:60])
        self.put("moving.webp", content=picture(format="WEBP", save_all=True, append_images=[Image.new("RGB", (40, 30))]))
        self.put("notes.txt", content=b"words")
        result = self.describe(".")
        self.assertEqual((result.exit_code, len(result.calls)), (0, 1), result.told)
        self.assertEqual(self.headings("Holiday-descriptions.md"), ["good.png"])
        self.assertIn("described 1 of 3 images", result.log)
        self.assertIn("1 file of another type", result.log)
        bad = self.describe("damaged.png", "moving.webp")
        for log in (result.log, bad.log):
            self.assertIn("warn: damaged.png: damaged", log)
            self.assertIn("warn: moving.webp: animated", log)
        self.assertEqual((bad.exit_code, bad.outputs), (1, None))
        self.assertIn("error: describe: no image was described", bad.log)
        self.assertEqual(self.listing(), ["Holiday-descriptions.md"])

    def test_an_answer_of_no_use_is_asked_for_once_more(self):  # AC9
        self.put("a.png", "b.png")
        chinese = answer("一只红色的鼓放在地板上。", keywords=["鼓", "红色", "音乐"])
        says = [chinese, answer(), answer(""), chinese]
        result = self.describe("a.png", "b.png", model_says=lambda number, _: says[number - 1])
        self.assertEqual((len(result.calls), result.outputs and result.outputs["count"]), (4, 1), result.told)
        self.assertIn("warn: b.png: the model gave no usable description", result.log)
        self.assertEqual(self.headings("descriptions.md"), ["a.png"])

    def test_a_model_that_cannot_be_used_ends_the_run_at_the_first_image(self):  # AC5, AC6
        # Catches "Ollama is off" once for each image, and a description of a picture the model never saw.
        self.put("a.png", "b.png", "c.png")
        for says, words in (("model qwen2.5:7b can't see images; use a vision model such as qwen2.5vl:7b", "qwen2.5:7b"),
                            ('model x is not installed; run "ollama pull x"', "ollama pull x"), (OFF, "ollama serve"),
                            ("dev.dock.llm is not installed: run dock plugin install plugins/llm", "plugins/llm"),
                            ("dev.dock.llm is too old for images: run dock plugin install plugins/llm", "too old"),
                            ({"raw": {"content": json.dumps(answer())}}, "update dock")):
            with self.subTest(words):
                result = self.describe(".", model_says=lambda *_: says)
                self.assertEqual((result.exit_code, len(result.calls), self.listing()), (1, 1, []), result.told)
                self.assertEqual(result.log.count("\n"), 1)
                self.assertRegex(result.log, f"^error: describe: .*{words}")
                self.assertNotIn("remembered", result.log)

    def test_a_run_that_has_to_stop_says_how_many_are_remembered(self):
        # Catches a file with half the images, and a user who thinks an hour of work is lost.
        self.put(*(f"{n}.png" for n in range(1, 6)))
        result = self.describe(".", model_says=lambda number, _: answer() if number < 3 else OFF)
        self.assertEqual((result.exit_code, len(result.calls), self.listing()), (1, 3, []), result.told)
        self.assertRegex(result.log, r"^error: describe: cannot reach the Ollama server .*2 of 5 images .*remembered")
        self.assertEqual(result.log.count("\n"), 1)
        self.assertEqual(len(self.describe(".").calls), 3)
        shutil.rmtree(self.data)
        self.data.write_text("")  # nothing can be remembered, so nothing may be promised
        broken = self.describe(".", model_says=lambda number, _: answer() if number < 3 else OFF)
        self.assertNotRegex(broken.log, r"2 of 5 images .*remembered")

    def test_a_stopped_run_goes_on_where_it_was(self):  # AC16
        # Catches answers kept only at the end of the run, a memory that goes by name, and one that ignores --model.
        self.put(*(f"{n}.png" for n in range(1, 6)))
        first = self.describe(".", model_says=lambda number, params: numbered(number, params) if number < 4 else None)
        self.assertEqual((first.error and first.error["code"], len(first.calls), self.listing()), (-32800, 4, []))
        second = self.describe(".", model_says=lambda number, params: numbered(number + 3, params))
        self.assertEqual((len(second.calls), second.outputs and second.outputs["count"]), (2, 5), second.told)
        self.assertIn("3 of 5 from memory", second.log)
        self.assertEqual(self.headings("Holiday-descriptions.md"), [f"{n}.png" for n in range(1, 6)])
        numbers = [line[-2] for line in (self.out / "Holiday-descriptions.md").read_text().splitlines() if "number" in line]
        self.assertEqual(numbers, list("12345"))
        shutil.copy(self.inn / "2.png", self.inn / "renamed.png")
        copy = self.describe("renamed.png")
        self.assertEqual((copy.calls, self.headings("renamed-description.md")), ([], ["renamed.png"]))
        self.assertIn("from memory", copy.log)
        other = self.describe(".", model="other")
        self.assertEqual({call["model"] for call in other.calls}, {"other"})
        self.assertEqual(len(other.calls), 5)  # the copy is the same picture

    def test_forget_removes_what_is_remembered(self):  # AC18
        self.put(*(f"{n}.png" for n in range(1, 6)))
        self.describe(".")
        forgot = self.describe(forget=True)
        self.assertEqual((forgot.exit_code, forgot.outputs, forgot.calls), (0, {"count": 5}, []), forgot.told)
        self.assertIn("5 remembered descriptions", forgot.log)
        self.assertEqual(len(self.describe(".").calls), 5)
        self.assertEqual(self.listing(), ["Holiday-descriptions-2.md", "Holiday-descriptions.md"])

    def test_a_wrong_use_or_too_many_images_asks_nothing(self):  # AC14, AC18
        # Catches --forget that takes images along, and an empty name that stands for the whole in folder.
        self.put(*(f"{n}.png" for n in range(1, 5)))
        self.describe("1.png")
        for inputs in ({}, {"files": []}, {"files": ["1.png"], "forget": True}, {"forget": True, "model": "x"},
                       {"files": "1.png"}, {"files": [""]}, {"files": [1]}, {"files": ["1.png"], "model": 5},
                       {"files": ["1.png"], "subfolders": "yes"}):
            with self.subTest(inputs):
                wrong = self.describe(**inputs)
                self.assertEqual((wrong.error and wrong.error["code"], wrong.calls), (-32602, []), wrong.told)
        for inputs, words in (({"env": {"DOCK_DESCRIBE_MAX_FILES": "3"}}, "DOCK_DESCRIBE_MAX_FILES"),
                              ({"output": "a/b"}, "plain name")):
            failed = self.describe(".", **inputs)
            self.assertEqual((failed.exit_code, failed.calls), (1, []))
            self.assertIn(words, failed.log)
        self.assertEqual(self.listing(), ["1-description.md"])
        self.assertEqual(self.describe("1.png").calls, [])  # still remembered

    def test_memory_that_does_not_work_only_gives_a_note(self):  # AC19
        # Catches a run that fails, or complains once for each image.
        self.put("1.png", "2.png", "3.png")
        self.describe(".")
        for file in (self.data / "answers").iterdir():
            file.write_text("{")
        damaged = self.describe(".")
        shutil.rmtree(self.data)
        self.data.write_text("")
        for result in (damaged, self.describe("."), self.describe(".", data=False)):
            self.assertEqual((len(result.calls), result.outputs and result.outputs["count"]), (3, 3), result.told)
            self.assertEqual(result.log.count("warn: "), 1, result.log)
            self.assertRegex(result.log, "warn: .*remember")

    def test_the_same_image_twice_in_a_run_is_asked_once(self):
        # Catches a second call of 25 s for a copy, also when nothing can be remembered.
        self.put("a.png", "b.png", content=picture())
        result = self.describe(".", data=False)
        self.assertEqual((len(result.calls), self.headings("Holiday-descriptions.md")), (1, ["a.png", "b.png"]))
        self.assertNotIn("from memory", result.log)
        self.describe(".")
        self.assertIn("2 of 2 from memory", self.describe(".").log)

    def test_images_the_model_always_fails_on_do_not_block_later_runs(self):
        # Catches a second run that takes the good ones from memory, so that its only calls fail, and ends at them.
        self.put(*(f"{n}.png" for n in range(1, 10)))
        first = self.describe(".", model_says=lambda number, _: answer() if number % 2 == 0 else "model runner failed")
        again = self.describe(".", model_says=lambda *_: "model runner failed")
        for result, calls in ((first, 9), (again, 5)):
            self.assertEqual((result.exit_code, len(result.calls), result.outputs and result.outputs["count"]), (0, calls, 4),
                             result.told)
        self.assertIn("4 of 4 from memory", again.log)

    def test_neighbours_the_model_always_fails_on_stop_only_the_first_run(self):  # R14, R15
        # Catches a run that ends at the same five each time, and one that doesn't say which they are.
        self.put(*(f"{n:02}.png" for n in range(1, 13)))

        odd = {Image.open(self.inn / f"{n:02}.png").width for n in range(4, 9)}  # each image has a width of its own

        def says(number, params):
            width = Image.open(io.BytesIO(base64.b64decode(params["image"]))).width
            return "model runner failed" if width in odd else answer()

        first, second = self.describe(".", model_says=says), self.describe(".", model_says=says)
        self.assertEqual((first.exit_code, len(first.calls)), (1, 8), first.told)
        self.assertRegex(first.log, r"error: describe: model runner failed \(5 images in a row\).*3 of 12 images .*remembered")
        self.assertEqual((second.exit_code, len(second.calls)), (0, 9), second.told)
        self.assertEqual(self.headings("Holiday-descriptions.md"),
                         ["01.png", "02.png", "03.png", "09.png", "10.png", "11.png", "12.png"])
        for result in (first, second):
            self.assertEqual([f"{n:02}" for n in range(1, 13) if f"warn: {n:02}.png: model runner" in result.log],
                             ["04", "05", "06", "07", "08"])
        self.assertIn("removed 7 remembered", self.describe(forget=True).log)

    def test_every_image_that_is_not_described_is_named(self):  # R14
        self.put("good.png")
        for n in range(12):
            self.put(f"bad{n}.png", content=picture()[:60] + bytes([n]))
        result = self.describe(".")
        self.assertEqual(result.log.count("damaged"), 12)
        self.assertIn("described 1 of 13 images", result.log)

    def test_an_image_that_changes_while_it_is_read_is_not_remembered(self):
        # Catches the answer for the new picture filed under the old one.
        self.put("a.png")
        source = mock.Mock(path=str(self.inn / "a.png"))
        ctx = mock.Mock(data_dir=str(self.data), call=mock.Mock())

        def shrink(*_, **__):
            os.utime(source.path, ns=(1, 1))
            return b"jpeg"

        with mock.patch.object(command.child, "shrink", shrink):
            model = mock.Mock()
            model.ask.return_value, model.name = Entry("A red drum.", ("a", "b", "c"), ""), "m"
            describer = command.Describer(model, ctx, command.Progress(1), lambda: None)
            describer.one(source)
        self.assertEqual((list((self.data / "answers").iterdir()), describer.known), ([], {}))

    def test_a_cancel_ends_the_run_and_leaves_the_out_folder_as_it_was(self):  # AC22
        # Catches a run that waits for the child or for the model's answer.
        self.put("a.png")
        (self.out / "mine.md").write_text("mine")
        for what, options in (("child", {"hang": True}), ("model", {"model_says": lambda *_: None})):
            with self.subTest(what):
                result = self.describe("a.png", **options)
                assert self.cancelled_at
                self.assertLess(time.monotonic() - self.cancelled_at, 2)
                self.assertEqual(result.error and result.error["code"], -32800)
                self.assertEqual(self.listing(), ["mine.md"])

    def test_a_flow_step_reads_and_writes_in_the_work_folder(self):  # AC15
        # Catches a relative path in the outputs, or one of the temporary part.
        (self.work / "s1").mkdir()
        (self.work / "s1" / "a.png").write_bytes(picture())
        self.out = self.work / "s2"
        self.out.mkdir()
        result = self.describe(str(self.work / "s1" / "a.png"), output="notes")
        self.assertEqual(result.outputs, {"file": str(self.work / "s2" / "notes.md"), "count": 1}, result.told)
        self.assertEqual(self.headings("notes.md"), ["a.png"])


if __name__ == "__main__":
    unittest.main()
