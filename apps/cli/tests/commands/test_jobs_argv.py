"""The argv a peer's job runner builds (hostkit.mesh.jobs.JobRunner._argv) is what this CLI's own parsing accepts."""

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from hostkit import lifecycle
from hostkit.mesh.jobs import JobRunner
from hostkit.store import Store
from src.commands import flow as cli_flow
from src.config import paths
from src.main import main

PLUGIN, COMMAND = "dev.dock.x", "x"
FLOW = f'[[steps]]\nplugin = "{PLUGIN}"\ncommand = "{COMMAND}"\n'


def install(home: Path) -> Store:
    root = home.parent / "plugin-src"
    root.mkdir()
    (root / "plugin.toml").write_text(
        f'id = "{PLUGIN}"\nversion = "1.0"\napi_version = "2"\ndescription = "a sample"\n\n'
        '[run]\ncontainer = { cmd = "python3", args = ["/plugin/main.py"] }\n\n'
        f'[[commands]]\nname = "{COMMAND}"\nsummary = "do x"\n'
    )
    (root / "Dockerfile").write_text("FROM scratch\n")
    store = Store(home, notice=lambda _m: None)
    store.install(root)
    return store


def argv_for(tmp_path: Path, **rec) -> list[str]:
    jobs = SimpleNamespace(
        dir=lambda n: tmp_path / "jobs" / str(n),
        set_run=lambda n, name: None,
        append_log=lambda n, text: None,
    )
    base = {"n": 1, "files": [], "args": [], "has_in": True, "kind": "command"}
    return JobRunner(jobs, "/bin/dock")._argv({**base, **rec})[0][1:]  # type: ignore[arg-type]


def test_the_command_a_job_runs_is_taken_by_dock_main_as_that_plugin_with_the_job_folders(
    tmp_path, monkeypatch
):
    # bug: a job argv dock's own flag parsing or name lookup refuses (a bare plugin id, flags in the wrong place)
    home = tmp_path / "home"
    install(home)
    monkeypatch.setenv("DOCK_HOME", str(home))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "jobs/1/in").mkdir(parents=True)
    (tmp_path / "jobs/1/out").mkdir(parents=True)
    argv = argv_for(
        tmp_path,
        files=[{"root": "in", "rel": "talk.mp4"}],
        args=[f"{PLUGIN}:{COMMAND}", "run", {"file": 0}],
    )
    seen = []

    def run(store, manifest, command, args, *a, **kw):
        seen.append((manifest.id, command, args, store.dirs.in_dir, store.dirs.out_dir))
        return 0

    monkeypatch.setattr(lifecycle, "run", run)
    assert main(argv) == 0
    job = tmp_path / "jobs/1"
    assert seen == [
        (PLUGIN, COMMAND, ["run", str(job / "in/talk.mp4")], job.resolve() / "in", job.resolve() / "out")
    ]


def test_the_flow_a_job_runs_is_accepted_by_dock_flow_run_with_yes_and_the_flow_file(tmp_path):
    # bug: --yes or the snapshot path in a place `dock flow run` rejects ("unknown option", "no file")
    store = install(tmp_path / "home")
    (tmp_path / "jobs/1").mkdir(parents=True)
    (tmp_path / "jobs/1/flow.toml").write_text(FLOW)
    argv = argv_for(tmp_path, kind="flow", args=[])
    assert argv[-3:] == ["run", str(tmp_path / "jobs/1/flow.toml"), "--yes"]
    got_in, got_out, rest = paths.take_flags(argv)
    assert (got_in, got_out) == (str(tmp_path / "jobs/1/in"), str(tmp_path / "jobs/1/out"))
    assert rest[0] == "flow"
    errors: list[str] = []
    plan = cli_flow.prepare(store, rest[1], rest[2:], start=tmp_path, err=errors.append)
    assert errors == [] and not isinstance(plan, int)
    assert plan.yes and plan.path == tmp_path / "jobs/1/flow.toml"
