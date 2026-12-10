"""Where the peer keeps job folders: outside the dock home, so dock's own mount check lets a job's --in/--out through."""

import os

import pytest
from hostkit import isolation
from hostkit.mesh.jobs import JobStore, jobs_root
from hostkit.mesh.wire import MeshError
from hostkit.store import Store

from jobdata import INSTALLED, OWNER, entry, request


def make_store(tmp_path, config: str = "") -> Store:
    home = tmp_path / "dockhome"
    home.mkdir()
    if config:
        (home / "config.toml").write_text(config)
    return Store(home, notice=lambda _m: None)


def test_the_default_job_root_is_a_sibling_of_the_dock_home_named_after_it(tmp_path):
    # bug: job folders back under <home>/mesh/jobs, which dock refuses to mount
    s = make_store(tmp_path)
    root = jobs_root(s)
    assert root == tmp_path / "dockhome-jobs" and root.is_dir() and (root.stat().st_mode & 0o777) == 0o700


@pytest.mark.parametrize("written", ["~/elsewhere", "~/elsewhere/"])
def test_a_configured_job_root_is_used_with_the_tilde_expanded(tmp_path, monkeypatch, written):
    # bug: [mesh] jobs_dir ignored, or kept as a literal "~" path, or a trailing slash making a different folder
    monkeypatch.setenv("HOME", str(tmp_path))
    s = make_store(tmp_path, f'[mesh]\njobs_dir = "{written}"\n')
    assert jobs_root(s) == tmp_path / "elsewhere"


@pytest.mark.parametrize(
    ("where", "message"),
    [
        ("inside", "inside or above the dock home"),
        ("home", "inside or above the dock home"),
        ("above", "inside or above the dock home"),
        ("relative", "must be an absolute path"),
        ("symlink", "is a symlink"),
        ("other-user", r"\[mesh\] jobs_dir"),
        ("a-file", r"\[mesh\] jobs_dir"),
        ("under-a-file", r"\[mesh\] jobs_dir"),
    ],
)
def test_an_unusable_job_root_is_refused_with_a_clear_error(tmp_path, where, message):
    # bug: a job root dock would later refuse to mount (or a link that leads elsewhere) accepted, so every job fails
    home = tmp_path / "dockhome"
    chosen = {
        "inside": str(home / "jobs"),
        "home": str(home),
        "above": str(tmp_path),
        "relative": "jobs-here",
        "symlink": str(tmp_path / "link"),
        "other-user": "~no-such-user-xyz/jobs",
        "a-file": str(tmp_path / "plain"),
        "under-a-file": str(tmp_path / "plain" / "jobs"),
    }[where]
    (tmp_path / "plain").write_text("x")
    s = make_store(tmp_path, f'[mesh]\njobs_dir = "{chosen}"\n')
    if where == "symlink":
        (tmp_path / "real").mkdir()
        os.symlink(tmp_path / "real", tmp_path / "link")
    with pytest.raises(MeshError, match=message):
        jobs_root(s)


def test_a_jobs_in_and_out_folders_pass_the_mount_check_dock_makes_of_them(tmp_path):
    # bug: every real job failing at startup, "refusing to mount it read-only: it is inside or above the dock home"
    s = make_store(tmp_path)
    js = JobStore(jobs_root(s), installed=lambda: dict(INSTALLED))
    data = b"hello"
    n = js.create(OWNER, request([entry("talk.mp4", data)]))
    js.put(n, OWNER, 0, [data])
    js.start(n, OWNER)
    isolation.check_mount(s, js.dir(n) / "in", "--in", "read-only")
    isolation.check_mount(s, js.dir(n) / "out", "--out")
