"""dock starts a plugin's [server] when it is granted and down. No container runtime needed: the server is the
stand-in tests/fixtures/server/serve.py."""

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hostkit import approve, server
from hostkit.store import Store

SERVE = ROOT / "tests" / "fixtures" / "server" / "serve.py"
PID = "dev.t.radio"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def dead(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def group_empty(pgid: int) -> bool:
    """No process in the group (EPERM is what macOS says for a group of zombies only)."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError, PermissionError:
        return True
    return False


def toml_list(items) -> str:
    return "[" + ", ".join(json.dumps(i) for i in items) + "]"


class ServerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dock-server-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.notices = []
        self.store = Store(self.tmp / "home", notice=self.notices.append)
        self.port = free_port()
        self.said = []
        self.addCleanup(self.kill_everything)

    @staticmethod
    def kill_group(proc):
        """Whatever the code under test did, the server's whole group is gone at the end."""
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()

    def kill_everything(self):
        """No process may outlive a test, whatever the code under test did."""
        reg = self.store.home / "servers.json"
        if reg.exists():
            try:
                for e in json.loads(reg.read_text()).values():
                    os.killpg(e["pgid"], signal.SIGKILL)
            except ValueError, OSError, KeyError:
                pass

    def folder(
        self, mode="ok", cmd="bin/py", args=None, timeout=30, port=None, pid=PID, version="0.1.0", env=()
    ):
        """A plugin folder whose [server] runs the fixture in `mode`."""
        src = self.tmp / "src" / pid
        (src / "bin").mkdir(parents=True, exist_ok=True)
        (src / "bin" / "py").write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')
        (src / "bin" / "py").chmod(0o755)
        (src / "Dockerfile").write_text("FROM scratch\n")
        args = args if args is not None else [str(SERVE), str(port or self.port), mode]
        (src / "plugin.toml").write_text(
            f'id = "{pid}"\nversion = "{version}"\napi_version = "2"\n\n[run]\ncontainer = {{ cmd = "x" }}\n\n'
            f"[capabilities]\nenv = {toml_list(env)}\n\n"
            f'[[commands]]\nname = "go"\n\n[server]\ncmd = "{cmd}"\nargs = {toml_list(args)}\n'
            f"port = {port or self.port}\nstart_timeout = {timeout}\n"
        )
        return src

    def plugin(self, granted=True, pid=PID, **kw):
        """An installed plugin (see folder); returns its manifest."""
        self.store.install(self.folder(pid=pid, **kw), server_granted=granted)
        return self.store.get(pid)

    def ensure(self, m, cancelled=lambda: False, on_start=None):
        return server.ensure(self.store, m, self.said.append, cancelled, on_start=on_start)

    def spy_popen(self):
        procs = []
        real = subprocess.Popen

        def spy(*a, **kw):
            proc = real(*a, **kw)
            if (
                os.path.basename(a[0][0]) != "ps"
            ):  # the identity check of a recorded server also goes through Popen
                procs.append(proc)
                self.addCleanup(self.kill_group, proc)
            return proc

        patcher = mock.patch.object(server.subprocess, "Popen", side_effect=spy)
        patcher.start()
        self.addCleanup(patcher.stop)
        return procs

    def by_hand(self, mode):
        """A server the test started itself (not dock): killed at the end."""
        p = subprocess.Popen([sys.executable, str(SERVE), str(self.port), mode], stdout=subprocess.DEVNULL)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        end = time.monotonic() + 10
        while mode != "silent" and not self.listening() and time.monotonic() < end:
            time.sleep(0.05)
        return p

    def listening(self) -> bool:
        try:
            socket.create_connection(("127.0.0.1", self.port), timeout=0.5).close()
        except OSError:
            return False
        return True


class Start(ServerCase):
    def test_starts_in_plugin_root_logs_and_is_healthy(self):
        # bug: wrong cwd, output lost, or ensure returns before the server answers
        m = self.plugin()
        seen = []
        record = self.ensure(m, on_start=seen.append)
        (entry,) = server.running(self.store)
        self.assertEqual(
            (record, seen), (entry, [entry])
        )  # what it returns is the record that identifies the server
        self.assertEqual(server.identity(record), (PID, entry["pid"], entry["lstart"]))
        self.assertTrue(server.healthy(self.port, "/health"))
        log = self.store.logs_dir / f"{PID}-server.log"
        self.assertIn(f"cwd={os.path.realpath(m.root)}", log.read_text())
        self.assertEqual(self.said, [f"starting radio server… (log: {log})"])

    def test_bare_name_is_found_on_path(self):
        # bug: a bare cmd is only tried as a path under the root
        m = self.plugin(cmd="dockpy", args=[str(SERVE), str(self.port), "ok"])
        bindir = self.tmp / "pathbin"
        bindir.mkdir()
        (bindir / "dockpy").write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')
        (bindir / "dockpy").chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"}):
            self.assertTrue(self.ensure(m))
        self.assertTrue(server.healthy(self.port, "/health"))

    def test_already_healthy_starts_nothing_and_is_fast(self):
        # bug: a second command starts a second server, or pays for a lock and a spawn
        m = self.plugin()
        self.assertTrue(self.ensure(m))
        before = [e["pid"] for e in server.running(self.store)]
        t = time.monotonic()
        self.assertIsNone(self.ensure(m))
        self.assertLess(time.monotonic() - t, 0.05)
        self.assertEqual([e["pid"] for e in server.running(self.store)], before)

    def test_a_server_you_started_is_used_not_recorded(self):
        # bug: dock records (and later stops) a server it did not start
        m = self.plugin()
        self.by_hand("ok")
        self.assertFalse(self.ensure(m))
        self.assertEqual(server.running(self.store), [])
        self.assertFalse(server.stop(self.store, PID))
        self.assertTrue(server.healthy(self.port, "/health"))

    def test_not_granted_means_no_start(self):
        # bug: a manifest alone starts a program on the host
        m = self.plugin(granted=False)
        self.assertFalse(self.ensure(m))
        self.assertFalse(self.listening())
        self.assertEqual(self.said, [])


class Failures(ServerCase):
    def test_never_answers_times_out_and_the_process_is_gone(self):
        # bug: the process of a server that never answers is left running
        procs = self.spy_popen()
        m = self.plugin(mode="never", timeout=1)
        with self.assertRaises(server.ServerError) as cm:
            self.ensure(m)
        log = self.store.logs_dir / f"{PID}-server.log"
        self.assertEqual(str(cm.exception), f"dock: the radio server did not start in 1 s; see {log}")
        self.assertTrue(dead(procs[0].pid))
        self.assertEqual(server.running(self.store), [])

    def test_exits_at_once_is_an_error_before_the_timeout(self):
        # bug: an early exit waits out the whole start_timeout
        m = self.plugin(mode="exit", timeout=30)
        t = time.monotonic()
        with self.assertRaises(server.ServerError):
            self.ensure(m)
        self.assertLess(time.monotonic() - t, 10)

    def test_cancelled_stops_the_process_and_raises_keyboard_interrupt(self):
        # bug: Ctrl-C leaves the half-started server behind
        procs = self.spy_popen()
        m = self.plugin(mode="silent", timeout=30)
        seen = []
        with self.assertRaises(KeyboardInterrupt):
            self.ensure(m, cancelled=lambda: True, on_start=seen.append)
        self.assertEqual(
            [r["pid"] for r in seen], [procs[0].pid]
        )  # the owner heard of it before the wait was cut
        self.assertTrue(dead(procs[0].pid))
        self.assertEqual(server.running(self.store), [])

    def test_port_in_use_by_something_else(self):
        # bug: a second program is started on a taken port, or the user is told nothing
        m = self.plugin()
        self.by_hand("never")
        with self.assertRaises(server.ServerError) as cm:
            self.ensure(m)
        log = self.store.logs_dir / f"{PID}-server.log"
        self.assertEqual(
            str(cm.exception),
            f"dock: port {self.port} is in use but the radio server does not answer; see {log}",
        )

    def test_cmd_not_found(self):
        # bug: a raw FileNotFoundError reaches the user
        m = self.plugin(cmd="no-such-program-dock")
        with self.assertRaises(server.ServerError) as cm:
            self.ensure(m)
        self.assertEqual(
            str(cm.exception), "dock: cannot start the radio server: no-such-program-dock not found"
        )


class Healthy(ServerCase):
    def test_only_a_plain_200_counts_whatever_the_body_size(self):
        # bug: a redirect is followed, or a big body makes a healthy server look down
        for mode, expected in (("ok", True), ("redirect", False), ("big", True), ("never", False)):
            with self.subTest(mode):
                self.port = free_port()
                self.by_hand(mode)
                self.assertIs(server.healthy(self.port, "/health"), expected)

    def test_nothing_listening_and_a_non_ascii_path_are_unhealthy(self):
        # bug: a path http.client cannot encode raises out of the health check
        self.assertFalse(server.healthy(self.port, "/health"))
        self.by_hand("ok")
        self.assertFalse(server.healthy(self.port, "/h\u00e9alth"))


class Registry(ServerCase):
    def test_running_stop_and_unknown_id(self):
        # bug: stop leaves the process or the record behind, or claims to stop an id it never started
        self.ensure(self.plugin())
        (entry,) = server.running(self.store)
        self.assertEqual(
            (entry["port"], set(entry)), (self.port, {"id", "pid", "pgid", "port", "started", "lstart"})
        )
        self.assertEqual(entry["id"], PID)
        self.assertEqual(oct((self.store.home / "servers.json").stat().st_mode & 0o777), "0o600")
        self.assertTrue(server.stop(self.store, PID))
        self.assertTrue(dead(entry["pid"]))
        self.assertEqual(server.running(self.store), [])
        self.assertFalse(server.stop(self.store, "dev.t.unknown"))

    def test_dead_pids_are_pruned_and_a_corrupt_file_is_empty_with_one_warning(self):
        # bug: a stale record blocks a restart, or a corrupt file crashes every command
        reg = self.store.home / "servers.json"
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        reg.write_text(json.dumps({PID: {"pid": gone.pid, "pgid": gone.pid, "port": 1, "started": 0}}))
        self.assertEqual(server.running(self.store), [])
        reg.write_text("{not json")
        self.assertEqual(server.running(self.store), [])
        self.assertEqual(server.running(self.store), [])
        self.assertEqual(len(self.notices), 1)
        self.assertIn("servers.json", self.notices[0])


class Group(ServerCase):
    def test_a_grandchild_that_ignores_sigterm_is_killed_with_the_group(self):
        # bug: stop returns when the leader is gone and leaves a stubborn child running
        m = self.plugin(mode="stubborn")
        self.ensure(m)
        (entry,) = server.running(self.store)
        child = int(
            re.search(r"child=(\d+)", (self.store.logs_dir / f"{PID}-server.log").read_text()).group(1)
        )
        self.assertTrue(server.stop(self.store, PID, grace=0.5))
        self.assertTrue(group_empty(entry["pgid"]))
        end = time.monotonic() + 5
        while not dead(child) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertTrue(dead(child))

    def test_a_record_failure_leaves_no_process_and_says_so(self):
        # bug: a failure between Popen and the try leaks the server
        for exc, expected in (
            (OSError("disk full"), server.ServerError),
            (KeyboardInterrupt(), KeyboardInterrupt),
        ):
            with self.subTest(type(exc).__name__):
                procs = self.spy_popen()
                m = self.plugin()
                with mock.patch.object(server, "_record", side_effect=exc), self.assertRaises(expected):
                    self.ensure(m)
                self.assertTrue(dead(procs[-1].pid))
                self.assertTrue(group_empty(procs[-1].pid))
                self.assertEqual(server.running(self.store), [])

    def test_a_permission_error_from_killpg_is_a_dead_record_not_a_crash(self):
        # bug: a group that is not ours raises out of stop
        procs = self.spy_popen()
        self.ensure(self.plugin())
        with mock.patch.object(server.os, "killpg", side_effect=PermissionError):
            self.assertTrue(server.stop(self.store, PID, grace=0.1))
        self.assertEqual(server.running(self.store), [])
        self.assertIsNone(procs[0].poll())  # nothing was signalled

    def test_a_record_that_is_not_the_process_dock_started_is_pruned_and_never_signalled(self):
        # bug: a reused pid or pgid gets SIGTERM from `dock` because the number matches
        other = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.addCleanup(self.kill_group, other)
        good = {
            "pid": other.pid,
            "pgid": other.pid,
            "port": 1,
            "started": 0,
            "lstart": server._fingerprint(other.pid),
        }
        reg = self.store.home / "servers.json"
        for name, entry in (
            ("fingerprint", {**good, "lstart": "Mon Jan  1 00:00:00 2001"}),
            ("no fingerprint", {k: v for k, v in good.items() if k != "lstart"}),
            ("pgid", {**good, "pgid": other.pid + 7}),
            ("pgid 1", {**good, "pgid": 1}),
        ):
            with self.subTest(name), mock.patch.object(server.os, "killpg") as killpg:
                reg.write_text(json.dumps({PID: entry}))
                self.assertFalse(server.stop(self.store, PID))
                self.assertEqual(server.running(self.store), [])
                killpg.assert_not_called()
        reg.write_text(json.dumps({PID: good}))
        self.assertEqual(
            [e["id"] for e in server.running(self.store)], [PID]
        )  # the same record, matching: alive
        self.assertIsNone(other.poll())


    def test_a_server_that_cannot_be_checked_keeps_its_record_and_is_not_signalled(self):
        # bug: one slow or failed `ps` makes dock forget a running server, which it can then never stop
        procs = self.spy_popen()
        self.ensure(self.plugin())
        with (
            mock.patch.object(server, "_fingerprint", return_value=None),
            mock.patch.object(server.os, "killpg") as killpg,
        ):
            self.assertEqual([e["id"] for e in server.running(self.store)], [PID])
            self.assertFalse(server.stop(self.store, PID))  # it may be another process by now
            killpg.assert_not_called()
        self.assertEqual(len(self.notices), 1)
        self.assertIn(PID, self.notices[0])
        self.assertTrue(server.stop(self.store, PID))
        self.assertTrue(dead(procs[-1].pid))


class Concurrency(ServerCase):
    def test_two_ensures_start_one_server(self):
        # bug: two docks both start the server, the second dies on the port
        procs = self.spy_popen()
        m = self.plugin()
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.ensure(m))) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual((sorted(r is not None for r in results), len(procs)), ([False, True], 1))

    def test_concurrent_records_and_reads_lose_nothing(self):
        # bug: a read-modify-write without the lock drops a record
        procs = [subprocess.Popen(["sleep", "30"], start_new_session=True) for _ in range(6)]
        for p in procs:
            self.addCleanup(self.kill_group, p)
        stop_reading = threading.Event()
        reader = threading.Thread(
            target=lambda: [server.running(self.store) for _ in iter(stop_reading.is_set, True)]
        )
        reader.start()
        threads = [
            threading.Thread(target=server._record, args=(self.store, f"dev.t.p{i}", p, 2000 + i))
            for i, p in enumerate(procs)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        stop_reading.set()
        reader.join(30)
        self.assertEqual(
            sorted(e["id"] for e in server.running(self.store)), [f"dev.t.p{i}" for i in range(6)]
        )

    def test_reading_never_writes(self):
        # bug: a plain read rewrites the file outside the lock
        reg = self.store.home / "servers.json"
        reg.write_text(json.dumps({PID: {"pid": 2**30, "pgid": 2**30, "port": 1, "started": 0}}))
        before = reg.read_text()
        self.assertEqual(server._read(self.store), {})
        self.assertEqual(reg.read_text(), before)


class Environment(ServerCase):
    def test_the_server_gets_an_allowlist_and_its_port(self):
        # bug: every secret in dock's environment reaches a host program
        m = self.plugin(env=["DOCK_PLUGIN_ONLY", "NOT_DOCK"])
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.tmp),
            "LC_ALL": "C",
            "SECRET_TOKEN": "x",
            "DOCK_PLUGIN_ONLY": "1",
            "DOCK_OTHER": "2",
            "NOT_DOCK": "3",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            self.ensure(m)
        line = (self.store.logs_dir / f"{PID}-server.log").read_text()
        seen = json.loads(re.search(r"env=(\{.*\})", line).group(1))
        self.assertEqual(
            {k: seen.get(k) for k in env if k in seen},
            {"PATH": os.environ["PATH"], "HOME": str(self.tmp), "LC_ALL": "C", "DOCK_PLUGIN_ONLY": "1"},
        )
        self.assertEqual(seen["DOCK_SERVER_PORT"], str(self.port))
        for name in ("SECRET_TOKEN", "DOCK_OTHER", "NOT_DOCK"):
            self.assertNotIn(name, seen)


class Hardening(ServerCase):
    def test_a_relative_which_result_is_not_found(self):
        # bug: a relative PATH entry makes dock run something under the current folder
        m = self.plugin(cmd="dockpy")
        with (
            mock.patch.object(server.shutil, "which", return_value="rel/dockpy"),
            self.assertRaises(server.ServerError) as cm,
        ):
            self.ensure(m)
        self.assertIn("dockpy not found", str(cm.exception))

    def test_a_symlinked_log_is_refused_and_a_new_one_is_private(self):
        # bug: the server's output is written through a planted symlink
        log = self.store.logs_dir / f"{PID}-server.log"
        target = self.tmp / "victim"
        log.symlink_to(target)
        with self.assertRaises(server.ServerError):
            self.ensure(self.plugin())
        self.assertFalse(target.exists())
        log.unlink()
        self.ensure(self.plugin())
        self.assertEqual(oct(log.stat().st_mode & 0o777), "0o600")

    def test_a_finished_child_is_reaped_before_the_record_is_checked(self):
        # bug: a server that died under a long-lived dock stays a zombie and looks alive
        procs = self.spy_popen()
        self.ensure(self.plugin())
        os.kill(procs[0].pid, signal.SIGKILL)
        time.sleep(0.3)
        self.assertEqual(server.running(self.store), [])
        with self.assertRaises(ChildProcessError):
            os.waitpid(procs[0].pid, os.WNOHANG)


class Grant(ServerCase):
    def test_grant_is_asked_for_once_and_again_when_cmd_args_or_port_change(self):
        # bug: a changed command line runs on an old approval
        base = self.plugin(args=["a", "b c"], port=2001)
        (line,) = [g for g in approve.added(base, None) if g.startswith("host:server")]
        self.assertEqual(line, "host:server (bin/py a 'b c' on port 2001)")
        self.assertEqual(approve.added(base, base), [])
        for name, kw in (
            ("args", {"args": ["a", "x"], "port": 2001}),
            ("port", {"args": ["a", "b c"], "port": 2002}),
        ):
            with self.subTest(name):
                new = self.plugin(pid=f"dev.t.g{name}", **kw)
                self.assertEqual(len(approve.added(new, base)), 1)
        with self.subTest("an install that never had the grant is asked again, with the same [server]"):
            ungranted = self.plugin(granted=False, pid="dev.t.gnone")
            self.assertEqual(approve.added(ungranted, ungranted), [])  # by manifest alone: nothing changed
            self.assertEqual(len(approve.added(ungranted, ungranted, self.store)), 1)
            self.assertTrue(approve.server_added(ungranted, ungranted, self.store))
            self.assertTrue(approve.server_added(ungranted, None, self.store))
            self.assertFalse(approve.server_added(base, base, self.store))
            self.assertEqual(approve.added(base, base, self.store), [])
        with self.subTest("control characters are escaped"):
            hostile = self.plugin(args=["\x1b[2Jhi"], port=2003, pid="dev.t.ghostile")
            (line,) = [g for g in approve.added(hostile, None) if g.startswith("host:server")]
            self.assertNotIn("\x1b", line)
            self.assertIn("\\x1b", line)


class Granted(ServerCase):
    def test_grant_is_recorded_per_key_and_old_installs_have_none(self):
        # bug: a grant for one command line is honoured for another, or an old install auto-starts
        m = self.plugin(granted=True)
        self.assertTrue(self.store.server_granted(m))
        idx = self.store.index()
        del idx[PID]["server_granted"]
        self.store._save_index(idx)
        self.assertFalse(self.store.server_granted(self.store.get(PID)))
        idx[PID]["server_granted"] = "something else :1"
        self.store._save_index(idx)
        self.assertFalse(self.store.server_granted(self.store.get(PID)))


class Listing(ServerCase):
    def test_list_lines_show_id_port_pid_uptime_and_health_and_none_says_so(self):
        # bug: a line misses a column, a server that does not answer shows as ok, or an empty list prints nothing
        self.assertEqual(server.list_lines(self.store), [])
        self.ensure(self.plugin())
        (entry,) = server.running(self.store)
        (line,) = server.list_lines(self.store, now=entry["started"] + 192)
        self.assertEqual(line.split(), [PID, str(self.port), str(entry["pid"]), "3m12s", "ok"])
        other = free_port()
        mute = subprocess.Popen(
            [sys.executable, str(SERVE), str(other), "never"],
            stdout=subprocess.DEVNULL,
            start_new_session=True,
        )  # recorded as dock's, but it answers 404
        self.addCleanup(self.kill_group, mute)
        server._record(self.store, "dev.t.mute", mute, other)
        end = time.monotonic() + 10
        while not server._accepts(other) and time.monotonic() < end:
            time.sleep(0.05)
        lines = {ln.split()[0]: ln.split() for ln in server.list_lines(self.store)}
        self.assertEqual(lines["dev.t.mute"][1], str(other))
        self.assertEqual(" ".join(lines["dev.t.mute"][4:]), "not answering")
        self.assertEqual(lines[PID][4], "ok")

    def test_uptime_is_seconds_minutes_or_hours(self):
        # bug: a unit is dropped or a minute shows as 60s
        self.assertEqual(
            [server.uptime(s) for s in (0, 59, 60, 192, 3600, 3725)],
            ["0s", "59s", "1m00s", "3m12s", "1h00m", "1h02m"],
        )

    def test_stop_many_stops_only_the_ids_given(self):
        # bug: stopping the shell's servers also stops one an earlier dock run started
        mine, theirs = self.plugin(), self.plugin(pid="dev.t.theirs", port=free_port())
        self.ensure(mine)
        self.ensure(theirs)
        pids = {e["id"]: e["pid"] for e in server.running(self.store)}
        wrong = {PID: (pids[PID], "not the start time")}  # a record that is not the one this shell started
        self.assertEqual(server.stop_many(self.store, [PID], grace=1.0, expected=wrong), [])
        self.assertFalse(dead(pids[PID]))
        self.assertEqual(len(server.running(self.store)), 2)
        right = {PID: next((e["pid"], e["lstart"]) for e in server.running(self.store) if e["id"] == PID)}
        self.assertEqual(
            server.stop_many(self.store, [PID, "dev.t.unknown"], grace=1.0, expected=right), [PID]
        )
        self.assertTrue(dead(pids[PID]))
        self.assertEqual([e["id"] for e in server.running(self.store)], ["dev.t.theirs"])
        self.assertFalse(dead(pids["dev.t.theirs"]))

    def test_stop_many_stops_in_parallel_and_waits_outside_the_registry_lock(self):
        # bug: servers that ignore SIGTERM are waited on one after the other (3 x grace), or the wait holds the lock
        ids = [f"dev.t.s{i}" for i in range(3)]
        for pid in ids:
            self.ensure(self.plugin(pid=pid, mode="stubborn", port=free_port()))
        pgids = [e["pgid"] for e in server.running(self.store)]
        done = []
        t = time.monotonic()
        worker = threading.Thread(target=lambda: done.append(server.stop_many(self.store, ids, grace=1.5)))
        worker.start()
        time.sleep(0.4)
        t_list = time.monotonic()
        self.assertEqual(
            server.running(self.store), []
        )  # the records went first; the lock is free while they wait
        self.assertLess(time.monotonic() - t_list, 0.3)
        worker.join(10)
        self.assertLess(time.monotonic() - t, 2.6)  # grace and a little, not 3 x grace
        self.assertEqual(sorted(done[0]), ids)
        self.assertTrue(all(group_empty(g) for g in pgids))


if __name__ == "__main__":
    unittest.main()
