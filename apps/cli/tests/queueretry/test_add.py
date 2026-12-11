"""`dock queue add --retries N`: parsing, the saved setting and the markers in queued, list and retry lines."""

import pytest
from hostkit.queue import Queue
from retrykit import call, flow_file, new_store


@pytest.fixture
def store():
    return new_store()


def test_retries_is_saved_and_shown_in_the_queued_line_and_the_list(store):
    # bug: --retries is parsed but not saved, or the marker is missing from `queued` or `queue list`
    code, out, _ = call(store, ["add", "--retries", "2", "dm", "url=http://x"])
    assert (code, out) == (0, "queued 1: dm url=http://x (retries 2)\n")
    assert (
        call(store, ["add", "--retries=1", "dm", "url=http://y"])[1]
        == "queued 2: dm url=http://y (retries 1)\n"
    )
    assert call(store, ["add", "dm", "url=http://z"])[1] == "queued 3: dm url=http://z\n"
    assert [j.retries for j in Queue(store.home).jobs()] == [2, 1, 0]
    listing = call(store, ["list"])[1].splitlines()
    assert [
        line.endswith(m) for line, m in zip(listing, (" (retries 2)", " (retries 1)", "url=http://z"))
    ] == [True] * 3


@pytest.mark.parametrize(
    "opts",
    [
        ["--retries", "6"],
        ["--retries", "x"],
        ["--retries"],
        ["--retries", "1", "--retries", "2"],
        ["--retries", "9" * 5000],
    ],
)
def test_a_bad_retries_option_is_a_usage_error_and_saves_nothing(store, opts):
    # bug: 6, a word, a missing value or a repeated option is accepted, or becomes part of the command
    code, _, err = call(store, ["add", *opts, "dm", "url=http://x"])
    assert code == 2 and "usage: dock queue add" in err
    assert Queue(store.home).jobs() == []


def test_a_manual_retry_of_a_failed_job_keeps_its_retries_setting_in_the_queued_line(store):
    # bug: the manual retry drops the setting, or shows the chain marker of an automatic retry
    q = Queue(store.home)
    job = q.add(["dm", "url=http://x"], "/", None, None, retries=2)
    q.update(job.id, status="failed", exit=1)
    assert call(store, ["retry", "1"])[1] == "queued 2: dm url=http://x (retries 2)\n"


@pytest.mark.parametrize("opts", [["--yes", "--retries", "1"], ["--retries", "1", "--yes"]])
def test_a_flow_takes_yes_and_retries_in_either_order(store, opts):
    # bug: only one order of the leading options works, or the flow job loses its retries
    code, out, _ = call(store, ["add", *opts, "flow", "run", flow_file(store), "url=http://x"])
    assert code == 0 and out.rstrip().endswith("url=http://x (retries 1)")
    assert [(j.kind, j.retries) for j in Queue(store.home).jobs()] == [("flow", 1)]


def test_retries_after_the_command_is_left_to_the_command(store):
    # bug: --retries is taken anywhere in the line, not only before the command
    code, out, err = call(store, ["add", "dm", "url=http://x", "--retries", "3"])
    assert (code, out) == (2, "") and "dock: dm: unknown flag '--retries'" in err and "usage:" not in err
    assert Queue(store.home).jobs() == []
