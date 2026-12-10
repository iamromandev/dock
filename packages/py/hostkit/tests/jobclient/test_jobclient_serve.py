"""A gateway with job sharing off leaves the jobs folder alone; with it on, a bad folder stops `serve` early."""

import asyncio
import os
import signal
import threading
from types import SimpleNamespace

import pytest
from hostkit.mesh import jobops, runner
from hostkit.mesh.share import ShareSettings
from hostkit.mesh.wire import MeshError
from hostkit.store import Store


def make_store(tmp_path, bad: bool) -> Store:
    home = tmp_path / "dockhome"
    home.mkdir()
    (tmp_path / "plain").write_text("x")  # a file where a folder's parent should be
    if bad:
        (home / "config.toml").write_text(f'[mesh]\njobs_dir = "{tmp_path / "plain" / "jobs"}"\n')
    return Store(home, notice=lambda _m: None)


@pytest.mark.parametrize("jobs_on", [False, True])
def test_serve_fails_on_a_bad_jobs_dir_only_when_jobs_are_on_and_before_detaching(
    tmp_path, monkeypatch, jobs_on
):
    # bug: serve refusing to start (or creating the folder) for a machine that does not share jobs, or detaching
    # a gateway that cannot keep jobs when they are on
    store = make_store(tmp_path, bad=True)
    ShareSettings(store).set_weights(True)
    ShareSettings(store).set_jobs(jobs_on)
    started = []

    class Dead:
        returncode = 1

        def __init__(self, argv, **kw):
            started.append(argv)

        def poll(self):
            return 1

    monkeypatch.setattr(runner.subprocess, "Popen", Dead)
    expected = r"\[mesh\] jobs_dir" if jobs_on else "did not start"
    with pytest.raises(MeshError, match=expected):
        runner.serve(store, [], background=True, port=7, bind="127.0.0.1", exe="/opt/dock")
    assert bool(started) is (not jobs_on)


@pytest.mark.parametrize("bad", [False, True])
def test_a_gateway_with_jobs_off_neither_creates_nor_fails_on_the_jobs_folder(tmp_path, bad):
    # bug: the jobs root made (or its error raised) by a gateway that shares no jobs
    store = make_store(tmp_path, bad)
    ShareSettings(store).set_weights(True)
    lines, ready = [], threading.Event()

    def emit(line):
        lines.append(line)
        if line.startswith("mesh: sharing"):
            ready.set()

    def stopper():
        assert ready.wait(10)
        os.kill(os.getpid(), signal.SIGTERM)

    t = threading.Thread(target=stopper)
    t.start()
    try:
        asyncio.run(runner._run(store, [], 0, "127.0.0.1", emit, "/opt/dock"))
    finally:
        t.join(10)
    assert not (tmp_path / "dockhome-jobs").exists()
    assert any("jobs_dir" in line for line in lines) is bad


def test_a_lazy_job_store_opens_on_first_use_and_a_bad_one_answers_not_shared(tmp_path):
    # bug: the store opened eagerly (creating the folder), or an unusable folder turning every job op into a crash
    from hostkit.mesh.jobs import LazyJobStore

    opened = []

    def open_store():
        opened.append(1)
        raise MeshError("jobs folder x: broken; choose another with [mesh] jobs_dir in config.toml")

    lazy = LazyJobStore(open_store)
    assert opened == []
    sent = []

    class Writer:
        def write(self, data):
            sent.append(data)

        async def drain(self):
            pass

    store = make_store(tmp_path, bad=False)
    ShareSettings(store).set_jobs(True)
    gw = SimpleNamespace(store=store, jobstore=lazy, job_runner=None)
    note = asyncio.run(jobops.handle(gw, "jlist", {}, None, Writer(), "fp", [0, 0]))
    assert opened == [1] and "not shared" in note and b"not shared" in b"".join(sent)
