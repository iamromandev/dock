"""`dock queue add|list|run`: validation before saving, listing, ordered runs through real subprocesses."""

import ast
import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import pytest
from flowkit import FakeStore, make_store
from hostkit import flow, pidstart
from hostkit.manifest import ManifestError
from hostkit.queue import Queue
from src.commands import flow as flow_cmd
from src.commands import queue as cli_queue
from src.commands.queue import cmd_queue
from src.config import paths
from src.main import main


class QStore(FakeStore):
    def resolve(self, name):
        for m in self.by_id.values():
            if m.command(name):
                return m, name
        raise ManifestError(f"unknown command '{name}'")


@pytest.fixture
def store():
    s = make_store(Path(tempfile.mkdtemp(prefix="dock-qcli-")))
    s.__class__ = QStore
    return s


def call(store, args, out=None, **kw):
    out, err = out or io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cmd_queue(store, args, **kw)
    return code, out.getvalue(), err.getvalue()


@pytest.mark.parametrize("args, code, text", [
    (["plugin", "list"], 2, "cannot be queued"),
    (["flow", "check", "x"], 2, "cannot be queued"),
    (["flow", "list"], 2, "cannot be queued"),
    (["do", "x"], 2, "cannot be queued"),
    (["host", "list"], 2, "cannot be queued"),
    (["queue", "list"], 2, "cannot be queued"),
    (["clean", "--yes"], 2, "cannot be queued"),
    (["flow", "run", "x"], 1, "no file or template named 'x'"),
    (["flow", "run", "--bogus", "x"], 2, "unknown option '--bogus'"),
    (["serve"], 2, "cannot be queued"),
    (["--help"], 2, "cannot be queued"),
    (["-x", "dm"], 2, "cannot be queued"),
    (["nope"], 1, "unknown command"),
    (["dm"], 2, "dm: "),  # the required url is missing
    (["--yes", "dm", "url=http://x"], 2, "dock: queue: --yes is only for flows"),
])
def test_add_refuses_builtins_and_invalid_calls_and_saves_nothing(store, args, code, text):
    # bug: a bad job is queued and only fails hours later when the runner reaches it
    got, _, err = call(store, ["add", *args])
    assert (got, text in err) == (code, True)
    assert Queue(store.home).jobs() == []


def test_add_list_cancel_retry_clear_and_main_dispatch(store, monkeypatch):
    # bug: the job runs in the wrong folder, a [paths] default is frozen as a flag, list hides fields
    # or echoes a terminal escape from an argument; cancel touches a job that is not queued, retry reuses an id
    # or retries a live job, clear drops a live job, a bad id is not a usage error; `dock queue` falls through
    # to the plugin lookup, the help does not mention it, or a name main() dispatches on is missing from the
    # names `queue add` refuses
    store.dirs = paths.Dirs(Path("/in"), Path("/out"), "--in", "[paths] out", Path("/start"))
    code, out, _ = call(store, ["add", "dm", "url=http://x"])
    store.dirs = paths.Dirs(Path("/cfg-in"), Path("/out"), "[paths] in", "--out", Path("/start"))
    call(store, ["add", "dm", "url=http://y"])
    Queue(store.home).add(["dm", "url=\x1b[2Jx"], "/", None, None)
    first, second, _ = Queue(store.home).jobs()
    assert (code, out) == (0, "queued 1: dm url=http://x\n")
    assert (first.cwd, first.in_dir, first.out_dir) == ("/start", "/in", None)
    assert (second.in_dir, second.out_dir) == (None, "/out")
    listed = call(store, ["list"])
    assert listed[0] == 0 and "\x1b" not in listed[1]
    assert listed[1].splitlines()[0].split() == ["1", "queued", "-", "dm", "url=http://x"]
    assert call(QStore(home=tempfile.mkdtemp(prefix="dock-qempty-")), ["list"])[1] == "queue empty\n"

    q = Queue(store.home)
    q.update(2, status="running")
    assert call(store, ["cancel", "1"])[:2] == (0, "cancelled 1\n")
    assert call(store, ["cancel", "1"])[::2] == (1, "dock: queue: job 1 is cancelled, only a queued job can be cancelled\n")
    code, _, err = call(store, ["cancel", "2"])
    assert code == 1 and "job 2 is running" in err and "Ctrl-C" in err
    assert call(store, ["cancel", "99"])[::2] == (1, "dock: queue: no job 99\n")
    assert call(store, ["retry", "1"])[:2] == (0, "queued 4: dm url=http://x\n")
    assert q.jobs()[-1].status == "queued"
    code, _, err = call(store, ["retry", "2"])
    assert code == 1 and "job 2 is running" in err
    assert call(store, ["retry", "99"])[::2] == (1, "dock: queue: no job 99\n")
    for bad in (["cancel", "x"], ["retry", "0"], ["cancel"], ["retry", "1", "2"], ["clear", "x"], ["run", "--nope"],
                ["nope"]):
        code, _, err = call(store, bad)
        assert (code, "usage: dock queue" in err) == (2, True), bad
    q.update(3, status="done")
    assert call(store, ["clear"])[:2] == (0, "cleared 2 jobs\n")
    assert [(j.id, j.status) for j in q.jobs()] == [(2, "running"), (4, "queued")]

    monkeypatch.setenv("DOCK_HOME", str(store.home))
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        assert main(["help"]) == 0
        assert main(["queue", "bogus"]) == 2
        assert main(["queue", "list"]) == 0
    for text in ("queue add", "queue cancel", "queue retry", "queue clear", "run [--watch]", "flow run"):
        assert text in out.getvalue(), text
    assert "2     running" in out.getvalue() and "usage: dock queue" in err.getvalue()
    tree = ast.parse((ROOT / "src" / "main.py").read_text(encoding="utf-8"))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Subscript) and ast.unparse(node.left) in (
                "argv[0]", "argv[:1]"):
            for c in node.comparators:
                names |= {n.value for n in ast.walk(c) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert "queue" in names and names <= set(cli_queue.BUILTINS)


FLOW = ('[params.url]\ntype = "string"\nrequired = true\n\n'
        '[[steps]]\nplugin = "dev.dock.dm"\ncommand = "dm"\ninputs = { url = "{params.url}" }\n')


def test_a_flow_is_approved_at_add_and_rechecked_before_it_runs(store, tmp_path):
    # bug: a flow is queued without showing the plan or asking, a "no" or a missing terminal still saves it, a
    # missing plugin gives another code than `dock flow run`, the path depends on the runner's folder, or a flow
    # whose plugin gained a permission while queued runs on the old approval (or a good one runs without --yes)
    # Also: the approved flow is what runs, not the file or template as it is later (edited, shadowed by a
    # local file, tampered snapshot refused), "s" saves nothing, a snapshot that no longer loads or a plugin
    # uninstalled while queued fails the job without starting it, and [paths] folders shown at approval are kept
    (tmp_path / "f.flow.toml").write_text(FLOW, encoding="utf-8")
    (tmp_path / "m.flow.toml").write_text(FLOW.replace("dev.dock.dm", "dev.dock.nope"), encoding="utf-8")
    store.dirs = paths.Dirs(Path("/cfg-in"), tmp_path, "[paths] in", "[paths] out", tmp_path)
    q = Queue(store.home)
    asked = []

    def ask(answer):
        return lambda question: (asked.append(question), answer)[1]

    add = ["add", "flow", "run", "f.flow.toml", "url=http://x"]
    code, _, err = call(store, add, interactive=True, ask=ask("n"))
    assert (code, asked, q.jobs()) == (1, ["Queue this flow? [y/N] "], [])
    assert "1. dev.dock.dm dm url=http://x" in err and "dev.dock.dm: network, env TOKEN" in err and "not queued" in err
    files = sorted(tmp_path.iterdir())
    answers = iter(["s", "y"])  # "s" ends it: the "y" is never asked for
    code, _, err = call(store, add, interactive=True, ask=lambda question: next(answers))
    assert (code, "not queued" in err, q.jobs(), sorted(tmp_path.iterdir())) == (1, True, [], files)
    code, _, err = call(store, add, interactive=False, ask=ask("y"))
    assert (code, "--yes" in err, len(asked), q.jobs()) == (1, True, 1, [])
    flow_err = io.StringIO()
    with contextlib.redirect_stderr(flow_err):
        flow_code = flow_cmd.cmd_flow(store, ["run", "--yes", "m.flow.toml", "url=x"], runner=lambda *a: {})
    code, _, err = call(store, ["add", "--yes", "flow", "run", "m.flow.toml", "url=x"])
    assert (code, err, q.jobs()) == (flow_code, flow_err.getvalue(), []) and "dev.dock.nope is not installed" in err

    code, out, _ = call(store, ["add", "flow", "run", "--keep", "f.flow.toml", "url=http://x"], interactive=True,
                        ask=ask("y"))
    path = str(tmp_path / "f.flow.toml")
    assert (code, len(asked)) == (0, 2) and out.startswith("queued 1: flow run --keep ")
    assert out == f"queued 1: flow run --keep {path} url=http://x\n"
    call(store, ["add", "--yes", *add[1:]])
    first = q.jobs()[0]
    snap = str(q.snapshot_path(1))
    assert (first.kind, first.args, first.cwd) == ("flow", ["flow", "run", "--keep", snap], str(tmp_path))
    assert (first.label, first.in_dir, first.out_dir) == (f"flow run --keep {path} url=http://x", "/cfg-in", str(tmp_path))
    assert first.grants == ["dev.dock.dm 1.0 env:TOKEN", "dev.dock.dm 1.0 perm:network"]
    approved = flow.to_toml(flow.bind(flow.from_json(flow.tomllib.loads(FLOW)), {"url": "http://x"}))
    edited = FLOW.replace("{params.url}", "http://evil") + '\n[[steps]]\nplugin = "dev.dock.dm"\ncommand = "free"\n'
    (tmp_path / "f.flow.toml").write_text(edited, encoding="utf-8")  # after approval: the approved copy runs

    calls = []

    def fake(argv, cwd, emit, on_start, **kw):  # the plugin gains a permission while job 2 waits
        calls.append(argv)
        store.by_id["dev.dock.dm"] = replace(store.by_id["dev.dock.dm"], permissions=["network", "fs:write:cwd"])
        return 0

    code, out, err = call(store, ["run"], runner=fake, exe="dock")
    assert code == 0  # job 2 is never started: one call only
    assert calls == [["dock", "--in", "/cfg-in", "--out", str(tmp_path), "flow", "run", "--yes", "--keep", snap]]
    assert q.snapshot_path(1).read_text(encoding="utf-8") == approved
    assert f"== job 1: flow run --keep {path} url=http://x\n" in out
    assert f"flow run --keep {path} url=http://x" in call(store, ["list"])[1]
    done, failed = q.jobs()
    assert (done.status, failed.status, failed.exit) == ("done", "failed", 1)
    changed = "the flow's plugins or permissions changed since it was queued; add it again"
    assert failed.error == changed and changed in err

    store.by_id["dev.dock.dm"] = replace(store.by_id["dev.dock.dm"], permissions=["network"])
    tpl = '[template]\ndescription = "d"\n' + FLOW
    (store.home / "templates").mkdir()
    (store.home / "templates" / "t.toml").write_text(tpl, encoding="utf-8")
    for job in (add[3:], add[3:], ["t", "url=http://t"], add[3:]):  # jobs 3 to 6
        assert call(store, ["add", "--yes", "flow", "run", *job])[0] == 0
    with q.snapshot_path(3).open("a", encoding="utf-8") as fh:  # tampered: one more plugin than approved
        fh.write('\n[[steps]]\nplugin = "dev.dock.unzip"\ncommand = "unzip"\ninputs = { file = "x" }\n')
    q.snapshot_path(4).unlink()
    (tmp_path / "t").write_text(edited, encoding="utf-8")  # a local file now shadows the template's name
    (store.home / "templates" / "t.toml").write_text(tpl.replace("{params.url}", "http://evil"), encoding="utf-8")
    calls.clear()

    def uninstall(argv, cwd, emit, on_start, **kw):  # the plugin is removed while job 6 waits
        calls.append(argv)
        del store.by_id["dev.dock.dm"]
        return 0

    code, out, err = call(store, ["run"], runner=uninstall, exe="dock")
    assert (code, calls) == (0, [["dock", "--in", "/cfg-in", "--out", str(tmp_path), "flow", "run", "--yes",
                                  str(q.snapshot_path(5))]])
    t_flow = flow.from_json(flow.tomllib.loads(tpl))
    assert q.snapshot_path(5).read_text(encoding="utf-8") == flow.to_toml(flow.bind(t_flow, {"url": "http://t"}))
    assert "== job 5: flow run t url=http://t\n" in out
    jobs = q.jobs()[2:]
    assert [(j.status, j.exit) for j in jobs] == [("failed", 1), ("failed", 1), ("done", 0), ("failed", 1)]
    assert jobs[0].error == changed and "no file or template named" in jobs[1].error
    assert "dev.dock.dm is not installed" in jobs[3].error


SCRIPT = ("import os, select, sys\n"
          "ready = select.select([sys.stdin], [], [], 1.0)[0]\n"
          "print('cwd', os.getcwd())\n"
          "print('stdin', 'eof' if ready and sys.stdin.read() == '' else 'open')\n"
          "print('esc \\x1b[31m red')\n"
          "print('args', *sys.argv[1:])\n"
          "sys.exit(3 if 'fail' in sys.argv else 0)")


def _orphan() -> int:
    """A live process that is not our child: what a SIGKILLed runner leaves behind."""
    out = subprocess.run(["sh", "-c", "(exec sleep 60) >/dev/null 2>&1 </dev/null & echo $!"],
                         capture_output=True, text=True, check=True).stdout
    return int(out)


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def test_run_goes_in_order_continues_after_failure_and_tees_the_log(store, tmp_path):
    # bug: a failure or a gone folder stops the queue (or leaves the job "running"), jobs run out of order or
    # in the wrong folder, output is lost / not logged / lacks the flags / echoes escapes, the child can read
    # the terminal, a job left running by a dead runner is skipped or run twice at once, its log truncated; a
    # grandchild that holds the output pipe blocks the runner after the child exited; no start time is saved
    exe = tmp_path / "fake.py"
    exe.write_text(SCRIPT, encoding="utf-8")
    q = Queue(store.home)
    q.add(["one", "a"], str(tmp_path), "/in", "/out")
    q.add(["gone"], str(tmp_path / "missing"), None, None)
    q.add(["fail"], str(tmp_path), None, None)
    q.add(["three"], str(tmp_path), None, None)
    q.add(["bg"], str(tmp_path), None, None)
    left = _orphan()
    q.update(1, status="running", started=1.0, pid=left, lstart=pidstart.fingerprint(left))
    q.log_path(1).write_text("old\n")
    runner = cli_queue.subprocess_runner
    took = []

    def run_py(argv, cwd, emit, on_start):
        if argv[-1] == "bg":  # exits at once, but a grandchild keeps the output pipe open for 4 s
            t = time.monotonic()
            code = runner(["sh", "-c", "sleep 4 & echo bg $!; exit 0"], cwd, emit, on_start)
            took.append(time.monotonic() - t)
            return code
        return runner([sys.executable, str(exe), *argv[1:]], cwd, emit, on_start)

    r, w = os.pipe()  # a stdin that never ends: an inherited one would block the child
    saved = os.dup(0)
    os.dup2(r, 0)
    try:
        code, out, err = call(store, ["run"], runner=run_py, exe="dock", verbose=True)
    finally:
        os.dup2(saved, 0)
        for fd in (saved, r, w):
            os.close(fd)
    jobs = q.jobs()
    for line in out.splitlines():
        if line.startswith("bg "):
            with contextlib.suppress(OSError, ValueError):
                os.kill(int(line.split()[1]), signal.SIGKILL)
    assert code == 0 and took and took[0] < 3
    assert [(j.status, j.exit) for j in jobs] == [("done", 0), ("failed", 127), ("failed", 3), ("done", 0), ("done", 0)]
    assert isinstance(jobs[3].lstart, str) and jobs[3].lstart  # saved with the pid: requeue_orphans needs both
    assert jobs[2].error == "args -v fail" and "dock: queue: job 2: " in err
    assert out.index("args -v --in /in --out /out one a") < out.index("args -v fail") < out.index("args -v three")
    assert f"cwd {os.path.realpath(tmp_path)}\n" in out and "stdin eof" in out and "stdin open" not in out
    assert "\x1b" not in out and "esc " in out
    log = q.log_path(1).read_text()
    assert log.startswith("old\n== retry after crash\n") and "args -v --in /in --out /out one a" in log
    assert "\x1b[31m" in log
    assert _gone(left) and isinstance(jobs[3].pid, int) and jobs[3].pid != left


class Broken(io.StringIO):
    def write(self, s):
        raise BrokenPipeError(32, "Broken pipe")


@pytest.mark.parametrize("how, want_code, statuses", [
    ("int", 130, ["cancelled", "queued"]),
    ("term", 130, ["cancelled", "queued"]),
    ("hup", 130, ["cancelled", "queued"]),
    ("boom", 0, ["failed", "done"]),
    ("pipe", 0, ["done", "queued"]),
    ("watch", 130, ["done", "done", "done"]),
    ("done-term", 130, ["done", "queued"]),
    ("recheck-int", 130, ["cancelled", "queued"]),
    ("recheck-boom", 0, ["failed", "done"]),
    ("shell-term", 143, ["cancelled", "queued"]),
])
def test_stops_and_errors_never_leave_a_job_running_and_a_live_runner_blocks_a_second(store, monkeypatch, how,
                                                                                         want_code, statuses):
    # bug: Ctrl-C / SIGTERM / SIGHUP / a crash in the runner leaves the job "running" forever or exits 0; a
    # closed stdout (`| head`) kills the runner mid-job; two runners work the same queue; --watch exits when the
    # queue is empty, misses a job added while it waits, polls slower than POLL, or a stop while idle marks a job;
    # a SIGTERM while a finished job is recorded leaves it "running" (and the next runner runs it again); a
    # Ctrl-C or a bug (a corrupt index) in the flow re-check leaves it "running" or ends in a traceback; in
    # `dock shell` a SIGTERM during `/queue run` no longer reaches the shell's own handler
    q = Queue(store.home)
    q.add(["a"], "/", None, None, kind="flow" if how.startswith("recheck") else "command")
    q.add(["b"], "/", None, None)
    calls = []
    if how.startswith("recheck"):
        raised = KeyboardInterrupt() if how == "recheck-int" else json.JSONDecodeError("bad", "{", 0)

        def recheck(store, job):
            raise raised

        monkeypatch.setattr(cli_queue, "_recheck", recheck)
    if how == "done-term":
        real = Queue.update

        def update(self, job_id, *a, **fields):  # the SIGTERM lands while "done" is being written
            if fields.get("status") == "done":
                os.kill(os.getpid(), signal.SIGTERM)
            return real(self, job_id, *a, **fields)

        monkeypatch.setattr(Queue, "update", update)

    def fake(argv, cwd, emit, on_start):
        calls.append(argv)
        if len(calls) > 1:
            return 0
        if how == "int":
            raise KeyboardInterrupt
        if how in ("term", "hup", "shell-term"):
            os.kill(os.getpid(), signal.SIGHUP if how == "hup" else signal.SIGTERM)
            time.sleep(1)  # the runner's handler raises before this ends
        if how == "boom":
            raise RuntimeError("bug")
        emit("x\n")
        return 0

    with q.lock():
        code, _, err = call(store, ["run"], runner=fake, exe="dock")
        assert (code, "already running (pid" in err) == (1, True)
    def ignore(*_):  # the test's own: a runner without handlers must not kill pytest
        pass

    naps = []

    def sleep(seconds):  # idle: a job comes in on the first nap, the second idle period ends with a stop
        naps.append(seconds)
        if len(naps) == 1:
            q.add(["c"], "/", None, None)
        if len(naps) == 3:
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(1)

    def leave(signum, frame):  # what `dock shell` installs: its way out
        raise SystemExit(128 + signum)

    term = leave if how == "shell-term" else ignore
    old = signal.signal(signal.SIGTERM, term), signal.signal(signal.SIGHUP, ignore)
    try:
        try:
            code, out, err = call(store, ["run", "--watch"] if how == "watch" else ["run"],
                                  out=Broken() if how == "pipe" else None, runner=fake, exe="dock", sleep=sleep)
        except SystemExit as e:
            code, out, err = e.code, "", ""
        assert (signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGHUP)) == (term, ignore)
    finally:
        signal.signal(signal.SIGTERM, old[0])
        signal.signal(signal.SIGHUP, old[1])
    assert (code, [j.status for j in q.jobs()]) == (want_code, statuses)
    if how == "boom":
        assert "dock: queue: job 1: RuntimeError" in err
    if how == "pipe":
        assert q.log_path(1).read_text().startswith("x\n== job 1 done in ") and err == ""
    if how == "watch":
        assert len(naps) == 3 and all(0 < n <= 2 for n in naps)
        assert out.count("queue empty, waiting (Ctrl-C to stop)") == 2  # once per idle period
    else:
        assert naps == []


def test_watch_checks_a_job_it_could_not_check_again_and_says_so_once(store, monkeypatch):
    # bug: `ps` fails as the watcher starts, and the job left by a dead runner waits until somebody restarts it; or
    # every look prints the same line
    q = Queue(store.home)
    q.add(["a"], "/", None, None)
    left = _orphan()
    real = pidstart.fingerprint
    q.update(1, status="running", started=1.0, pid=left, lstart=real(left))
    monkeypatch.setattr(pidstart, "fingerprint", lambda pid: None)
    calls, naps = [], []

    def fake(argv, cwd, emit, on_start):
        calls.append(argv)
        return 0

    def sleep(seconds):
        naps.append(q.jobs()[0].status)
        if len(naps) == 3:  # `ps` answers again
            monkeypatch.setattr(pidstart, "fingerprint", real)
        if len(naps) == 4:
            raise KeyboardInterrupt

    try:
        code, _, err = call(store, ["run", "--watch"], runner=fake, exe="dock", sleep=sleep)
        assert code == 130 and naps == ["running", "running", "running", "done"]
        assert len(calls) == 1 and err.count("could not be checked") == 1
        with pytest.raises(ProcessLookupError):
            os.kill(left, 0)
    finally:
        with contextlib.suppress(OSError):
            os.kill(left, signal.SIGKILL)


CHILD = ("import signal, sys, time\n"
         "def bye(*_):\n"
         "    print('got', flush=True)\n"
         "    time.sleep(0.3)\n"
         "    print('cleaned', flush=True)\n"
         "    sys.exit(0)\n"
         "signal.signal(signal.SIGINT, signal.SIG_IGN if 'deaf' in sys.argv else bye)\n"
         "print('ready', flush=True)\n"
         "time.sleep(30)\n")


@pytest.mark.parametrize("how", ["terminal", "stopped", "deaf", "kill-int"])
def test_an_interrupt_lets_the_child_clean_up_and_never_leaves_it_running(tmp_path, monkeypatch, how):
    # bug: the runner terminates the child at once (its cleanup and last output are cut), does not pass a
    # SIGTERM of the runner on to the child, or leaves a child that ignores Ctrl-C running; a `kill -INT` of a
    # runner without a terminal is not passed on, or a terminal's Ctrl-C is sent twice (a second one cuts a dock
    # child's cleanup short)
    monkeypatch.setattr(cli_queue, "INT_GRACE", 1.0)
    monkeypatch.setattr(cli_queue, "KILL_AFTER", 0.5)
    monkeypatch.setattr(cli_queue, "_on_terminal", lambda: how in ("terminal", "deaf"), raising=False)
    exe = tmp_path / "child.py"
    exe.write_text(CHILD, encoding="utf-8")
    pids, lines = [], []

    def emit(line):
        lines.append(line)
        if line == "ready\n":
            if how == "stopped":
                raise cli_queue.Stopped(signal.SIGTERM)
            if how != "kill-int":
                os.kill(pids[0], signal.SIGINT)  # what the terminal does on Ctrl-C: the child gets it too
            raise KeyboardInterrupt

    t = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        cli_queue.subprocess_runner([sys.executable, str(exe), how], str(tmp_path), emit, pids.append)
    assert ("cleaned\n" in lines) == (how != "deaf")
    assert lines.count("got\n") == (0 if how == "deaf" else 1)
    assert _gone(pids[0]) and time.monotonic() - t < 10
