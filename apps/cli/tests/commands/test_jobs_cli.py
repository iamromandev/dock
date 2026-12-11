"""`dock jobs` and `dock mesh share jobs`: argument handling, what is sent, what is printed. The client is faked."""

import contextlib
import io
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import pytest
from flowkit import GOOD, make_store
from hostkit import flow
from hostkit.manifest import ManifestError
from hostkit.mesh import jobclient
from hostkit.mesh.jobs import JobStore, jobs_root
from hostkit.mesh.peers import Peer
from hostkit.mesh.share import ShareSettings
from hostkit.store import Store
from src.commands import jobs as cli_jobs
from src.commands.jobs import cmd_jobs
from src.commands.mesh import cmd_mesh
from src.config import paths

PEER = Peer(name="bee", fingerprint="SHA256:bee", address="10.0.0.2", port=7900, proto=1, added=1.0)


class JStore(type(make_store())):
    def config(self):
        return {}

    def jobs_dir(self):  # the real rule: a folder beside the (tmp) dock home
        return Store.jobs_dir(self)

    def resolve(self, name):
        for m in self.by_id.values():
            if name in (m.id, *(c.name for c in m.commands)) or name.startswith(m.id + ":"):
                return m, name.rsplit(":", 1)[-1]
        raise ManifestError(f"unknown command '{name}'")


@pytest.fixture
def store(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    s = make_store(tempfile.mkdtemp(prefix="dock-jobs-"))
    s.__class__ = JStore
    s.dirs = paths.Dirs(None, work, "current folder", "current folder", work)
    return s


class Client:
    """Replaces the network calls of hostkit's jobclient; records what the command asked of them."""

    def __init__(self, monkeypatch):
        self.sent, self.calls, self.chosen = [], [], []
        self.raises: BaseException | None = None
        self.rows, self.log, self.outputs = [], [b""], []
        self.notes: list[str] = []
        self.delivered = 0
        self.log_ends: BaseException | None = None
        for name in ("choose_peer", "send", "list_jobs", "follow_log", "get_outputs", "cancel", "remove"):
            monkeypatch.setattr(cli_jobs.jobclient, name, getattr(self, "_" + name))
        monkeypatch.setattr(cli_jobs.jobclient, "fetched_at", lambda store, job_id: None)

    def _choose_peer(self, store, job, *, on=None, **kw):
        if self.raises is not None and not isinstance(self.raises, KeyboardInterrupt):
            raise self.raises
        self.chosen.append((job, on))
        return PEER, list(self.notes)

    def _send(self, store, job, peer, *, out_dir, progress=None, cancelled=lambda: False, **kw):
        if isinstance(self.raises, KeyboardInterrupt):
            raise self.raises
        self.sent.append((job, peer.name, out_dir))
        return "bee-7"

    def _list_jobs(self, store, **kw):
        return self.rows

    def _follow_log(self, store, job_id, write, *, follow, **kw):
        self.calls.append(("log", job_id, follow))
        for piece in self.log:
            if kw["cancelled"]():  # the reader has gone: a real follow stops asking the peer
                break
            self.delivered += 1
            write(piece)
        if self.log_ends is not None:
            raise self.log_ends
        return sum(map(len, self.log))

    def _get_outputs(self, store, job_id, *, to=None, **kw):
        self.calls.append(("get", job_id, to))
        return self.outputs

    def _cancel(self, store, job_id):
        self.calls.append(("cancel", job_id))
        return "cancelled"

    def _remove(self, store, job_id, *, force=False):
        self.calls.append(("rm", job_id, force))
        if self.raises is not None:
            raise self.raises


@pytest.fixture
def client(monkeypatch):
    return Client(monkeypatch)


def run(store, argv, **kw):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cmd_jobs(store, argv, verbose=False, tty=kw.pop("tty", False), **kw)
    return code, out.getvalue(), err.getvalue()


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


def test_send_command_rewrites_the_plugin_to_id_colon_command_and_sends_only_the_named_file(
    store, client, tmp_path
):
    # bug: the bare command name goes to the peer (refused "bad request"), needs are missing, or --in is
    # treated as given when it was not on this command line (a whole folder uploaded by accident)
    work = tmp_path / "work"
    (work / "talk.mp4").write_bytes(b"abc")
    (work / "other.mov").write_bytes(b"zzz")
    code, out, _ = run(store, ["send", "--on", "bee", "dm", "talk.mp4"])
    job, on = client.chosen[0]
    assert (code, on) == (0, "bee")
    assert job.args[0] == "dev.dock.dm:dm" and job.needs == [("dev.dock.dm", "1.0")]
    assert [f.rel for f in job.files] == ["talk.mp4"] and job.has_in is False
    assert "bee-7" in out and client.sent[0][1] == "bee"


def test_send_with_in_flag_sends_the_whole_folder_and_without_it_not(store, client, tmp_path):
    # bug: --in on the send line ignored, so the peer lacks the folder's other files
    frames = tmp_path / "frames"
    frames.mkdir()
    (frames / "a.png").write_bytes(b"1")
    (frames / "b.png").write_bytes(b"2")
    assert run(store, ["send", "--in", str(frames), "dm", "x"])[0] == 0
    job = client.chosen[0][0]
    assert sorted(f.rel for f in job.files) == ["a.png", "b.png"] and job.has_in is True


@pytest.mark.parametrize(
    "argv",
    [
        ["send"],
        ["send", "--on"],
        ["send", "--on", "bee"],
        ["get"],
        ["get", "a", "b"],
        ["log", "x", "--bogus"],
        ["cancel"],
        ["rm", "x", "--bogus"],
        ["nope"],
        ["list", "x"],
        ["send", "--bogus", "dm", "x"],
    ],
)
def test_bad_usage_exits_2_and_sends_nothing(store, client, argv):
    # bug: a malformed line crashes, or sends something, instead of printing the usage
    code, _, err = run(store, argv)
    assert (code, "usage: dock jobs" in err, client.sent, client.calls) == (2, True, [], [])


def test_send_plugin_errors_exit_1_or_2_before_choosing_a_peer(store, client):
    # bug: an unknown command or bad inputs are only found on the peer, after an upload
    assert run(store, ["send", "nope"])[0] == 1
    assert run(store, ["send", "dm"])[0] == 2
    assert client.chosen == []


def test_send_failure_is_one_line_exit_1_and_ctrl_c_is_130_with_nothing_printed_as_sent(store, client):
    # bug: a JobError becomes a traceback; Ctrl-C prints a traceback or "sent"
    client.raises = jobclient.JobError("B doesn't accept jobs")
    code, out, err = run(store, ["send", "dm", "x"])
    assert (code, out, "dock: jobs: B doesn't accept jobs" in err) == (1, "", True)
    client.raises = KeyboardInterrupt()
    code, out, _ = run(store, ["send", "dm", "x"])
    assert (code, out) == (130, "")


def flow_file(tmp_path):
    path = tmp_path / "work" / "f.toml"
    path.write_text(GOOD)
    return path


def test_send_flow_sends_the_bound_snapshot_and_grants_and_needs_with_yes(store, client, tmp_path):
    # bug: the unbound flow or a path is sent, needs lack a plugin, or --yes is not honoured
    flow_file(tmp_path)
    code, _, _ = run(store, ["send", "flow", "run", "--yes", "f.toml", "url=http://x"])
    job = client.chosen[0][0]
    assert code == 0 and job.kind == "flow" and job.args == []
    assert sorted(job.needs) == [("dev.dock.dm", "1.0"), ("dev.dock.unzip", "1.0")]
    assert "http://x" in job.flow and "{params.url}" not in job.flow
    assert any(g.startswith("dev.dock.dm 1.0 ") for g in job.grants)
    assert job.label == "flow run f.toml url=http://x"  # the file's name, not this machine's path
    # what the peer computes from the snapshot is what was approved here
    snapshot = tmp_path / "snapshot.toml"
    snapshot.write_text(job.flow)
    assert flow.grants_summary(flow.load_toml(snapshot), store) == job.grants


def test_send_flow_without_a_terminal_or_yes_asks_nothing_and_sends_nothing(store, client, tmp_path):
    # bug: a flow with permissions is sent unapproved when there is no terminal; or sent after a "no"
    flow_file(tmp_path)
    code, _, err = run(store, ["send", "flow", "run", "f.toml", "url=http://x"])
    assert (code, client.chosen) == (1, []) and "rerun with --yes" in err
    code, _, _ = run(store, ["send", "flow", "run", "f.toml", "url=http://x"], tty=True, ask=lambda q: "n")
    assert (code, client.chosen) == (1, [])
    code, _, _ = run(store, ["send", "flow", "run", "f.toml", "url=http://x"], tty=True, ask=lambda q: "y")
    assert (code, len(client.chosen)) == (0, 1)


def test_send_flow_refuses_keep_because_the_peer_cannot_keep_a_work_folder(store, client, tmp_path):
    # bug: --keep sent as a job argument, which the peer refuses ("bad request") after the upload
    flow_file(tmp_path)
    code, _, err = run(store, ["send", "flow", "run", "--yes", "--keep", "f.toml", "url=http://x"])
    assert (code, client.chosen) == (2, []) and "--keep" in err


def test_list_prints_a_table_with_notes_and_never_a_terminal_escape(store, client):
    # bug: a peer's label or error carries an escape to the terminal; an unreachable peer's note is lost
    client.rows = [
        row(label="evil \x1b[2Jlabel"),
        row(
            id="cee-2",
            peer="cee",
            n=2,
            status="failed",
            exit=3,
            error="boom \x1b]0;x\x07",
            ended=None,
            note="unreachable: last known state",
        ),
        row(id="dee-4", peer="dee", n=4, status="failed", exit=1, error="exit 1"),
    ]
    code, out, _ = run(store, ["list"])
    assert "dee-4" in out and "dee-4: exit 1" not in out  # the EXIT column already says it
    assert code == 0 and "\x1b" not in out and "\x07" not in out
    assert "bee-7" in out and "done" in out and "evil" in out
    assert "cee-2" in out and "failed" in out and "boom" in out and "unreachable: last known state" in out
    assert run(store, [])[1] == out  # `dock jobs` is the list
    client.rows = []
    assert "no jobs" in run(store, [])[1]


def test_log_decodes_split_characters_and_strips_escapes_and_follow_is_passed_on(store, client):
    # bug: a multi-byte character cut between two pieces prints as two replacement marks; a peer's log writes
    # an escape sequence to the terminal
    data = "héllo \x1b[31mred\x1b[0m\nline\n".encode()
    cut = data.index("é".encode()) + 1  # in the middle of the é
    client.log = [data[:cut], data[cut:]]
    code, out, _ = run(store, ["log", "bee-7", "--follow"])
    assert code == 0 and out.startswith("héllo ") and "\x1b" not in out and "�[31mred" in out
    assert client.calls == [("log", "bee-7", True)]
    run(store, ["log", "bee-7"])
    assert client.calls[-1] == ("log", "bee-7", False)


def test_get_cancel_and_rm_pass_their_arguments_and_report(store, client, tmp_path):
    # bug: --to or --force dropped; a job that produced nothing reported as an error
    client.outputs = [tmp_path / "out.wav"]
    code, out, _ = run(store, ["get", "bee-7", "--to", "dest"])
    assert code == 0 and "out.wav" in out
    assert client.calls[-1] == ("get", "bee-7", paths.start_of(store) / "dest")
    client.outputs = []
    assert "no output" in run(store, ["get", "bee-7"])[1]
    assert "cancelled" in run(store, ["cancel", "bee-7"])[1]
    assert run(store, ["rm", "bee-7", "--force"])[0] == 0 and client.calls[-1] == ("rm", "bee-7", True)
    client.raises = jobclient.JobError("bee-7 is running: cancel it first (dock jobs cancel bee-7)")
    code, _, err = run(store, ["rm", "bee-7"])
    assert code == 1 and "cancel it first" in err


def test_share_jobs_on_off_status_shows_counts_and_serve_gets_the_dock_exe(tmp_path, capsys, monkeypatch):
    # bug: status without the queue state; serve with only jobs on refused as "no server"; no exe passed so the
    # gateway cannot run jobs; the missing exe not reported
    s = JStore(home=tmp_path / "h")
    assert cmd_mesh(s, ["share", "jobs", "status"]) == 0 and capsys.readouterr().out.startswith(
        "job sharing: off"
    )
    assert cmd_mesh(s, ["share", "jobs", "on"]) == 0
    jobs = JobStore(jobs_root(s), installed=lambda: {"p": "1"})
    n = jobs.create(
        "a" * 64,
        {
            "label": "l",
            "kind": "command",
            "args": ["p:x"],
            "files": [],
            "needs": [["p", "1"]],
            "grants": None,
            "flow": None,
            "has_in": False,
        },
    )
    jobs.start(n, "a" * 64)
    capsys.readouterr()
    assert cmd_mesh(s, ["share", "jobs", "status"]) == 0
    status = capsys.readouterr().out
    assert "job sharing: on" in status and "1 queued, 0 running" in status
    seen = []
    monkeypatch.setattr("src.commands.mesh.dock_exe", lambda: "/bin/dock")
    assert cmd_mesh(s, ["serve"], serve=lambda st, names, **kw: seen.append((names, kw.get("exe")))) == 0
    assert seen == [([], "/bin/dock")]
    monkeypatch.setattr("src.commands.mesh.dock_exe", lambda: None)
    assert cmd_mesh(s, ["serve"], serve=lambda st, names, **kw: seen.append((names, kw.get("exe")))) == 0
    assert seen[-1] == ([], None) and "can't run" in capsys.readouterr().err
    assert cmd_mesh(s, ["share", "jobs", "off"]) == 0 and not ShareSettings(s).jobs()
    assert cmd_mesh(s, ["serve"], serve=lambda *a, **k: None) == 2  # nothing shared: the usage
    assert cmd_mesh(s, ["share", "jobs", "maybe"]) == 2


def test_share_jobs_status_makes_no_folder(tmp_path, capsys):
    # bug: asking for the status creates the jobs folder (a read-only question with a side effect)
    s = JStore(home=tmp_path / "h")
    ShareSettings(s).set_jobs(True)
    assert cmd_mesh(s, ["share", "jobs", "status"]) == 0
    assert "0 queued, 0 running" in capsys.readouterr().out
    assert not (tmp_path / "h-jobs").exists()
    # a jobs folder that exists is only read: its mode is left as it is
    root = tmp_path / "h-jobs"
    root.mkdir(mode=0o755)
    root.chmod(0o755)
    assert cmd_mesh(s, ["share", "jobs", "status"]) == 0
    assert (root.stat().st_mode & 0o777, list(root.iterdir())) == (0o755, [])


@pytest.mark.parametrize(
    ("local", "g_in", "g_out", "want_in", "want_out"),
    [
        (["--on", "bee"], "frames", None, True, "work"),
        (["--out", "elsewhere"], "frames", None, True, "elsewhere"),
        (["--in", "frames"], None, "gout", True, "gout"),
        (["--on", "bee"], None, None, False, "work"),
    ],
)
def test_send_flags_and_the_global_in_out_are_combined_not_either_or(
    store, client, tmp_path, local, g_in, g_out, want_in, want_out
):
    # bug: any flag of `send` (even --on) making dock ignore a global `dock --in X jobs send`
    frames = tmp_path / "frames"
    frames.mkdir()
    (frames / "a.png").write_bytes(b"1")
    work = tmp_path / "work"
    spelled = {"frames": str(frames), "elsewhere": str(tmp_path / "elsewhere")}
    local = [spelled.get(w, w) for w in local]
    store.dirs = paths.Dirs(
        frames if g_in else None,
        tmp_path / "gout" if g_out else work,
        "--in" if g_in else "current folder",
        "--out" if g_out else "current folder",
        work,
    )
    assert run(store, ["send", *local, "dm", "x"])[0] == 0
    job, out_dir = client.chosen[0][0], client.sent[0][2]
    assert job.has_in is want_in and bool(job.files) is want_in
    assert Path(out_dir).resolve() == (tmp_path / want_out).resolve()


@pytest.mark.parametrize("command", ["nope", "a:b", ""])
def test_send_refuses_a_command_the_plugin_does_not_have_before_choosing_a_peer(
    store, client, monkeypatch, command
):
    # bug: a command the plugin lacks (or one with a ':') only found on the peer, after the upload
    dm = store.by_id["dev.dock.dm"]
    monkeypatch.setattr(store, "resolve", lambda word: (dm, command))
    code, _, err = run(store, ["send", "dev.dock.dm:whatever", "x"])
    assert (code, client.chosen) == (1, []) and "no command" in err and "dev.dock.dm" in err


def test_send_flow_uploads_files_its_params_name_under_their_peer_side_path(store, client, tmp_path):
    # bug: a flow job that names talk.mp4 as a param but never uploads it (the peer fails on a missing file)
    flow_file(tmp_path)
    (tmp_path / "work" / "talk.mp4").write_bytes(b"abc")
    assert run(store, ["send", "flow", "run", "--yes", "f.toml", "url=talk.mp4"])[0] == 0
    job = client.chosen[0][0]
    assert [(f.root, f.rel) for f in job.files] == [("out", "talk.mp4")] and job.args == []
    assert '"url" = "talk.mp4"' in job.flow
    assert str(tmp_path) not in job.flow
    assert job.label == "flow run f.toml url=talk.mp4"
    # a file of a given --in folder arrives in the peer's in/ folder, which is beside its out/ (the peer's cwd)
    frames = tmp_path / "frames"
    frames.mkdir()
    (frames / "a.png").write_bytes(b"1")
    argv = ["send", "--in", str(frames), "flow", "run", "--yes", "f.toml", f"url={frames / 'a.png'}"]
    assert run(store, argv)[0] == 0
    job = client.chosen[1][0]
    assert [(f.root, f.rel) for f in job.files] == [("in", "a.png")] and job.has_in
    assert '"../in/a.png"' in job.flow and str(tmp_path) not in job.flow
    assert job.label == "flow run f.toml url=a.png"  # no folder of this machine in what the peer shows


def test_send_flow_keeps_a_long_text_param_as_text_instead_of_refusing_it_as_an_argument(
    store, client, tmp_path
):
    # bug: every text param offered as a file name, so one over 4096 characters failed "argument is too long"
    flow_file(tmp_path)
    text = "a story " * 625
    assert run(store, ["send", "flow", "run", "--yes", "f.toml", f"url={text}"])[0] == 0
    job = client.chosen[0][0]
    assert job.files == [] and text in job.flow


def test_send_flow_refuses_a_file_whose_real_name_has_braces(store, client, tmp_path):
    # bug: a link "talk.mp4" -> "x{work}.mp4" sent as that name, which the peer then reads as template text
    flow_file(tmp_path)
    work = tmp_path / "work"
    (work / "x{work}.mp4").write_bytes(b"1")
    (work / "talk.mp4").symlink_to(work / "x{work}.mp4")
    code, _, err = run(store, ["send", "flow", "run", "--yes", "f.toml", "url=talk.mp4"])
    assert (code, client.chosen) == (2, []) and "{" in err and "url" in err


def test_send_flow_warns_about_a_param_file_outside_the_in_and_out_folders_and_does_not_send_it(
    store, client, tmp_path
):
    # bug: a file outside the folders uploaded, or silently left out so the peer fails with no hint here
    flow_file(tmp_path)
    secret = tmp_path / "secret.mp4"
    secret.write_bytes(b"s")
    code, _, err = run(store, ["send", "flow", "run", "--yes", "f.toml", f"url={secret}"])
    assert code == 0 and client.chosen[0][0].files == []
    assert "url" in err and "not sent" in err


@pytest.mark.parametrize("value", ["{work}/x", "{steps.1.files[0]}", "{params.url}"])
def test_send_flow_refuses_a_param_value_with_template_text(store, client, tmp_path, value):
    # bug: a value like {work} taken by the peer as its own work folder or a step output
    flow_file(tmp_path)
    code, _, err = run(store, ["send", "flow", "run", "--yes", "f.toml", f"url={value}"])
    assert (code, client.chosen) == (2, []) and "{" in err and "url" in err


def test_send_on_a_terminal_shows_the_machines_ruled_out_only_after_a_good_send(store, client):
    # bug: notes lost, shown without a terminal, shown for a send that failed, or carrying a terminal escape
    client.notes = ["cee is unreachable \x1b[2J"]
    assert "cee is unreachable" not in run(store, ["send", "dm", "x"], tty=False)[2]
    code, _, err = run(store, ["send", "dm", "x"], tty=True)
    assert code == 0 and "cee is unreachable" in err and "\x1b[2J" not in err and "\x1b[2m" in err
    client.raises = jobclient.JobError("cee refused")
    assert "cee is unreachable" not in run(store, ["send", "dm", "x"], tty=True)[2]


@pytest.mark.parametrize(
    ("argv", "call"),
    [
        (["log", "--follow", "bee-7"], ("log", "bee-7", True)),
        (["log", "bee-7", "--follow"], ("log", "bee-7", True)),
        (["get", "bee-7", "--to=dest"], ("get", "bee-7", "dest")),
        (["get", "--to", "dest", "bee-7"], ("get", "bee-7", "dest")),
        (["get", "--to=dest", "bee-7"], ("get", "bee-7", "dest")),
    ],
)
def test_jobs_options_may_come_before_or_after_the_id(store, client, argv, call):
    # bug: `log --follow <id>` or `get <id> --to=DIR` answered with the usage
    assert run(store, argv)[0] == 0
    kind, job_id, extra = call
    expected = paths.start_of(store) / extra if kind == "get" else extra
    assert client.calls[-1] == (kind, job_id, expected)


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_jobs_help_prints_the_usage_and_exits_0(store, client, flag):
    # bug: `dock jobs --help` treated as a mistake (usage on stderr, exit 2)
    code, out, _ = run(store, [flag])
    assert code == 0 and "usage: dock jobs" in out


class BrokenStdout:
    def write(self, text):
        raise BrokenPipeError

    def flush(self):
        raise BrokenPipeError

    def fileno(self):
        raise io.UnsupportedOperation("fileno")


def test_log_into_a_closed_pipe_stops_quietly(store, client, monkeypatch):
    # bug: `dock jobs log x | head` ending in a traceback, or the log going on being fetched
    client.log = [b"a\n", b"b\n", b"c\n"]
    monkeypatch.setattr(sys, "stdout", BrokenStdout())
    assert cmd_jobs(store, ["log", "bee-7", "--follow"], verbose=False, tty=False) == 0
    assert client.delivered == 1


def test_ctrl_c_while_following_a_log_exits_130_after_flushing_a_cut_character(store, client):
    # bug: Ctrl-C leaving the decoder's last half character unprinted, or a traceback instead of 130
    client.log = [b"ab\xc3"]
    client.log_ends = KeyboardInterrupt()
    code, out, _ = run(store, ["log", "bee-7", "--follow"])
    assert code == 130 and out.startswith("ab") and "�" in out
