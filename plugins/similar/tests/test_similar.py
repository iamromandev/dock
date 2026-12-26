"""The similar command, driven over stdio as dock does it. The test is the host."""

import base64
import io
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest import mock

import pytest
from PIL import Image
from test_look import DATE, SECRET, exif_with, saved, scene

from commands import run as command

SRC = Path(__file__).resolve().parent.parent / "src"
# says on stderr that an image was opened
TELL_OPEN = ("import sys\nfrom work import child\nreal = child.open_image\n"
             "child.open_image = lambda path: (sys.stderr.write('OPENED\\n'), real(path))[1]\n")


class Result:
    def __init__(self, messages, stderr):
        params = {name: [m["params"] for m in messages if m.get("method") == name] for name in ("log", "bar")}
        self.log = "".join(f"{x['level']}: {x['message']}\n" for x in params["log"])
        self.bars = [bar["message"] for bar in params["bar"]]
        self.last_bar = params["bar"][-1] if params["bar"] else None
        reply = next(m for m in messages if m.get("id") == 2)
        self.error = reply.get("error")
        self.exit_code = reply.get("result", {}).get("exit_code")
        self.outputs = reply.get("result", {}).get("outputs")
        self.told = self.log + "".join(self.bars) + json.dumps(self.error) + stderr  # what can end up in a log


class Host:
    def __init__(self, base):
        self.base = base
        self.inn, self.out, self.work = base / "Holiday", base / "out", base / "work"
        for folder in (self.inn, self.out, self.work):
            folder.mkdir()

    def put(self, name, data):
        path = self.inn / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def listing(self):
        return sorted(os.listdir(self.out))

    def run(self, *files, patch="", env=None, started=None, **inputs):
        """Runs the command. `patch` is code run in the plugin before it starts; `started(cancel)` is called once the
        command has been sent."""
        clean = {k: v for k, v in os.environ.items() if not k.startswith("DOCK_SIMILAR")}
        code = (f"import runpy, sys\nsys.path.insert(0, {str(SRC)!r})\n{patch}\n"
                f"runpy.run_path({str(SRC / 'main.py')!r}, run_name='__main__')")
        proc = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env={**clean, **(env or {})})
        guard = threading.Timer(30, proc.kill)  # a hung plugin fails the test instead of blocking it
        guard.start()
        messages = []
        try:
            assert proc.stdin and proc.stdout

            def send(**msg):
                assert proc.stdin
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
                proc.stdin.flush()

            send(id=1, method="initialize", params={})
            given = {"files": list(files), **inputs} if files else inputs
            send(id=2, method="invoke", params={"command": "similar", "inputs": given, "cwd": str(self.out),
                                                "in_dir": str(self.inn), "work": str(self.work)})
            if started:
                started(lambda: send(method="cancel"))
            for line in proc.stdout:
                messages.append(message := json.loads(line))
                if message.get("id") == 2:
                    break
            _, stderr = proc.communicate()
        finally:
            guard.cancel()
            proc.kill()
            proc.wait()
        return Result(messages, stderr)


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path.resolve())


def pictures(page):
    """The decoded thumbnails of a page."""
    return [base64.b64decode(data) for data in re.findall(r'src="data:image/jpeg;base64,([^"]*)"', page)]


# Catches a photo's location or camera on the page or in a thumbnail, its preview picture used for the thumbnail, a
# name or a date in the log, and a changed input (AC13, AC16, AC22).
def test_a_run_writes_the_page_and_tells_nothing_private(host):
    original = scene()
    preview = Image.new("RGB", (160, 120), (255, 0, 255))
    host.put("Kitchen.jpg", saved(original, "MPO", save_all=True, append_images=[preview], exif=exif_with(),
                                  comment=SECRET.encode()))
    host.put("Balcony.jpg", saved(original.resize((400, 300)), "JPEG"))
    for seed, name in enumerate(("Cellar.png", "Garden.png", "Attic.png"), 2):
        host.put(name, saved(scene(seed), "PNG"))
    host.put("notes.txt", b"words")
    assert SECRET.encode() in (host.inn / "Kitchen.jpg").read_bytes()

    def state():
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in host.inn.iterdir()}

    before = state()
    result = host.run(".")
    path = host.out / "Holiday-similar.html"
    assert (result.exit_code, result.outputs) == (0, {"file": str(path), "groups": 1, "extras": 1}), result.told
    assert host.listing() == ["Holiday-similar.html"] and state() == before
    page = path.read_text()
    assert "Kitchen.jpg" in page and "Balcony.jpg" in page and "3 February 2031, 04:05:06" in page
    thumbnails = pictures(page)
    assert len(thumbnails) == 2
    for secret in (SECRET, "PLANTED", "56.0"):
        assert secret not in page and secret not in result.told
    for data in thumbnails:
        assert SECRET.encode() not in data
        small = Image.open(io.BytesIO(data))
        assert dict(small.getexif()) == {} and "comment" not in small.info
        red, green, blue = small.convert("RGB").resize((1, 1), Image.Resampling.BOX).tobytes()
        assert not (red > 200 and blue > 200 and green < 60)
    for private in ("Kitchen", "Balcony", "Cellar", "notes", DATE, "2031"):
        assert private not in result.told, private
    assert result.bars[-1] == "5 of 5 images read" and result.last_bar
    assert (result.last_bar["percent"], result.last_bar["done"]) == (100, True)
    lines = result.log.splitlines()
    assert "info: 1 file of another type not used" in lines
    assert re.fullmatch(r"info: 1 group, 1 photo besides the suggested one \(\d+ KB\): saved Holiday-similar\.html",
                        lines[-1]), lines


# Catches a run that ends at a bad image, names printed although the page lists them, and a page for one image (AC14).
def test_a_bad_image_is_listed_and_fewer_than_two_good_ones_fail(host):
    host.put("one.png", saved(scene(), "PNG"))
    host.put("copy.png", saved(scene(), "PNG"))
    host.put("broken.png", saved(scene(2), "PNG")[:-400])
    host.put("moving.webp", saved(scene(3), "WEBP", save_all=True, append_images=[scene(4)]))
    result = host.run(".")
    assert (result.exit_code, result.outputs and result.outputs["groups"]) == (0, 1), result.told
    page = (host.out / "Holiday-similar.html").read_text()
    assert "broken.png: damaged" in page and "moving.webp: animated" in page
    assert "warn: 2 images couldn&#x27;t be used" not in result.log
    assert "warn: 2 images couldn't be used: the page lists them" in result.log
    assert "broken" not in result.told and "moving" not in result.told

    alone = host.run("one.png", "broken.png", "moving.webp")
    assert (alone.exit_code, alone.outputs) == (1, None), alone.told
    assert "warn: broken.png: damaged" in alone.log and "warn: moving.webp: animated" in alone.log
    assert "error: similar: fewer than two images can be compared" in alone.log
    assert host.listing() == ["Holiday-similar.html"]


def test_two_different_pictures_give_no_page(host):  # AC15
    host.put("a.png", saved(scene(), "PNG"))
    host.put("b.png", saved(scene(2), "PNG"))
    result = host.run(".")
    assert (result.exit_code, result.outputs) == (0, {"groups": 0, "extras": 0}), result.told
    assert result.log == "info: no similar photos among 2 images\n"
    assert host.listing() == []


# Catches a page that follows the order of the names, and a wrong or taken name (AC8, AC12).
def test_the_order_of_the_names_changes_nothing_and_no_page_is_replaced(host):
    names = ["a.png", "b.png", "c.png", "d.png"]
    for name, seed in zip(names, (1, 2, 1, 2)):
        host.put(name, saved(scene(seed), "PNG"))
    first, second = host.run(*names), host.run(*reversed(names))
    assert first.outputs and first.outputs["groups"] == 2, first.told
    assert second.outputs == {**first.outputs, "file": str(host.out / "similar-2.html")}
    assert (host.out / "similar.html").read_bytes() == (host.out / "similar-2.html").read_bytes()
    assert host.run(".", output="trip").outputs == {**first.outputs, "file": str(host.out / "trip.html")}
    assert host.listing() == ["similar-2.html", "similar.html", "trip.html"]


# Catches a file read before the inputs or the number of images are checked (AC3, AC17).
def test_a_wrong_use_or_too_many_images_reads_nothing(host):
    for n in range(4):
        host.put(f"{n}.png", saved(scene(n), "PNG"))
    (host.base / "outside.png").write_bytes(saved(scene(), "PNG"))
    for inputs in ({}, {"files": []}, {"files": "0.png"}, {"files": [""]}, {"files": [1]},
                   {"files": ["."], "output": 5}):
        wrong = host.run(patch=TELL_OPEN, **inputs)
        assert wrong.error and wrong.error["code"] == -32602 and "OPENED" not in wrong.told, (inputs, wrong.told)
    for files, inputs, words in (
            ((".",), {"env": {"DOCK_SIMILAR_MAX_FILES": "3"}}, "more than 3 images (DOCK_SIMILAR_MAX_FILES)"),
            (("0.png", "../outside.png"), {}, "must be inside the in folder"),
            (("0.png",), {}, "at least two images are needed"),
            (("0.png", "0.png"), {}, "at least two images are needed"),
            ((".",), {"output": "a/b"}, "plain name")):
        failed = host.run(*files, patch=TELL_OPEN, **inputs)
        assert failed.exit_code == 1 and words in failed.log and "OPENED" not in failed.told, (files, failed.told)
    assert host.listing() == []


# Catches a run that hangs: the pool stops the call on an error, and then nothing of the worker gets through.
def test_an_error_while_images_are_read_is_a_plain_failure(host):
    host.put("a.png", saved(scene(), "PNG"))
    host.put("b.png", saved(scene(2), "PNG"))
    result = host.run(".", patch=("from work import child\ndef look(*a, **k):\n    raise OSError('a.png')\n"
                                  "child.look = look\n"))
    assert (result.exit_code, result.log) == (1, "error: similar failed: OSError\n"), result.told


# Catches a bar that changes for every one of 2,000 images, and one that never shows the last.
def test_the_bar_changes_at_most_five_times_a_second():  # AC16
    clock = [100.0]
    with mock.patch.object(command.ui, "bar") as bar, mock.patch.object(command.time, "monotonic", lambda: clock[0]):
        progress = command.Progress(40)
        for done in range(1, 41):
            clock[0] += 0.05
            progress.tell(done)
    messages = [call.kwargs["message"] for call in bar.call_args_list]
    assert len(messages) <= 12 and messages[-1] == "40 of 40 images read"


# Catches a --subfolders that isn't passed on, and a page that doesn't say where a photo lies.
def test_only_subfolders_finds_a_copy_below(host):  # AC19
    host.put("a.png", saved(scene(), "PNG"))
    host.put("b.png", saved(scene(2), "PNG"))
    host.put("Trip/copy.png", saved(scene(), "PNG"))
    assert host.run(".").outputs == {"groups": 0, "extras": 0}
    result = host.run(".", subfolders=True)
    assert result.outputs and result.outputs["groups"] == 1, result.told
    assert "Trip/copy.png" in (host.out / "Holiday-similar.html").read_text()


# Catches a --match that isn't passed on, the wrong default and a value taken for one of the three (AC20).
def test_each_looser_setting_finds_one_more_group(host):
    # pairs that differ in brightness alone, by 10, 27 and 35 of 255: within the limits of 25, 30 and 40
    for seed, lighter in ((1, 10), (2, 27), (3, 35)):
        dark = scene(seed).convert("L").point(lambda v: 40 + v * 120 // 255)
        host.put(f"{seed}a.png", saved(dark, "PNG"))
        host.put(f"{seed}b.png", saved(dark.point(lambda v, lighter=lighter: v + lighter), "PNG"))
    found = [host.run(".", **options).outputs for options in ({"match": "strict"}, {}, {"match": "loose"})]
    assert [outputs and outputs["groups"] for outputs in found] == [1, 2, 3]
    for inputs in ({"match": "exact"}, {"match": 1}, {"subfolders": "yes"}):
        wrong = host.run(".", patch=TELL_OPEN, **inputs)
        assert wrong.error and wrong.error["code"] == -32602 and "OPENED" not in wrong.told, wrong.told
    assert "strict, normal or loose" in host.run(".", match="exact").error["message"]


def cancelled_at(host, patch, when_held):
    """Runs the command with `patch`, which connects to the address in `ADDRESS` when the run is where it is to be
    cancelled. Returns the result and the seconds from the cancel to the end."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(20)
        at = []

        def started(cancel):
            with server.accept()[0]:
                when_held()
                at.append(time.monotonic())
                cancel()

        result = host.run(".", patch=f"ADDRESS = {server.getsockname()!r}\n{patch}", started=started)
    return result, time.monotonic() - at[0]


def test_a_cancel_while_images_are_read_leaves_the_out_folder_as_it_was(host):  # AC23
    # Catches a run that waits for its children.
    for n in range(6):
        host.put(f"{n}.png", saved(scene(n, (80, 60)), "PNG"))
    (host.out / "mine.html").write_text("mine")
    (host.base / "child.py").write_text("import os, socket, sys\n"
                                        "s = socket.create_connection((sys.argv[1], int(sys.argv[2])))\n"
                                        "r, w = os.pipe()\nos.read(r, 1)\n")
    patch = ("import subprocess\nfrom work import child\nreal = subprocess.Popen\n"
             f"child.LOOK = {str(host.base / 'child.py')!r}\n"
             "child.subprocess.Popen = lambda args, **more: real([*args, ADDRESS[0], str(ADDRESS[1])], **more)\n")
    result, seconds = cancelled_at(host, patch, lambda: None)
    assert result.error and result.error["code"] == -32800, result.told
    assert seconds < 2 and host.listing() == ["mine.html"]


def test_a_cancel_while_the_page_is_saved_leaves_the_out_folder_as_it_was(host):  # AC23
    # Catches a page written outside files.Outputs(), which a cancel then leaves behind.
    host.put("a.png", saved(scene(), "PNG"))
    host.put("b.png", saved(scene(), "PNG"))
    patch = ("import os, socket\nfrom plugkit import cancel\nreal = os.link\n"
             "def link(part, path):\n    real(part, path)\n    held = socket.create_connection(ADDRESS)\n"
             "    cancel.cancelled.wait(20)\nos.link = link\n")
    written = []
    result, seconds = cancelled_at(host, patch, lambda: written.extend(host.listing()))
    assert "Holiday-similar.html" in written  # it was held with the page in place
    assert result.error and result.error["code"] == -32800, result.told
    assert seconds < 2 and host.listing() == []
