"""`dock jobs watch`: what is printed per event, fetching, notifying, exit codes. The watch itself is faked."""

import contextlib
import io

import pytest
from hostkit.mesh.jobclient import JobError
from hostkit.mesh.jobwatch import Ended, Reach, Waiting
from watchkit import cli_jobs, row, run


def test_with_nothing_unfinished_it_says_so_and_exits_0(fake):
    # bug: an empty watch polls for ever or exits non-zero (AC1)
    fake.keys, fake.names = [], []
    assert run(["watch"]) == (0, "no unfinished jobs to watch\n", "")
    assert fake.watched == []


def test_an_unknown_id_exits_1_before_any_watching(fake):
    # bug: a typo in an id starts a watch that never ends (AC2)
    fake.targets_error = JobError("no job nope-1 was sent from this machine (see: dock jobs)")
    code, out, err = run(["watch", "nope-1"])
    assert (code, out, fake.watched) == (1, "", [])
    assert err.startswith("dock: jobs: no job nope-1")


def test_a_done_job_is_reported_fetched_and_notified_and_the_exit_is_0(fake):
    # bug: the done line lacks the time and label, the files are not fetched, or no notification is made (AC4, AC5, AC10)
    fake.events = [Waiting({"running": 1}), Ended(row())]
    code, out, _ = run(["watch"])
    assert code == 0
    assert out.splitlines() == [
        "watching 1 job: bee-7",
        "bee-7 done in 1m: dub talk.mp4",
        "wrote /out/a.wav",
    ]
    assert fake.gets == ["bee-7"] and fake.notified == [("dock: bee-7 done", "dub talk.mp4")]


def test_failed_cancelled_and_gone_jobs_print_their_line_and_make_the_exit_1(fake):
    # bug: only the first end is reported, or a failed job exits 0 (AC4, AC7)
    fake.keys = [("fp", 1), ("fp", 2), ("fp", 3), ("fp", 4)]
    fake.names = ["a-1", "a-2", "a-3", "a-4"]
    fake.events = [
        Ended(row(id="a-1", status="failed", exit=3, error="boom")),
        Ended(row(id="a-2", status="failed", exit=None, error=None, label="x y")),
        Ended(row(id="a-3", status="cancelled")),
        Ended(
            row(
                id="a-4",
                status="running",
                reach="gone",
                note="no longer on a (deleted there): last known state",
            )
        ),
    ]
    code, out, _ = run(["watch"])
    assert code == 1 and fake.gets == []
    assert out.splitlines()[1:] == [
        "a-1 failed (exit 3): boom",
        "a-2 failed (exit ?): x y",
        "a-3 cancelled: dub talk.mp4",
        "a-4 is gone: no longer on a (deleted there): last known state",
    ]
    assert [t for t, _ in fake.notified] == [
        "dock: a-1 failed", "dock: a-2 failed", "dock: a-3 cancelled", "dock: a-4 gone"
    ]  # fmt: skip


def test_no_get_fetches_nothing_and_quiet_notifies_nothing(fake):
    # bug: --no-get still fetches, or --quiet still posts a notification (AC5, AC10)
    fake.events = [Ended(row())]
    code, out, _ = run(["watch", "--no-get", "bee-7", "--quiet"])
    assert (code, fake.gets, fake.notified, fake.asked_ids) == (0, [], [], ["bee-7"])
    assert "wrote" not in out


def test_a_failed_fetch_is_reported_and_the_other_jobs_are_still_watched(fake):
    # bug: one failed fetch stops the watch, or the exit stays 0 (AC6)
    fake.keys = [("fp", 1), ("fp", 2)]
    fake.names = ["a-1", "a-2"]
    fake.outputs["a-1"] = JobError("/o is gone or not a folder")
    fake.events = [Ended(row(id="a-1")), Ended(row(id="a-2"))]
    code, out, err = run(["watch"])
    assert code == 1 and fake.gets == ["a-1", "a-2"]
    assert "dock: jobs: a-1: /o is gone or not a folder" in err
    assert "a-2 done in 1m: dub talk.mp4" in out


def test_a_job_whose_record_is_gone_at_fetch_time_does_not_stop_the_watch(fake):
    # bug: `dock jobs rm` elsewhere makes fetched_at raise and the other jobs are never reported (finding 1)
    fake.keys = [("fp", 1), ("fp", 2)]
    fake.names = ["a-1", "a-2"]
    fake.fetched["a-1"] = JobError("no job a-1")
    fake.events = [Ended(row(id="a-1")), Ended(row(id="a-2"))]
    code, out, _ = run(["watch"])
    assert fake.gets == ["a-1", "a-2"] and "a-2 done in 1m: dub talk.mp4" in out
    assert code == 0


def test_a_done_job_whose_fetch_failed_is_notified_as_such(fake):
    # bug: the notification says plain "done" though the files did not come (finding 2)
    fake.outputs["bee-7"] = JobError("nope")
    fake.events = [Ended(row())]
    code, _, _ = run(["watch"])
    assert code == 1 and fake.notified == [("dock: bee-7 done, fetch failed", "dub talk.mp4")]


def test_a_job_fetched_before_is_not_fetched_again_and_says_so(fake):
    # bug: a second watch of a finished job downloads its files again (AC12)
    import time

    fake.fetched["bee-7"] = time.time() - 3600
    fake.events = [Ended(row())]
    code, out, _ = run(["watch", "bee-7"])
    assert code == 0 and fake.gets == []
    assert (
        "bee-7 was already fetched 1h ago; not fetching again (dock jobs get bee-7 fetches new copies)" in out
    )


def test_an_unreachable_peer_and_its_return_each_print_one_line(fake):
    # bug: the outage is silent or announced every round (AC8)
    fake.events = [
        Reach("bee", False, "can't talk to bee: refused: last known state"),
        Reach("bee", True, ""),
    ]
    fake.events.append(Ended(row()))
    _, out, _ = run(["watch"])
    assert "bee can't be reached: can't talk to bee: refused: last known state; still waiting" in out
    assert "bee is answering again" in out


def test_ctrl_c_exits_130_and_cancels_nothing(fake):
    # bug: Ctrl-C cancels the jobs on the peers, or prints a traceback (AC9)
    fake.events = [Waiting({"running": 1}), KeyboardInterrupt()]
    code, _, _ = run(["watch"])
    assert (code, fake.cancels, fake.requests) == (130, [], [])


def test_text_from_a_peer_is_cleaned_before_it_is_printed_or_notified(fake):
    # bug: a label with terminal controls reaches the screen or the notifier (security)
    fake.events = [Ended(row(label="a\x1b[2Jb", status="failed", error="e\x1b]0;x\x07"))]
    _, out, err = run(["watch"])
    assert "bee-7 failed" in out and fake.notified
    assert "\x1b" not in out + err and all("\x1b" not in t + b for t, b in fake.notified)


def test_on_a_terminal_the_counts_show_on_stderr_and_off_it_only_result_lines_print(fake):
    # bug: status lines pollute a pipe, or a terminal shows nothing while waiting (AC14)
    fake.events = [Waiting({"running": 1, "queued": 2}), Ended(row())]
    _, out, err = run(["watch"], tty=True)
    assert "watching 3: 1 running, 2 queued" in err and "\x1b[K" in err
    assert "watching 3" not in out
    # the status line is wiped before the result line: one stream, both writers
    fake.events = [Waiting({"running": 1}), Ended(row())]
    merged = io.StringIO()
    with contextlib.redirect_stdout(merged), contextlib.redirect_stderr(merged):
        cli_jobs.cmd_jobs(object(), ["watch"], verbose=False, tty=True)
    text = merged.getvalue()
    assert text.index("\r\x1b[K", text.index("watching 1:")) < text.index("bee-7 done in")
    fake.events = [Waiting({"running": 1, "queued": 2}), Ended(row())]
    _, out, err = run(["watch"], tty=False)
    assert err == "" and "watching 3" not in out


def test_a_long_list_of_ids_is_cut_after_five(fake):
    # bug: hundreds of ids on the first line
    fake.keys = [("fp", i) for i in range(7)]
    fake.names = [f"a-{i}" for i in range(7)]
    fake.events = []
    _, out, _ = run(["watch"])
    assert out.splitlines()[0] == "watching 7 jobs: a-0, a-1, a-2, a-3, a-4, …"


@pytest.mark.parametrize("argv", [["watch", "--bogus"], ["watch", "-x", "bee-7"]])
def test_an_unknown_option_is_a_usage_error(fake, argv):
    # bug: an option is taken as a job id and looked up
    code, _, err = run(argv)
    assert (code, fake.watched, "usage: dock jobs" in err) == (2, [], True)


def test_the_watch_is_given_the_resolved_keys(fake):
    # bug: the CLI watches other jobs than the ones resolved
    fake.keys = [("fp", 3)]
    fake.names = ["bee-3"]
    run(["watch", "bee-3"])
    assert fake.watched == [[("fp", 3)]]
