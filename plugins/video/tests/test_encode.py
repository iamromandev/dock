"""media.encode against fake ffmpeg scripts: success, ffmpeg failing, cancel and the time limit."""

import os
import threading
import time

import pytest

from media.encode import encode
from plugkit import cancel
from plugkit.cancel import Cancelled, Failure


def script(code):
    return ["sh", "-c", code, "fake-ffmpeg"]


def test_success_keeps_the_output(tmp_path):
    # catches: removing the file after a good run
    dst = tmp_path / "out.part"
    encode(script(f"echo out_time_us=500000; echo data > {dst}"), 1.0, str(dst), cancel.Call(), 10)
    assert dst.exists()


def test_failure_shows_the_last_clean_line_and_removes_the_output(tmp_path):
    # catches: a bare exit code, control characters in the message, or a partial file left behind
    dst = tmp_path / "out.part"
    with pytest.raises(Failure, match=r"ffmpeg failed: boom \[x\]$"):
        encode(script(f"echo data > {dst}; printf 'first\\nboom \\033[x]\\n' >&2; exit 3"), 1.0, str(dst), cancel.Call(), 10)
    assert not dst.exists()


def test_cancel_stops_ffmpeg_within_two_seconds_and_removes_the_output(tmp_path):
    # catches: a cancel that leaves ffmpeg running or waits for it to end (NFR1)
    dst = tmp_path / "out.part"
    call = cancel.Call()
    threading.Timer(0.3, call.stop).start()
    started = time.monotonic()
    with pytest.raises(Cancelled):
        encode(script(f"echo data > {dst}; sleep 30"), 1.0, str(dst), call, 60)
    assert time.monotonic() - started < 2
    assert not dst.exists()
    assert call.procs[0].poll() is not None


def test_time_limit_stops_ffmpeg(tmp_path):
    # catches: a hung ffmpeg that is never stopped
    dst = tmp_path / "out.part"
    with pytest.raises(Failure, match="stopped after 1 seconds"):
        encode(script("sleep 30"), 1.0, str(dst), cancel.Call(), 1)
    assert not os.path.exists(dst)


def test_ffmpeg_that_closes_stdout_but_keeps_running_is_stopped_at_the_time_limit(tmp_path):
    # catches: an unbounded proc.wait() after stdout EOF hanging the run
    dst = tmp_path / "out.part"
    started = time.monotonic()
    with pytest.raises(Failure, match="stopped after 1 seconds"):
        encode(script("exec >&-; sleep 8"), 1.0, str(dst), cancel.Call(), 1)
    assert time.monotonic() - started < 4
