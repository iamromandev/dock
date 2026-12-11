"""Fixtures for the job-resume CLI tests: a fake store under a tmp dock home, fake plugins, and a `go` that runs
`dock flow ...` in process."""

import contextlib
import io
import os
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import pytest
from flowkit import Recorder, make_store
from hostkit import catalog, templates
from src.commands import flow as cli_flow
from src.commands import queue as cli_queue

THREE = """
[[steps]]
plugin = "dev.dock.dm"
command = "dm"
inputs = { url = "http://x", dir = "{work}" }

[[steps]]
plugin = "dev.dock.dm"
command = "dm"
inputs = { url = "{steps.1.files[0]}", dir = "{work}" }

[[steps]]
plugin = "dev.dock.unzip"
command = "unzip"
inputs = { file = "{steps.2.files[0]}", count = 2 }
"""
FAIL = {"exit_code": 1}


class Scripted(Recorder):
    """A Recorder whose answers may be functions of the step's inputs (to write real files)."""

    def __call__(self, plugin_id, command, inputs):
        if self.answers and callable(self.answers[0]):
            self.answers[0] = self.answers[0](inputs)
        return super().__call__(plugin_id, command, inputs)


def writes(n):
    """A dm step that writes a file into {work} and names it in its outputs."""

    def answer(inputs):
        path = Path(inputs["dir"]) / f"s{n}.txt"
        path.write_text(f"step {n}", encoding="utf-8")
        return {"exit_code": 0, "outputs": {"files": [str(path)]}}

    return answer


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A dock home, a flow file with three steps, an out folder to run in, and `flow(args, runner)`."""
    home, out = tmp_path / "home", tmp_path / "out"
    out.mkdir()
    file = tmp_path / "three.flow.toml"
    file.write_text(THREE, encoding="utf-8")
    monkeypatch.chdir(out)
    monkeypatch.delenv("DOCK_RUN_NAME", raising=False)
    monkeypatch.setattr(templates, "builtin_dir", lambda: None)
    monkeypatch.setattr(catalog, "load", lambda *a, **k: [])
    store = make_store(home)

    def flow(args, runner=None, store=store):
        out_, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out_), contextlib.redirect_stderr(err):
            code = cli_flow.cmd_flow(
                store, args, runner=runner or Scripted(), interactive=False, cwd=tmp_path
            )
        return code, out_.getvalue(), err.getvalue()

    return SimpleNamespace(home=home, out=out, file=file, store=store, flow=flow, tmp=tmp_path, cwd=os.getcwd)


__all__ = ["FAIL", "Scripted", "cli_queue", "writes"]
