"""The child process that reads one file: its limits, and what the parent makes of a child that goes wrong.
A stand-in script takes the place of work/extract.py."""

import os
import sys
import threading
import time
from pathlib import Path

import pytest
from plugkit.cancel import Call, Cancelled

from files.skip import Skip
from work import child

SECRET = "PLANTED-SECRET"
BLOCK = "import os\nr, w = os.pipe()\nos.read(r, 1)\n"  # waits for a byte that never comes


@pytest.fixture
def document(tmp_path):
    path = tmp_path / "a.pdf"
    path.write_bytes(b"any bytes")
    return str(path)


@pytest.fixture
def stand_in(tmp_path, monkeypatch):
    def use(code):
        script = tmp_path / "stand_in.py"
        script.write_text(code)
        monkeypatch.setattr(child, "EXTRACT", str(script))

    return use


def reason(path, kind="pdf", **kwargs):
    with pytest.raises(Skip) as caught:
        child.extract(kind, path, Call(), **kwargs)
    return str(caught.value)


def test_a_child_that_takes_too_long_is_stopped(document, stand_in):  # NFR2
    stand_in(BLOCK)
    assert reason(document, timeout=0.5) == "takes too long to read"


def test_a_cancel_ends_the_child_and_is_not_a_skip(document, stand_in):  # NFR5
    stand_in(BLOCK)
    call = Call()
    timer = threading.Timer(0.3, call.stop)
    timer.start()
    started = time.monotonic()
    with pytest.raises(Cancelled):
        child.extract("pdf", document, call, timeout=20)
    assert time.monotonic() - started < 5
    assert call.procs[0].wait(timeout=5) != 0
    timer.join(5)


GOES_WRONG = [  # what the stand-in does, the reason shown
    ("import os, signal\nos.kill(os.getpid(), signal.SIGSEGV)", "damaged"),
    ("import os, signal\nos.kill(os.getpid(), signal.SIGKILL)", "needs too much memory"),  # the OOM killer
    ("print('{\"error\": \"memory\"}')", "needs too much memory"),
    ("print('{\"error\": \"" + SECRET + "\"}')", "damaged"),
    (f"print('not JSON {SECRET}')", "damaged"),
    ("print('[' * 1_000_000)", "damaged"),
    ("print('{\"pages\": [[\"deep\"]]}')", "damaged"),
    ("print('{\"pages\": [\"half an answer\"]}')\nraise SystemExit(3)", "damaged"),
    (f"import sys\nsys.stderr.write('{SECRET}')\nraise ValueError('{SECRET}')", "damaged"),
]


def test_a_child_that_goes_wrong_is_a_skip_that_quotes_nothing(document, stand_in, capfd):
    for code, expected in GOES_WRONG:
        stand_in(code)
        assert reason(document) == expected, code
    assert capfd.readouterr() == ("", "")


def test_output_past_the_bound_stops_the_child(document, stand_in, monkeypatch):
    stand_in("import os\nwhile True:\n    os.write(1, b'x' * 65536)")
    monkeypatch.setattr(child, "MAX_OUTPUT", 1_000_000)
    assert reason(document, timeout=20) == "has too much text"


def test_the_child_gets_none_of_the_parents_environment(document, stand_in, monkeypatch):
    monkeypatch.setenv("DOCK_TEST_SECRET", SECRET)
    stand_in("import json, os\nprint(json.dumps({'pages': [' '.join(os.environ)]}))")
    assert "DOCK_TEST_SECRET" not in child.extract("pdf", document, Call())[0]


def test_only_a_regular_file_that_is_no_link_is_opened(tmp_path, document, stand_in):
    stand_in("print('{\"pages\": [\"read\"]}')")
    link, fifo = tmp_path / "link.pdf", tmp_path / "fifo.pdf"
    link.symlink_to(document)  # as if swapped in after the listing
    os.mkfifo(fifo)
    for path in (link, fifo):
        assert reason(str(path), timeout=5) == "cannot be read", path.name


def test_the_xml_parser_running_out_of_memory_is_not_called_damage(document, stand_in):
    work = Path(child.__file__).parent
    stand_in(f"import sys\nsys.path.insert(0, {str(work)!r})\nimport extract\nfrom xml.parsers import expat\n"
             "def fail(file, limit):\n"
             "    error = expat.ExpatError()\n"
             "    error.code = expat.errors.codes[expat.errors.XML_ERROR_NO_MEMORY]\n"
             "    raise error\n"
             "extract.docx = fail\nextract.main(sys.argv[1:])")
    assert reason(document, "docx") == "needs too much memory"


@pytest.mark.skipif(sys.platform != "linux", reason="macOS refuses RLIMIT_AS")
def test_the_child_runs_out_of_memory_at_its_limit(document, stand_in):  # NFR2
    work = Path(child.__file__).parent
    stand_in(f"import sys\nsys.path.insert(0, {str(work)!r})\nimport extract\n"
             "extract.pdf = lambda file, limit: bytearray(2 << 30)\nextract.main(sys.argv[1:])")
    assert reason(document) == "needs too much memory"
