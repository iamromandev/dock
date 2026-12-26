"""The helper over real localhost HTTP: who gets an answer, what is refused, and what the helper gives away."""

import http.client
import json
import os
import re
import shutil
import signal
import socket
import threading
import time
import tomllib
from pathlib import Path

import pytest

import programs
import rig
import serve
from rig import BUILT_IN, DAY, NOW, packed, until

ID = "20261226-143205"
ROOT = Path(serve.__file__).parents[2]


@pytest.fixture
def start(data, fakes, clock):
    """Makes a helper that has only the fake programs."""
    def start(port=0, platform="darwin", free=10**12, programs=fakes.programs):
        return serve.make_server(port, data, programs, clock, platform, now=lambda: NOW, free=lambda folder: free)
    return start


@pytest.fixture
def helper(start, fakes):
    """Runs a helper; gives the server. None leaves a recorder behind."""
    running = []

    def helper(**options):
        s = start(**options)
        threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        running.append(s)
        return s

    yield helper
    for s in running:
        s.shutdown()
        s.server_close()
    assert fakes.alive() == []


@pytest.fixture
def server(helper):
    return helper()


@pytest.fixture
def ask(server):
    return lambda path, body: rig.post(server.server_port, server.token, path, body)


@pytest.fixture
def record(ask):
    """Starts a recording and waits until 3 s are recorded; gives its id."""
    def record() -> str:
        name = ask("/start", {"mic": BUILT_IN, "seconds": 3600})[1]["recording"]
        until(lambda: ask("/state", {"recording": name})[1]["seconds"] == 3)
        return name
    return record


def call(server, method, path, headers):
    c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
    try:
        c.request(method, path, headers=headers)
        r = c.getresponse()
        return r.status, json.loads(r.read())
    finally:
        c.close()


def test_health_needs_no_token_but_is_not_for_web_pages(server):
    assert call(server, "GET", "/health", {}) == (200, {"ok": True})
    for header in ({"Host": "evil.example"}, {"Origin": "https://evil.example"}):
        assert call(server, "GET", "/health", header)[0] == 403


@pytest.mark.parametrize(("change", "status"), [
    ({"X-Dock-Token": None}, 401),
    ({"X-Dock-Token": "0" * 64}, 401),
    ({"X-Dock-Token": "\xe9"}, 401),
    ({"Host": "evil.example:7871"}, 403),
    ({"Origin": "http://localhost:7871"}, 403),
], ids=["no token", "wrong token", "odd token", "foreign host", "browser origin"])
def test_a_request_that_is_not_from_the_plugin_is_refused(server, change, status):
    headers = {k: v for k, v in ({"X-Dock-Token": server.token} | change).items() if v is not None}
    for path in ("/kept", "/start", "/nothing"):
        for method in ("GET", "POST"):
            answered, answer = call(server, method, path, headers)
            assert (answered, answer.keys()) == (status, {"error"})


def test_the_container_with_the_token_gets_past_the_checks(server):
    headers = {"Host": "host.docker.internal:7871", "X-Dock-Token": server.token}
    assert call(server, "POST", "/nothing", headers)[0] == 404


def test_the_helper_listens_on_this_mac_only_and_answers_nobody_before_it_has_a_token(server, data):
    assert server.server_address[0] == "127.0.0.1"
    assert rig.mode(data / "token") == 0o600
    server.token = ""
    assert call(server, "POST", "/kept", {"X-Dock-Token": ""})[0] == 401


def test_a_new_helper_has_a_new_token_and_one_that_cannot_have_the_port_leaves_it_alone(server, start, helper, data):
    with pytest.raises(OSError, match="in use"):
        start(port=server.server_port)
    assert (data / "token").read_text() == server.token
    second = helper()
    assert call(second, "POST", "/kept", {"X-Dock-Token": server.token})[0] == 401


def test_a_request_that_makes_no_sense_is_refused(ask, fakes):
    wrong = [
        ("/ready", b""), ("/ready", b"[" * 4000), ("/ready", {}), ("/ready", {"seconds": 0}),
        ("/ready", {"seconds": 14401}), ("/ready", {"seconds": True}), ("/ready", {"seconds": "60"}),
        ("/ready", {"seconds": 60, "file": "/etc/x"}), ("/mics", {"all": True}), ("/start", {"mic": 1, "seconds": 60}),
        ("/start", {"mic": BUILT_IN}), ("/start", {"mic": BUILT_IN, "seconds": 14401}), ("/state", {"recording": None}),
    ]
    wrong += [(path, {"recording": name}) for path in ("/state", "/stop", "/leave", "/pack", "/forget")
              for name in ("../x", "-i", f"{ID}/../x", f"{ID}\n")]
    for path, body in wrong:
        status, answer = ask(path, body)
        assert (status, answer.keys()) == (400, {"error"}), (path, body[:20] if isinstance(body, bytes) else body)
    assert fakes.recordings() == []


def test_a_body_that_is_too_large_is_refused_before_it_is_read(server):
    headers = {"X-Dock-Token": server.token, "Content-Length": "4097"}  # announced, never sent
    assert call(server, "POST", "/start", headers)[0] == 413


def test_a_body_shorter_than_announced_is_refused(server, fakes):
    body = json.dumps({"mic": BUILT_IN, "seconds": 60}).encode()
    with socket.create_connection(("127.0.0.1", server.server_port), timeout=30) as s:
        s.sendall(b"POST /start HTTP/1.0\r\nHost: localhost\r\nX-Dock-Token: %s\r\nContent-Length: 999\r\n\r\n%s"
                  % (server.token.encode(), body))
        s.shutdown(socket.SHUT_WR)
        assert b" 400 " in s.makefile("rb").readline()
    assert fakes.recordings() == []


def test_a_recording_from_the_first_question_to_the_last(ask, record, data, fakes):
    ready = ask("/ready", {"seconds": 14400})[1]
    assert ([m["default"] for m in ready["mics"]], ready["kept"]) == ([False, True, False], [])
    assert fakes.recordings() == []
    name = record()
    assert ask("/state", {"recording": name}) == (200, {"seconds": 3, "ended": None})
    assert ask("/stop", {"recording": name}) == (200, packed(ID, 3, None))
    assert (data / "audio" / f"{ID}.m4a").stat().st_size
    assert ask("/forget", {"recording": name}) == (200, {})
    assert list((data / "audio").iterdir()) == []
    assert ask("/forget", {"recording": name})[0] == 410


def test_a_recording_that_was_left_is_kept_and_can_be_made_into_a_file(ask, record):
    name = record()
    assert ask("/leave", {"recording": name}) == (200, {"kept": True})
    kept = [{"recording": name, "started": "2026-12-26 14:32:05", "seconds": 3.0}]
    assert ask("/kept", {}) == (200, {"kept": kept, "busy": False})
    assert ask("/ready", {"seconds": 60})[1]["kept"] == kept
    assert ask("/pack", {"recording": name}) == (200, packed(ID, 3, "interrupted"))


def test_a_recording_that_is_being_saved_is_not_offered_as_kept(ask, record, clock):
    name = record()
    ask("/stop", {"recording": name})
    for path, body in (("/kept", {}), ("/ready", {"seconds": 60})):
        assert ask(path, body)[1]["kept"] == [], path
    clock.now += 10.1  # its client asks no more
    for path, body in (("/kept", {}), ("/ready", {"seconds": 60})):
        assert [k["recording"] for k in ask(path, body)[1]["kept"]] == [name], path


def test_the_helper_measures_time_with_a_clock_that_goes_on_while_the_mac_sleeps(monkeypatch, data):
    clocks = []

    def make(*args, clock, **options):
        clocks.append(clock)
        raise OSError("enough")

    monkeypatch.setattr(serve, "make_server", make)
    monkeypatch.setattr("sys.argv", ["serve.py", "--data-dir", str(data)])
    with pytest.raises(SystemExit):
        serve.main()
    monkeypatch.setattr(time, "clock_gettime", lambda which: ("clock", which))
    assert clocks[0]() == ("clock", time.CLOCK_MONOTONIC)  # time.monotonic and CLOCK_UPTIME_RAW stop


def test_while_one_records_another_is_refused_and_the_microphones_can_be_listed(ask, record):
    name = record()
    for path, body in (("/ready", {"seconds": 60}), ("/start", {"mic": BUILT_IN, "seconds": 60}),
                       ("/pack", {"recording": name}), ("/forget", {"recording": name})):
        status, answer = ask(path, body)
        assert (status, "2026-12-26 14:32:05" in answer["error"]) == (409, True), path
    assert len(ask("/mics", {})[1]["mics"]) == 3
    assert ask("/kept", {}) == (200, {"kept": [], "busy": True})
    assert ask("/state", {"recording": name})[1]["ended"] is None


@pytest.mark.parametrize(("options", "status", "message"), [
    ({"platform": "linux"}, 501, "only on a Mac"),
    ({"programs": programs.Programs(path="")}, 501, "brew install ffmpeg"),
    ({"free": 10**8}, 507, "free space"),
], ids=["not a Mac", "no ffmpeg", "little room"])
def test_what_makes_a_recording_impossible_is_said_before_it_starts(helper, fakes, monkeypatch, options, status, message):
    monkeypatch.setattr(programs, "PLACES", ())
    server = helper(**options)
    for path, body in (("/ready", {"seconds": 60}), ("/start", {"mic": BUILT_IN, "seconds": 60})):
        answered, answer = rig.post(server.server_port, server.token, path, body)
        assert (answered, message in answer["error"]) == (status, True), path
    assert fakes.recordings() == []


def test_every_command_deletes_audio_older_than_seven_days(ask, data):
    folder = data / "audio"
    folder.mkdir()
    for path, body in (("/ready", {"seconds": 60}), ("/mics", {}), ("/kept", {})):
        for name, age in (("20261218-100000", 8), ("20261220-100000", 6)):
            file = folder / f"{name}.part.m4a"
            file.write_bytes(b"x")
            os.utime(file, (NOW - age * DAY, NOW - age * DAY))
        assert ask(path, body)[0] == 200
        assert [p.name for p in folder.iterdir()] == ["20261220-100000.part.m4a"], path


def test_a_start_whose_caller_went_away_does_not_open_the_microphone(server, fakes, monkeypatch):
    listing, go = threading.Event(), threading.Event()
    connected = serve.mics.connected

    def slow(programs):
        listing.set()
        assert go.wait(20)
        return connected(programs)

    monkeypatch.setattr(serve.mics, "connected", slow)
    c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
    c.request("POST", "/start", json.dumps({"mic": BUILT_IN, "seconds": 60}), {"X-Dock-Token": server.token})
    assert listing.wait(20)
    c.close()
    go.set()
    with server.recorder._starting:  # the start is over
        assert server.recorder.busy() is None
        assert fakes.recordings() == []


def test_the_log_and_the_errors_name_no_file_and_no_microphone(server, ask, record, fakes, data, monkeypatch, capfd):
    fakes.plan(code=1)  # ffmpeg says the name of the microphone as it fails
    name = record()
    until(lambda: server.recorder.busy() is None)
    fakes.plan(repack=1)
    answers = [ask("/stop", {"recording": name}), ask("/start", {"mic": "gone", "seconds": 60})]

    def broken(*args):
        raise OSError(f"{data} {BUILT_IN}")

    monkeypatch.setattr(server.store, "pack", broken)
    answers.append(ask("/stop", {"recording": name}))
    try:
        broken()
    except OSError:
        server.handle_error(None, None)  # what http.server calls for an error outside a route
    assert [a[0] for a in answers] == [500, 410, 500]
    out, err = capfd.readouterr()
    assert (out, err) == ("", "dock record helper: OSError in a request\n" * 2)
    assert not re.search(r"\.m4a|/|Mic\b|BuiltIn|desk", " ".join(a[1]["error"] for a in answers))


@pytest.mark.parametrize("sign", [signal.SIGTERM, signal.SIGHUP])
def test_a_helper_that_is_told_to_stop_ends_the_recording_and_keeps_it(data, fakes, sign):
    with rig.Helper(data, "tone.py", fakes.folder) as helper:
        name = helper.ask("/start", {"mic": BUILT_IN, "seconds": 60})[1]["recording"]
        until(lambda: helper.ask("/state", {"recording": name})[1]["seconds"] == 3)
        assert len(fakes.alive()) >= 1
        assert (helper.end(sign), helper.process.returncode) == ("", 0)
        assert fakes.alive() == []
    assert (data / "audio" / f"{name}.part.m4a").stat().st_size


def test_the_helper_as_dock_installs_it_finds_its_own_data_folder(tmp_path, fakes):
    manifest = tomllib.loads((ROOT / "plugin.toml").read_text())
    root = tmp_path / "home/plugin" / manifest["id"] / manifest["version"]
    shutil.copytree(ROOT / "server/src", root / "server/src", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(ROOT / "plugin.toml", root)
    data = tmp_path / "home/data" / manifest["id"]
    with rig.Helper(data, root / "server/src/serve.py", fakes.folder, installed=True) as helper:
        assert len(helper.ask("/mics", {})[1]["mics"]) == 3  # from the fake ffmpeg; nothing is recorded here
        assert (helper.token in helper.first, helper.end()) == (False, "")
