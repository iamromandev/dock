import os
import stat
import time

import pytest

import player


def fake_ffplay(tmp_path, body):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "ffplay"
    script.write_text("#!/bin/sh\n" + body)
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return bindir


@pytest.fixture
def ffplay(tmp_path, monkeypatch):
    """A fake ffplay that records its pid, session id and argv in `rec`, then sleeps."""
    rec = tmp_path / "rec"
    bindir = fake_ffplay(tmp_path, f'echo "$$ $@" >> {rec}\nexec sleep 30\n')
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(player, "START_WAIT", 0.4)
    monkeypatch.setattr(player, "STOP_WAIT", 0.5)
    yield rec
    player.stop()


def recorded(rec):
    deadline = time.time() + 3
    while time.time() < deadline and not (rec.exists() and rec.read_text().endswith("\n")):
        time.sleep(0.02)
    return [line.split(" ", 1) for line in rec.read_text().splitlines()]


def alive(pid):
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    return True


def test_start_runs_ffplay_with_the_url_as_one_argument(ffplay):
    player.start("http://radio.example/s?a=1&b=$(x);y")
    [(pid, args)] = recorded(ffplay)
    flags = "-nodisp -autoexit -nostdin -loglevel error -protocol_whitelist http,https,tcp,tls,crypto"
    assert args == f"{flags} http://radio.example/s?a=1&b=$(x);y"  # the url is the last argument
    assert player.state() == "http://radio.example/s?a=1&b=$(x);y"
    assert os.getsid(int(pid)) == int(pid)  # its own session (start_new_session)


def test_start_replaces_the_running_player(ffplay):
    player.start("http://a.example/1")
    player.start("http://b.example/2")
    [(first, _), (second, args)] = recorded(ffplay)
    for _ in range(50):
        if not alive(first):
            break
        time.sleep(0.05)
    assert not alive(first)
    assert alive(second)
    assert args.endswith("http://b.example/2")
    assert player.state() == "http://b.example/2"


def test_stop_reports_whether_something_was_playing(ffplay):
    assert player.stop() is False
    player.start("http://a.example/1")
    [(pid, _)] = recorded(ffplay)
    assert player.stop() is True
    assert not alive(pid)
    assert player.state() is None
    assert player.stop() is False


def test_stop_kills_a_player_that_ignores_sigterm(tmp_path, monkeypatch):
    rec = tmp_path / "rec"
    bindir = fake_ffplay(tmp_path, f"trap '' TERM\necho $$ >> {rec}\nwhile true; do sleep 0.1; done\n")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(player, "START_WAIT", 0.4)
    monkeypatch.setattr(player, "STOP_WAIT", 0.3)
    player.start("http://a.example/1")
    pid = int(rec.read_text().split()[0])
    assert player.stop() is True
    deadline = time.time() + 2
    while alive(pid) and time.time() < deadline:
        time.sleep(0.05)
    assert not alive(pid)


def test_state_is_none_once_the_player_exited(tmp_path, monkeypatch):
    bindir = fake_ffplay(tmp_path, "sleep 0.7\n")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(player, "START_WAIT", 0.3)
    player.start("http://a.example/1")
    assert player.state() == "http://a.example/1"
    time.sleep(0.8)
    assert player.state() is None
    assert player.stop() is False


def test_a_stream_that_will_not_open_raises(tmp_path, monkeypatch):
    bindir = fake_ffplay(tmp_path, "echo 'Connection refused' >&2\nexit 1\n")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(player, "START_WAIT", 1.5)
    t0 = time.time()
    with pytest.raises(player.StreamFailed, match="stream could not be opened"):
        player.start("http://a.example/1")
    assert time.time() - t0 < 1.4  # returns as soon as the child exits
    assert player.state() is None


def test_a_failed_start_still_stops_the_previous_player(ffplay, tmp_path, monkeypatch):
    player.start("http://a.example/1")
    [(pid, _)] = recorded(ffplay)
    (tmp_path / "x").mkdir()
    bindir = fake_ffplay(tmp_path / "x", "exit 1\n")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(player.StreamFailed):
        player.start("http://b.example/2")
    time.sleep(0.2)
    assert not alive(pid)


def test_missing_ffplay_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(player.NoPlayer, match="ffplay not found; install ffmpeg"):
        player.start("http://a.example/1")


def test_a_chatty_ffplay_is_not_killed_for_what_it_writes_to_stderr(tmp_path, monkeypatch):
    bindir = fake_ffplay(tmp_path, "head -c 1000000 /dev/zero | tr '\\0' x >&2\nexec sleep 30\n")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(player, "START_WAIT", 0.6)
    try:
        player.start("http://a.example/1")
        assert player.state() == "http://a.example/1"
    finally:
        player.stop()


def test_a_process_that_exits_just_after_the_start_wait_is_not_reported_as_playing(tmp_path, monkeypatch):
    bindir = fake_ffplay(tmp_path, "sleep 0.6\nexit 1\n")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(player, "START_WAIT", 0.3)
    monkeypatch.setattr(player, "GRACE", 1.5)
    with pytest.raises(player.StreamFailed):
        player.start("http://a.example/1")
    assert player.state() is None
