"""`dock jobs get` says when the files were fetched before; `dock jobs` marks a fetched job."""

import time

from src.commands import jobs as cli_jobs
from watchkit import row, run


def test_get_notes_an_earlier_fetch_and_still_fetches(fake):
    # bug: a second `get` silently makes -1 copies, or refuses to fetch (AC12)
    fake.fetched["bee-7"] = time.time() - 120
    code, out, _ = run(["get", "bee-7"])
    assert code == 0 and fake.gets == ["bee-7"]
    assert out.splitlines() == [
        "bee-7 was already fetched 2m ago; new copies get -1, -2 names",
        "wrote /out/a.wav",
    ]


def test_get_without_an_earlier_fetch_has_no_note(fake):
    # bug: the note is printed for every get
    assert run(["get", "bee-7"]) == (0, "wrote /out/a.wav\n", "")


def test_the_list_marks_only_a_done_job_that_was_fetched():
    # bug: every done job shows "fetched", or a fetched mark on a running job shows (AC12)
    rows = [
        row(id="a-1", n=1, fetched=150.0),
        row(id="a-2", n=2),
        row(id="a-3", n=3, status="running", fetched=150.0),
    ]
    lines = cli_jobs._table(rows, 200.0)
    assert "done, fetched" in lines[1]
    assert "fetched" not in lines[2] and "fetched" not in lines[3]
