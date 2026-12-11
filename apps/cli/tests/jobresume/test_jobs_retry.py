"""`dock jobs retry [--fresh] <id>`: arguments, output per mode, and what a refusal prints. The client is faked."""

import contextlib
import io

import pytest
from hostkit.mesh import jobclient
from hostkit.mesh.jobclient import JobError
from src.commands.jobs import cmd_jobs


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cmd_jobs(object(), argv)
    return code, out.getvalue(), err.getvalue()


class Calls(list):
    """The (id, fresh) of each retry asked for, and what the next one answers (a mode or an exception to raise)."""

    answer: str | Exception = "resume"


@pytest.fixture
def calls(monkeypatch):
    made = Calls()

    def retry(store, job_id, *, fresh=False):
        made.append((job_id, fresh))
        if isinstance(made.answer, Exception):
            raise made.answer
        return made.answer

    monkeypatch.setattr(jobclient, "retry", retry)
    return made


@pytest.mark.parametrize(
    "argv, fresh, mode, text",
    [
        (
            ["retry", "bee-7"],
            False,
            "resume",
            "retrying bee-7 (resume; the steps that finished are reused if its run is still there when the job starts)",
        ),
        (["retry", "--fresh", "bee-7"], True, "fresh", "retrying bee-7 (fresh; every step runs again)"),
        (
            ["retry", "bee-7", "--fresh"],
            True,
            "command",
            "retrying bee-7 (command; it runs again from the start)",
        ),
    ],
)
def test_retry_passes_the_id_and_fresh_and_says_how_the_job_will_run(calls, argv, fresh, mode, text):
    # bug: --fresh is dropped (a resume when a restart was asked for), or the output hides what will happen
    calls.answer = mode
    assert run(argv) == (0, text + "\n", "")
    assert calls == [("bee-7", fresh)]


@pytest.mark.parametrize(
    "argv",
    [["retry"], ["retry", "--fresh"], ["retry", "--fresh", "--fresh", "bee-7"], ["retry", "--bogus", "bee-7"],
     ["retry", "bee-7", "bee-8"]],
)  # fmt: skip
def test_retry_with_bad_arguments_prints_the_usage_and_asks_nobody(calls, argv):
    # bug: a malformed line retries something, or the usage does not list the command
    code, _, err = run(argv)
    assert (code, "dock jobs retry [--fresh] <id>" in err, calls) == (2, True, [])


def test_a_refusal_is_one_sanitized_line_and_exit_1(calls):
    # bug: a peer's words reach the terminal raw (escape codes), or a traceback shows for a job the peer lost
    calls.answer = JobError("bee doesn't support retrying jobs; update dock there\x1b[31m")
    code, out, err = run(["retry", "bee-7"])
    assert (code, out, "\x1b" in err) == (1, "", False)
    assert err.startswith("dock: jobs: bee doesn't support retrying jobs; update dock there")
