"""The child process that opens one image: its limits, and what the parent makes of a child that goes wrong.
A stand-in script takes the place of work/picture.py where the real one would not misbehave."""

import dataclasses
import io
import json
import os
import struct
import sys
import threading
import time
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from plugkit.cancel import Call, Cancelled, Failure

from commands import run
from commands.options import parse
from files.sources import MAX_BYTES, Source
from work import child

SECRET = "PLANTED-SECRET"
WORK = str(Path(child.__file__).parent)
BLOCK = "import os\nr, w = os.pipe()\nos.read(r, 1)\n"  # waits for a byte that never comes
REAL = f"import sys\nsys.path.insert(0, {WORK!r})\nimport picture\n"  # then a change, then RUN
RUN = "\npicture.main(sys.argv[1:])"
GOOD = {"format": "PNG", "width": 8, "height": 6, "size": 5, "notes": [], "location": False, "hidden": False}


def png(size=(8, 6)):
    out = io.BytesIO()
    Image.new("RGB", size, "red").save(out, "PNG")
    return out.getvalue()


def source(path, data=None):
    if data is not None:
        path.write_bytes(data)
    return Source(str(path), path.name, path.stem, "", 1)


@pytest.fixture
def image(tmp_path):
    return source(tmp_path / "a.png", png())


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    def use(code):
        script = tmp_path / "stand_in.py"
        script.write_text(code)
        monkeypatch.setattr(child, "PICTURE", str(script))

    return use


@pytest.fixture
def convert(tmp_path):
    """Converts to PNG into a new part file; the answer and the file's bytes."""
    def go(image, call=None, **options):
        part = tmp_path / "part"
        fd = os.open(part, os.O_RDWR | os.O_CREAT | os.O_TRUNC)
        try:
            request = parse({"action": "convert", "files": ["a"], "to": "png"})
            return child.run(image, fd, request, call or Call(), **options), part.read_bytes()
        finally:
            os.close(fd)

    return go


@pytest.fixture
def reason(convert):
    def why(image, **options):
        with pytest.raises(child.NotDone) as caught:
            convert(image, **options)
        return str(caught.value)

    return why


def test_a_child_that_takes_too_long_is_stopped(image, stand_in, reason):  # AC21: an endless decode hangs the run
    stand_in(BLOCK)
    assert reason(image, timeout=0.5) == "takes too long"


def test_a_cancel_ends_the_child_and_is_not_the_images_fault(image, stand_in, convert):  # AC22
    stand_in(BLOCK)
    call = Call()
    timer = threading.Timer(0.3, call.stop)
    timer.start()
    started = time.monotonic()
    with pytest.raises(Cancelled):
        convert(image, call, timeout=20)
    assert time.monotonic() - started < 2
    assert call.procs[0].wait(timeout=5) != 0
    timer.join(5)


def test_the_bar_names_a_slow_image_that_follows_a_quick_one(tmp_path, stand_in, monkeypatch):  # R21
    # Catches a change of the bar that came too soon after the last one and is never sent.
    source(tmp_path / "quick.png", b"12345")
    source(tmp_path / "slow.png", b"123456")
    stand_in(f"import os, signal\nif os.fstat(0).st_size == 5:\n    print({json.dumps(GOOD)!r})\n    raise SystemExit\n"
             "signal.alarm(10)\n" + BLOCK)  # the alarm only ends a run whose bar never names it
    call, bars = Call(), []

    def bar(percent, message, done=False):
        bars.append(message)
        if "slow.png" in message:
            call.procs[-1].kill()  # it was in work until now

    monkeypatch.setattr(run.ui, "bar", bar)
    monkeypatch.setattr(run, "BAR_EVERY", 0.5)  # well above the time of the quick one
    ctx = SimpleNamespace(in_dir=str(tmp_path), work=None, cwd=str(tmp_path), call=call)
    request = parse({"action": "info", "files": ["quick.png", "slow.png"]})
    assert run.work(request, 10, ctx, None) == {"count": 1}
    assert bars == ["0 of 2 done, now quick.png", "1 of 2 done, now slow.png", "2 of 2 done"]


def answer(**changes):
    """A stand-in that writes 5 bytes and answers with GOOD, changed."""
    line = json.dumps({key: value for key, value in (GOOD | changes).items() if value is not None})
    return f"import os, sys\nos.write(int(sys.argv[2]), b'12345')\nprint({line!r})"


def error(**answer):
    return f"print({json.dumps(answer)!r})"


GOES_WRONG = [  # what the stand-in does, a part of the reason shown
    ("import os, signal\nos.kill(os.getpid(), signal.SIGSEGV)", "damaged"),
    ("import os, signal\nos.kill(os.getpid(), signal.SIGKILL)", "too much memory"),  # the OOM killer
    (error(error="memory"), "too much memory"),
    (error(error="big"), "over 1 GB"),
    (error(error="under", reached=1_234_567), "1.3 MB"),
    (error(error="under", reached=SECRET), "damaged"),
    (error(error="under", reached=-1), "damaged"),
    (error(error="under", reached=1_000_000_001), "damaged"),  # more than a result can be
    (error(error=SECRET), "damaged"),
    (error(error=["memory"]), "damaged"),
    (f"print('not JSON {SECRET}')", "damaged"),
    ("print('[' * 5_000)", "damaged"),
    ("print('[]')", "damaged"),
    ("import os\nwhile True:\n    os.write(1, b'x' * 65536)", "damaged"),  # endless output
    (answer() + "\nraise SystemExit(3)", "damaged"),
    (f"import sys\nsys.stderr.write('{SECRET}')\nraise ValueError('{SECRET}')", "damaged"),
    *((answer(**changes), "damaged") for changes in (
        {"format": SECRET}, {"format": "HEIC"}, {"format": "JPEG"}, {"format": ["PNG"]}, {"width": 0}, {"width": "8"},
        {"width": True}, {"width": 20_000, "height": 20_000}, {"size": 6}, {"size": None}, {"notes": [SECRET]},
        {"notes": "white"}, {"notes": [["white"]]}, {"location": SECRET}, {"hidden": None})),
]


def test_a_child_that_goes_wrong_is_a_fixed_reason_that_quotes_nothing(image, stand_in, convert, reason, capfd):
    stand_in(answer(notes=["white"]))
    assert dataclasses.asdict(convert(image)[0]) == GOOD | {"notes": ("white",)}  # what the cases below spoil
    for code, expected in GOES_WRONG:
        stand_in(code)
        why = reason(image, timeout=20)
        assert expected in why and SECRET not in why, code
    assert capfd.readouterr() == ("", "")


def test_the_child_gets_none_of_the_names_or_the_environment(image, stand_in, reason, convert, monkeypatch):
    monkeypatch.setenv("DOCK_TEST_SECRET", SECRET)
    stand_in("import os, sys\nif 'DOCK_TEST_SECRET' in os.environ or 'a.png' in str(sys.argv):\n    sys.exit(1)\n"
             + answer())
    assert convert(image)[0].format == "PNG"


def test_only_a_regular_file_of_at_most_100_mb_is_opened(tmp_path, image, stand_in, reason):  # AC21
    stand_in(answer())
    link, fifo, large = tmp_path / "link.png", tmp_path / "fifo.png", tmp_path / "large.png"
    link.symlink_to(image.path)  # as if swapped in after the listing
    os.mkfifo(fifo)
    with open(large, "wb") as fh:
        fh.truncate(MAX_BYTES + 1)
    for path, why in ((link, "cannot be read"), (fifo, "cannot be read"), (tmp_path / "gone", "cannot be read"),
                      (large, "over 100 MB")):
        assert reason(source(path), timeout=5) == why, path.name


def test_a_bomb_and_a_cut_off_file_are_refused_and_the_next_image_is_done(tmp_path, image, convert, reason):  # AC21
    def chunk(name, data):
        return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))

    header = struct.pack(">IIBBBBB", 50_000, 50_000, 8, 2, 0, 0, 0)
    bomb = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(9_000_000))) + chunk(b"IEND", b"")
    started = time.monotonic()
    assert "100 megapixels" in reason(source(tmp_path / "bomb.png", bomb))
    assert reason(source(tmp_path / "cut.png", png((300, 300))[:-40])) == "damaged"
    assert "not a supported image" in reason(source(tmp_path / "text.png", b"some words"))
    got, data = convert(image)
    assert (got.format, got.width, got.height, got.size) == ("PNG", 8, 6, len(data))
    assert Image.open(io.BytesIO(data)).getpixel((0, 0)) == (255, 0, 0)
    assert time.monotonic() - started < 20


def test_a_full_disk_ends_the_run_and_a_too_large_result_only_the_image(image, stand_in, convert, reason):  # AC22
    for code in ("ENOSPC", "EDQUOT"):
        stand_in(REAL + f"import errno\ndef full(fd, data):\n    raise OSError(errno.{code}, 'full')\n"
                 "picture.os.write = full" + RUN)
        with pytest.raises(Failure, match="disk is full"):
            convert(image)
    stand_in(REAL + "picture.MOST_OUTPUT = 20" + RUN)  # the real limit, only smaller
    assert "over 1 GB" in reason(image)


@pytest.mark.skipif(sys.platform != "linux", reason="macOS refuses RLIMIT_AS")
def test_the_child_runs_out_of_memory_at_its_limit(image, stand_in, reason):  # AC21
    stand_in(REAL + "picture.load.read = lambda file: bytearray(2 << 30)" + RUN)
    assert "too much memory" in reason(image)
