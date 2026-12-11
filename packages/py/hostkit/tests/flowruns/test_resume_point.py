"""resume_point: which step runs again, judged by size and modified time only."""

import builtins
import io
import os
import time
from dataclasses import replace

import pytest
from hostkit.flowruns import FileMark, StepRecord, resume_point


@pytest.fixture
def made(run):
    """A recorded run with three steps whose outputs name a file each; returns the files."""
    files = []
    for n in (1, 2, 3):
        f = run.out / f"s{n}.txt"
        f.write_text("x" * n)
        files.append(f)
        run.runs.step_done(run.name, n, {"file": str(f)})
    run.files = files
    return run


def point(run):
    return resume_point(run.runs.load(run.name))


def test_all_unchanged_resumes_after_the_last_step(made):
    # bug: an untouched run is judged stale
    assert point(made) == (4, None)


def test_a_run_with_no_finished_step_starts_at_one(run):
    # bug: an empty step list gives the wrong start
    assert point(run) == (1, None)


def test_deleted_file_names_the_file(made):
    # bug: a missing output is not noticed
    made.files[1].unlink()
    assert point(made) == (2, f"step 2: {made.files[1]} is missing")


def test_changed_size_names_the_file(made):
    # bug: a rewritten file of another size is reused
    made.files[0].write_text("longer than before")
    assert point(made) == (1, f"step 1: {made.files[0]} has changed")


def test_a_path_with_control_characters_is_sanitized_in_the_reason(run):
    # bug: a plugin-chosen file name puts a raw ESC sequence into the reason the CLI prints
    evil = run.out / "a\x1b[2Jb.txt"
    evil.write_text("x")
    run.runs.step_done(run.name, 1, {"file": str(evil)})
    evil.write_text("longer")
    n, reason = point(run)
    assert n == 1 and "\x1b" not in reason and "has changed" in reason


def test_same_size_other_mtime_counts_as_changed(made):
    # bug: only the size is compared
    st = made.files[2].stat()
    os.utime(made.files[2], ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    assert point(made) == (3, f"step 3: {made.files[2]} has changed")


def test_file_replaced_by_a_folder_and_missing_folder(made):
    # bug: the kind of the path (file or folder) is not compared
    made.files[1].unlink()
    made.files[1].mkdir()
    assert point(made) == (2, f"step 2: {made.files[1]} has changed")
    folder = made.out / "dir"
    folder.mkdir()
    rec = made.runs.load(made.name)
    mark = FileMark(str(folder), 0, 0, True)
    rec = replace(rec, steps=(StepRecord({}, (mark,), True),))
    assert resume_point(rec) == (2, None)
    folder.rmdir()
    assert resume_point(rec) == (1, f"step 1: {folder} is missing")


def test_step_whose_outputs_were_not_recorded_runs_again(made):
    # bug: a step stored as not reusable is reused
    rec = made.runs.load(made.name)
    steps = (rec.steps[0], StepRecord({}, (), False), rec.steps[2])
    assert resume_point(replace(rec, steps=steps)) == (2, "step 2: its outputs were not recorded")


def test_the_earliest_failing_step_wins(made):
    # bug: the last or the first listed problem is reported instead of the earliest step
    made.files[2].unlink()
    made.files[1].unlink()
    assert point(made)[0] == 2


def test_a_thousand_marks_are_checked_without_opening_files(run, monkeypatch):
    # bug: the check opens or hashes files, which is slow for large outputs
    marks = []
    for i in range(1000):
        f = run.out / f"f{i}"
        f.write_text("x")
        st = f.stat()
        marks.append(FileMark(str(f), st.st_size, st.st_mtime_ns, False))
    rec = run.runs.load(run.name)
    steps = tuple(StepRecord({}, tuple(marks[i::16]), True) for i in range(16))
    rec = replace(rec, steps=steps)

    def no_open(*_a, **_k):
        raise AssertionError("a file was opened")

    monkeypatch.setattr(builtins, "open", no_open)
    monkeypatch.setattr(io, "open", no_open)
    monkeypatch.setattr(os, "open", no_open)
    start = time.perf_counter()
    assert resume_point(rec) == (17, None)
    assert time.perf_counter() - start < 1.0
