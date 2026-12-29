"""Guards for every CLI test: no real desktop notification is posted, and `dock status` reads no live machine state
(free memory, Docker, peers) unless a test passes its own lookups. No test writes under the real
~/.cache/huggingface: DOCK_HF_HUB points dock's hub at a temp folder for this process and every dock subprocess it
starts (set before hostkit is imported; HOME is left alone, Docker on macOS reads ~/.docker)."""

import atexit
import os
import shutil
import tempfile

_TMP = tempfile.mkdtemp(prefix="dock-test-")
atexit.register(shutil.rmtree, _TMP, True)
os.environ["DOCK_HF_HUB"] = os.path.join(_TMP, "hf", "hub")
# Every other temp folder a test or a dock subprocess makes goes in there too, so a run leaves none behind. pytest's
# own tmp_path stays outside: pytest keeps the last few for looking into a failure.
os.environ.setdefault("PYTEST_DEBUG_TEMPROOT", tempfile.gettempdir())
os.environ["TMPDIR"] = tempfile.tempdir = _TMP

import pytest
from hostkit import notify
from hostkit.host.runtime import Result

from src.commands import status


@pytest.fixture(autouse=True)
def notified(monkeypatch):
    """The (title, body) of every notification a test caused; the fake notifier reports it was not shown."""
    seen: list[tuple[str, str]] = []

    def record(title, body, **_):
        seen.append((title, body))
        return False

    monkeypatch.setattr(notify, "desktop", record)
    return seen


@pytest.fixture(autouse=True)
def scratch_hub(monkeypatch, tmp_path):
    """The Hugging Face cache dock records pins beside (and `dock clean` cleans) is a temp folder: no test touches the
    real ~/.cache/huggingface."""
    from hostkit import weights

    hub = tmp_path / "hf-cache" / "hub"
    monkeypatch.setattr(weights, "HUB", hub)
    return hub


@pytest.fixture(autouse=True)
def no_launchd(monkeypatch, tmp_path):
    """`dock schedule on|off` never reaches the user's launchd: the default LaunchAgents folder is a temporary one and
    a real launchctl call fails the test."""
    from hostkit import launchd

    def refuse(argv, timeout):
        pytest.fail(f"a real launchctl call: {argv}")

    monkeypatch.setattr(launchd, "AGENTS_DIR", tmp_path / "LaunchAgents")
    monkeypatch.setattr(launchd, "run_bounded", refuse)


class _NoApps:
    def run(self, args: list[str]) -> Result:
        return Result(0, "")


@pytest.fixture(autouse=True)
def steady_status(monkeypatch):
    """`status.snapshot` with fixed lookups by default, so two runs print the same thing and no test needs Docker,
    the host tools or the network; lookups a test passes still win."""
    real = status.snapshot
    fixed = {
        "facts": lambda: {"gpu": {"kind": "none", "name": None, "memory_mb": None}, "memory_total_mb": 16384},
        "available": lambda: 8192,
        "healthy": lambda port, path: True,
        "runner": _NoApps(),
        "probe": lambda peer: False,
        "list_jobs": lambda store, **kw: [],
    }

    def snapshot(store, *, local, **seams):
        return real(store, local=local, **(fixed | seams))

    monkeypatch.setattr(status, "snapshot", snapshot)
