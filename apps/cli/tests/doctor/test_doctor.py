"""dock doctor, phase 1: core, plugins, planner, output and wiring."""

import contextlib
import http.server
import io
import os
import tempfile
import threading
import time
from unittest import mock

import pytest
from doctorkit import GB, Blocker, DocStore, Usage, cmd, find, new_store, plugin, report, seams, tree
from hostkit import isolation, server, weights
from hostkit.store import Store
from src.commands import doctor
from src.commands.shell import Shell


@pytest.fixture
def blockers():
    made = []
    yield made
    for b in made:
        b.release()


@pytest.fixture
def fast(monkeypatch):
    for name in ("DAEMON_SECONDS", "IMAGE_SECONDS", "LLM_SECONDS", "SLACK"):
        monkeypatch.setattr(doctor, name, 0.3 if name != "SLACK" else 0.1)
    monkeypatch.setattr(doctor, "OVERALL_SECONDS", 1.0)


def test_all_healthy_prints_only_ok_and_exits_0(tmp_path):
    # catches: a healthy setup counted as a problem, or a wrong summary / exit code (AC1)
    store = new_store(plugin("dev.dock.transcribe", port=8001, weights=True), home=tmp_path)
    code, out, _ = cmd(store)
    assert code == 0
    assert out.splitlines()[-1] == "0 failed, 0 warnings, 12 ok"
    assert not [r for r in out.splitlines() if r.startswith(("  fail", "  warn"))]


def test_no_runtime_fails_with_install_fix_and_skips_images():
    # catches: image checks running (or crashing) without a runtime (AC2)
    from hostkit.manifest import ManifestError

    def none(store):
        raise ManifestError("no container runtime found")

    checks = report(new_store(plugin("dev.dock.a")), find_runtime=none)
    rt = find(checks, "container runtime")[0]
    assert rt.level == "fail" and "install Docker" in rt.fix
    assert find(checks, "images")[0].detail.startswith("skipped")
    assert not find(checks, "dev.dock.a image")


def test_daemon_exiting_non_zero_fails_and_no_image_is_inspected():
    # catches: a `version` that exits 1 passing, or image inspects started against a dead daemon
    calls = []

    def run(argv, timeout):
        calls.append(argv)
        return 1, ""

    checks = report(new_store(plugin("dev.dock.a")), run=run)
    assert find(checks, "container runtime")[0].level == "fail"
    assert find(checks, "images")[0].detail.startswith("skipped")
    assert not [a for a in calls if "inspect" in a]


def test_hung_daemon_fails_within_the_timeout(fast, blockers):
    # catches: a hung `version` query hanging doctor (AC2)
    b = Blocker()
    blockers.append(b)
    t0 = time.monotonic()
    checks = report(new_store(), run=b)
    assert time.monotonic() - t0 < 3
    rt = find(checks, "container runtime")[0]
    assert rt.level == "fail" and "start Docker (or Podman)" in rt.fix


@pytest.mark.parametrize(
    "toml",
    ["x = [", '[paths]\nout = "/nonexistent-dock-test/out"\n', '[paths]\nout = "TMP/newout"\n'],
)
def test_bad_config_or_missing_out_fails_the_config_line_and_the_rest_run(tmp_path, toml):
    # catches: a config problem aborting the report instead of one fail line, or doctor creating [paths] out (AC3)
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text(toml.replace("TMP", str(tmp_path)))
    store = new_store(home=home)
    code, out, _ = cmd(store)
    cfg = find(report(store), "config")[0]
    assert cfg.level == "fail" and code == 1
    assert "container runtime" in out and "disk" in out and "llm endpoint" in out
    if "newout" in toml:
        assert "not an existing folder" in cfg.detail
        assert cfg.fix == f"create it: mkdir -p {tmp_path / 'newout'} (or fix the [paths] setting)"
    assert not (tmp_path / "newout").exists()


@pytest.mark.parametrize("gb,level", [(7, "warn"), (1, "fail"), (50, "ok")])
def test_disk_level_follows_free_space(gb, level):
    # catches: wrong thresholds (AC4)
    use = lambda p: Usage(1, 1, gb * GB)  # noqa: E731
    assert find(report(new_store(), disk_usage=use), "disk")[0].level == level
    assert cmd(new_store(), disk_usage=use)[0] == (1 if level == "fail" else 0)  # warnings alone exit 0


def test_two_paths_on_one_file_system_print_one_disk_line(tmp_path):
    # catches: the same file system reported twice (AC4)
    checks = report(new_store(home=tmp_path), hub=tmp_path / "hub" / "deep")
    assert len(find(checks, "disk")) == 1


@pytest.mark.parametrize(
    "output,detail,fix",
    [
        ("", "not built", "dock plugin build dev.dock.a"),
        ("Error: No such image: x", "not built", "dock plugin build dev.dock.a"),
        (
            "Cannot connect to the daemon\nsecond",
            "Cannot connect to the daemon",
            "check the container runtime",
        ),
        (TimeoutError("no answer in 5 s"), "runtime did not answer in 5 s", "check the container runtime"),
    ],
)
def test_missing_image_fails_with_build_fix_and_nothing_is_built(monkeypatch, output, detail, fix):
    # catches: a missing image passing, doctor building it (AC5), or any inspect error told as "not built"
    boom = mock.Mock(side_effect=AssertionError("built"))
    monkeypatch.setattr(isolation, "build", boom)
    monkeypatch.setattr(isolation, "ensure_image", boom)
    store = new_store(plugin("dev.dock.a"))

    def run(argv, t):
        if "inspect" not in argv:
            return 0, ""
        if isinstance(output, Exception):
            raise output  # the inspect itself outlived its own timeout
        return 1, output

    checks = report(store, run=run)
    img = find(checks, "dev.dock.a image")[0]
    assert img.level == "fail" and img.detail == detail and img.fix == fix
    assert not boom.called


def test_weights_fail_only_for_a_plugin_that_declares_them():
    # catches: a plugin without [weights] failing, or a missing file passing (AC6)
    store = new_store(plugin("dev.dock.w", weights=True), plugin("dev.dock.n"))
    checks = report(store, missing=lambda spec, hub: [1])
    assert find(checks, "dev.dock.w weights")[0].detail == "1 of 3 files missing"
    assert find(checks, "dev.dock.w weights")[0].level == "fail"
    assert find(checks, "dev.dock.w weights")[0].fix == (
        "run a w command once to download them (or `dock mesh pull dev.dock.w` from a paired machine)"
    )
    assert not find(checks, "dev.dock.n weights")


@pytest.mark.parametrize(
    "listening,entry_port,healthy,level",
    [
        (False, None, True, "ok"),
        (True, 8123, True, "ok"),
        (True, None, True, "fail"),
        (True, 8123, False, "fail"),
        (True, 9999, True, "fail"),
    ],
)
def test_port_free_own_or_foreign(listening, entry_port, healthy, level):
    # catches: dock's own server reported as foreign, a foreign listener (or an unhealthy / other-port entry) as fine
    store = new_store(plugin("dev.dock.s", port=8123))
    live = {"dev.dock.s": {"port": entry_port}} if entry_port else {}
    checks = report(
        store, accepts=lambda p: listening, live_servers=lambda s: live, healthy=lambda p, h: healthy
    )
    c = find(checks, "dev.dock.s port")[0]
    assert c.level == level
    if level == "fail":
        assert "8123" in c.detail


def test_unknown_id_fails_and_the_rest_still_runs():
    # catches: an unknown id aborting the report (AC8)
    code, out, _ = cmd(new_store(plugin("dev.dock.a")), ["nosuch"])
    assert code == 1 and "nosuch: not installed" in out and "container runtime" in out


def test_named_ids_short_duplicate_and_ambiguous():
    # catches: a short name not matching, a fix with the short name, a plugin named twice checked twice, a
    # short name shared by two plugins picking one (AC8)
    store = new_store(plugin("dev.dock.transcribe"))
    run = lambda argv, t: (1, "") if "inspect" in argv else (0, "")  # noqa: E731
    checks = report(store, ["transcribe", "dev.dock.transcribe"], run=run)
    images = find(checks, "dev.dock.transcribe image")
    assert len(images) == 1 and images[0].fix == "dock plugin build dev.dock.transcribe"
    two = new_store(plugin("dev.dock.transcribe"), plugin("org.x.transcribe"))
    c = find(report(two, ["transcribe"]), "transcribe", "plugins")[0]
    assert c.level == "fail" and "matches several plugins" in c.detail
    assert "dev.dock.transcribe" in c.detail and "org.x.transcribe" in c.detail


def test_no_plugins_installed_prints_the_plugins_group():
    # catches: the plugins group vanishing when nothing is installed
    store = DocStore(home=tempfile.mkdtemp(prefix="dock-doctor-"))
    c = find(report(store), "plugins", "plugins")
    assert [(x.level, x.detail) for x in c] == [("ok", "no plugins installed")]
    assert "plugins\n" in "\n".join(doctor.render(report(store))) + "\n"


def test_brain_and_llm_missing_fail_with_install_fix():
    # catches: a missing planner plugin passing
    store = new_store()
    del store.by_id["dev.dock.llm"]
    c = [x for x in report(store) if x.subject in ("brain", "llm")]
    assert [x.level for x in c] == ["ok", "fail"] and c[1].fix == "dock plugin install plugins/llm"


def _serve():
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_llm_endpoint_default_fails_and_env_var_url_answers():
    # catches: the URL source not shown, or the env var ignored (AC9)
    real = {"http_get": doctor._http_get}
    with socket_closed() as port:
        down = report(new_store(), env={"DOCK_LLM_URL": f"http://127.0.0.1:{port}"}, **real)
    c = find(down, "llm endpoint")[0]
    assert c.level == "fail" and "(DOCK_LLM_URL)" in c.detail
    srv = _serve()
    try:
        url = f"http://127.0.0.1:{srv.server_port}"
        up = find(report(new_store(), env={"DOCK_LLM_URL": url}, **real), "llm endpoint")[0]
    finally:
        srv.shutdown()
        srv.server_close()
    assert up.level == "ok" and f"{url} (DOCK_LLM_URL)" in up.detail
    for raw, want, secrets in [
        ("http://u:secret@127.0.0.1:1/", "http://127.0.0.1:1 (DOCK_LLM_URL)", ["secret"]),
        (
            "http://u:p@ss@127.0.0.1:1/x?token=abc#frag",
            "http://127.0.0.1:1 (",
            ["@ss", "p@", "token", "abc", "frag", "/x"],
        ),
        ("http://u:pw%40x@[::1]:9/p", "http://[::1]:9 (", ["pw", "%40", "/p"]),
        ("http://[::1]/", "http://[::1] (", []),
    ]:
        shown = find(
            report(
                new_store(),
                env={"DOCK_LLM_URL": raw},
                http_get=lambda u, t: (_ for _ in ()).throw(OSError("refused")),
            ),
            "llm endpoint",
        )[0]
        text = "\n".join(doctor.render([shown]))
        assert want in shown.detail and not [x for x in secrets if x in text], text
    # unparseable: a fixed placeholder, never the raw value
    bad = find(
        report(new_store(), env={"DOCK_LLM_URL": "http://u:pw@[::1/x?t=9"}, http_get=mock.Mock()),
        "llm endpoint",
    )[0]
    assert "<invalid URL>" in bad.detail and "pw" not in bad.detail and "t=9" not in bad.detail
    default = find(
        report(new_store(), http_get=lambda u, t: (_ for _ in ()).throw(OSError("refused"))), "llm endpoint"
    )[0]
    assert default.level == "fail" and f"{doctor.DEFAULT_LLM} (default)" in default.detail


@contextlib.contextmanager
def socket_closed():
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    yield port


def test_invalid_llm_url_fails_without_a_request():
    # catches: a bad URL crashing or being fetched
    called = mock.Mock()
    c = find(report(new_store(), env={"DOCK_LLM_URL": "ftp://x"}, http_get=called), "llm endpoint")[0]
    assert c.level == "fail" and "invalid URL" in c.detail and not called.called


def test_a_check_that_raises_becomes_a_fail_line_and_the_rest_run():
    # catches: one exception aborting doctor (AC13)
    def bad(store):
        raise RuntimeError("boom")

    checks = report(new_store(), live_servers=bad, disk_usage=lambda p: 1 / 0)
    d = find(checks, "disk")[0]
    assert d.level == "fail" and d.detail.startswith("error:")
    assert find(checks, "llm endpoint")[0].level == "ok"


def test_hostile_text_is_sanitized_in_every_field():
    # catches: an escape character reaching the terminal (AC14)
    evil = "\x1b[31mX"
    store = new_store(plugin("dev.dock.a" + evil, port=8123, weights=True))
    out = "\n".join(
        doctor.render(
            report(
                store,
                ["dev.dock.a" + evil, "nosuch" + evil],
                env={"DOCK_LLM_URL": "http://" + evil},
                accepts=lambda p: True,
                missing=lambda spec, hub: [1],
                run=lambda argv, t: (0, "") if "version" in argv else (1, ""),
                find_runtime=lambda s: "/bin/" + evil,
            )
        )
    )
    assert "\x1b" not in out and "dock plugin build dev.dock.a" in out and "dock mesh pull dev.dock.a" in out


def test_hung_daemon_llm_and_images_return_within_10_seconds(fast, blockers):
    # catches: a probe awaited without its timeout (AC15)
    b = Blocker()
    blockers.append(b)
    store = new_store(plugin("dev.dock.a"), plugin("dev.dock.b"))
    t0 = time.monotonic()
    checks = report(store, run=b, http_get=b)
    assert time.monotonic() - t0 < 10
    assert find(checks, "llm endpoint")[0].level == "fail" and find(checks, "image")


def test_many_hung_port_probes_return_before_the_overall_deadline(fast, blockers):
    # catches: port probes run one after another on the main thread (6 x accepts/healthy hangs)
    b = Blocker()
    blockers.append(b)
    store = new_store(*[plugin(f"dev.dock.p{i}", port=8100 + i) for i in range(6)])
    t0 = time.monotonic()
    checks = report(store, accepts=b)
    assert time.monotonic() - t0 < 3
    late = [c for c in find(checks, "port") if c.detail == "not checked in time"]
    assert len(late) == 6 and all(c.level == "warn" for c in late)
    b2 = Blocker()
    blockers.append(b2)
    t0 = time.monotonic()
    own = {f"dev.dock.p{i}": {"port": 8100 + i} for i in range(6)}
    checks = report(store, accepts=lambda p: True, live_servers=lambda s: own, healthy=b2)
    assert time.monotonic() - t0 < 3
    assert len([c for c in find(checks, "port") if c.detail == "not checked in time"]) == 6


def test_image_inspects_have_one_fixed_deadline_and_at_most_eight_run_at_once(fast):
    # catches: a deadline growing with the plugin count, an unbounded fan-out, a missed inspect passing silently
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}

    def run(argv, timeout):
        if "inspect" not in argv:
            return 0, ""
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.6)
        with lock:
            state["now"] -= 1
        return 0, ""

    store = new_store(*[plugin(f"dev.dock.p{i}") for i in range(10)])  # plus brain and llm: 12
    t0 = time.monotonic()
    checks = report(store, run=run)
    assert time.monotonic() - t0 < 1.8
    assert state["peak"] <= doctor.IMAGE_PARALLEL
    images = find(checks, "image")
    assert [c.level for c in images].count("ok") == 8
    late = [c for c in images if c.detail == "not checked in time"]
    assert len(late) == 4 and all(c.level == "warn" for c in late)


def _drain():
    deadline = time.monotonic() + 5
    while doctor._live_probes() > 0 and time.monotonic() < deadline:
        time.sleep(0.05)


def test_repeated_runs_with_hung_probes_do_not_pile_up_threads(fast, blockers, monkeypatch):
    # catches: every /doctor in a shell spawning a fresh set of threads while earlier hung ones are still alive
    _drain()  # threads that earlier tests released are still finishing
    monkeypatch.setattr(doctor, "MAX_LIVE_PROBES", doctor._live_probes() + 2)
    b = Blocker()
    blockers.append(b)
    first = report(new_store(), run=b, http_get=b)  # the daemon and the llm probe hang: 2 live threads
    assert find(first, "container runtime")[0].level == "fail"
    second = report(new_store(), run=b, http_get=b)
    for subject in ("container runtime", "llm endpoint"):
        c = find(second, subject)[0]
        assert c.level == "warn" and c.detail == "not checked (earlier checks still running)"
    b.release()
    _drain()
    again = find(report(new_store(), run=b, http_get=b), "llm endpoint")[0]
    assert again.level == "ok"


def test_doctor_changes_nothing_in_a_populated_home(tmp_path, monkeypatch):
    # catches: a read-only check that creates, chmods, builds, downloads or starts (AC12)
    store = Store(tmp_path / "home")
    (store.home / "config.toml").write_text('[container]\nruntime = "docker"\n')
    mesh = store.home / "mesh"
    mesh.mkdir()
    mesh.chmod(0o755)
    (mesh / "key.pem").write_bytes(b"k")
    (store.home / "servers.json").write_text('{"x": {"pid": 99999999}}')
    for mod, name in (
        (isolation, "build"),
        (isolation, "ensure_image"),
        (server, "ensure"),
        (weights, "write_verified"),
    ):
        monkeypatch.setattr(mod, name, mock.Mock(side_effect=AssertionError(name)))
    before = tree(store.home)
    kw = seams(find_runtime=lambda s: "/usr/bin/docker", live_servers=server._read, hub=tmp_path / "nohub")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        doctor.cmd_doctor(store, [], **kw)
    assert tree(store.home) == before and "AssertionError" not in out.getvalue()


def test_bogus_option_exits_2_with_usage():
    # catches: an unknown option being taken for a plugin id (AC16)
    code, out, err = cmd(new_store(), ["--bogus"])
    assert code == 2 and err.startswith("usage: dock doctor") and out == ""


def test_slash_doctor_in_the_shell_prints_the_report():
    # catches: /doctor missing from the shell (AC16)
    session = mock.Mock()
    session.running.return_value = []
    shell = Shell(new_store(), session)
    shell.doctor_seams = seams()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        shell.run_line("/doctor")
    assert "0 failed" in out.getvalue() and "core" in out.getvalue()


def test_doctor_cannot_be_queued(tmp_path):
    # catches: `dock queue add doctor` being accepted (AC16)
    from src.commands import queue

    store = Store(tmp_path)
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        code = queue.cmd_queue(store, ["add", "doctor"])
    assert code == 2 and "cannot be queued" in err.getvalue()


def test_doctor_runs_through_main_with_a_broken_paths_table(tmp_path, monkeypatch, capsys):
    # catches: main()'s up-front [paths] resolve blocking doctor (AC3, AC16)
    from src import main as m

    (tmp_path / "config.toml").write_text('[paths]\nout = "/nonexistent-dock-test/out"\n')
    monkeypatch.setenv("DOCK_HOME", str(tmp_path))
    real = doctor.run_checks
    monkeypatch.setattr(doctor, "run_checks", lambda s, ids, **kw: real(s, ids, **seams()))
    assert m.main(["doctor"]) == 1
    out = capsys.readouterr().out
    assert "fail  dock home, config" in out and not os.path.exists("/nonexistent-dock-test")
    assert m.main(["doctor", "--bogus"]) == 2


def test_in_and_out_flags_are_ignored_with_a_note(tmp_path, monkeypatch, capsys):
    # catches: --in/--out silently swallowed, or resolved (and the out folder created) for doctor
    from src import main as m

    monkeypatch.setenv("DOCK_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(doctor, "cmd_doctor", lambda store, args: 0)
    for flag in ("--in", "--out"):
        assert m.main([flag, str(tmp_path / "x"), "doctor"]) == 0
        assert "dock: doctor ignores --in/--out" in capsys.readouterr().err
    assert not (tmp_path / "x").exists()


def test_run_kills_the_whole_process_group_on_timeout(tmp_path):
    # catches: only the shell killed on a timeout, its child left running
    pidfile = tmp_path / "pid"
    t0 = time.monotonic()
    with pytest.raises(TimeoutError):
        doctor._run(["sh", "-c", f"sleep 30 & echo $! > {pidfile}; sleep 30"], 1.0)
    assert time.monotonic() - t0 < 3
    pid = int(pidfile.read_text())
    for _ in range(40):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        os.kill(pid, 9)
        pytest.fail("the child of the timed-out command is still running")


def test_run_survives_output_that_is_not_utf8():
    # catches: a UnicodeDecodeError out of a runtime that prints raw bytes
    code, out = doctor._run(["sh", "-c", "printf '\\377ok'"], 5.0)
    assert code == 0 and out.endswith("ok")
