"""Helpers of the job-watch CLI tests: a recording stand-in for hostkit's job calls, a row, and `run`."""

import contextlib
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from hostkit import notify
from hostkit.mesh import jobclient, jobwatch
from src.commands import jobs as cli_jobs


def row(**over):
    base = dict(
        id="bee-7",
        peer="bee",
        n=7,
        label="dub talk.mp4",
        status="done",
        created=100.0,
        started=110.0,
        ended=170.0,
        exit=0,
        error=None,
        sent=100.0,
        note=None,
    )
    return jobclient.Row(**{**base, **over})


class Fake:
    """The calls `dock jobs watch` makes, recorded: `events` is what the watch yields, `fetched` the mark per id."""

    def __init__(self, monkeypatch):
        self.events: list = []
        self.keys = [("fp", 7)]
        self.names = ["bee-7"]
        self.targets_error: Exception | None = None
        self.fetched: dict[str, float | Exception] = {}
        self.outputs: dict[str, list | Exception] = {}
        self.gets: list = []
        self.cancels: list = []
        self.watched: list = []
        self.notified: list = []
        self.notify_result = True
        monkeypatch.setattr(jobwatch, "targets", self._targets)
        monkeypatch.setattr(jobwatch, "job_ids", lambda store, keys: self.names, raising=False)
        monkeypatch.setattr(jobwatch, "watch", self._watch)
        monkeypatch.setattr(jobclient, "fetched_at", self._fetched_at)
        monkeypatch.setattr(jobclient, "get_outputs", self._get)
        monkeypatch.setattr(jobclient, "cancel", lambda store, job_id: self.cancels.append(job_id))
        monkeypatch.setattr(notify, "desktop", self._notify)
        self.requests: list = []  # anything that would go to a peer
        for name in ("_call", "_call_body"):
            monkeypatch.setattr(jobclient, name, lambda *a, **k: self.requests.append(a))

    def _targets(self, store, ids):
        self.asked_ids = list(ids)
        if self.targets_error is not None:
            raise self.targets_error
        return self.keys

    def _watch(self, store, keys, **kw):
        self.watched.append(list(keys))
        for event in self.events:
            if isinstance(event, BaseException):
                raise event
            yield event

    def _fetched_at(self, store, job_id):
        mark = self.fetched.get(job_id)
        if isinstance(mark, Exception):
            raise mark
        return mark

    def _get(self, store, job_id, *, to=None, progress=None):
        self.gets.append(job_id)
        out = self.outputs.get(job_id, [Path("/out/a.wav")])
        if isinstance(out, Exception):
            raise out
        return out

    def _notify(self, title, body, **kw):
        self.notified.append((title, body))
        return self.notify_result


def run(argv, *, tty=False, store=None):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli_jobs.cmd_jobs(store if store is not None else object(), argv, verbose=False, tty=tty)
    return code, out.getvalue(), err.getvalue()
