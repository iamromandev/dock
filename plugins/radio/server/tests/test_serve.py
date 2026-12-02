import http.client
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

import player
import serve
import store

HOST = "host.docker.internal:7864"
ST = {"name": "Jazz FM", "url": "http://radio.example/jazz", "country": "France", "tags": "jazz,soul", "bitrate": 128}
SERVE_PY = Path(serve.__file__).resolve()
ROUTE_LIST = [("GET", "/health"), ("GET", "/now"), ("POST", "/play"), ("PUT", "/last"), ("DELETE", "/favorites")]


class Fakes:
    """What the server's collaborators were asked to do; `playing` is the fake player's state."""

    def __init__(self):
        self.checked, self.started, self.titled = [], [], []
        self.playing = None
        self.start_error = None
        self.title = "Artist - Song"
        self.gate = threading.Event()  # urls starting with "http://slow" wait for it in the fake check
        self.waiting = 0


@pytest.fixture
def fakes(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    store.set_last([])
    f = Fakes()

    def check(url):
        f.checked.append(url)
        if url.startswith("http://slow"):
            f.waiting += 1
            f.gate.wait(5)
        if "private" in url:
            raise ValueError("host is not a public address")
        return url.replace("/jazz", "/final") if url.endswith("/jazz") else url

    def start(url):
        if f.start_error:
            raise f.start_error
        f.started.append(url)
        f.playing = url

    def stop():
        was, f.playing = f.playing is not None, None
        return was

    def title(url):
        f.titled.append(url)
        return f.title

    monkeypatch.setattr(serve.urls, "check", check)
    monkeypatch.setattr(serve.player, "start", start)
    monkeypatch.setattr(serve.player, "stop", stop)
    monkeypatch.setattr(serve.player, "state", lambda: f.playing)
    monkeypatch.setattr(serve.meta, "title", title)
    monkeypatch.setattr(serve, "_station", None)
    monkeypatch.setattr(serve, "_final", None)
    monkeypatch.setattr(serve, "_cache", None)
    yield f
    f.gate.set()


@pytest.fixture
def server(fakes):
    httpd = serve.make_server("127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def call(httpd, method, path, body=None, headers_over=None):
    conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
    if isinstance(body, dict | list):
        body = json.dumps(body)
    headers = {"Host": HOST}
    if body is not None:
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=body, headers={**headers, **(headers_over or {})})
    resp = conn.getresponse()
    return resp.status, json.loads(resp.read())


def raw(httpd, head, body=b""):
    """Send raw bytes and read until the server closes; returns the status code."""
    sock = socket.create_connection(("127.0.0.1", httpd.server_address[1]), timeout=5)
    sock.sendall(head + b"\r\n" + body)
    data = b""
    while chunk := sock.recv(4096):
        data += chunk
    sock.close()
    return int(data.split()[1])


def test_health(server):
    assert call(server, "GET", "/health") == (200, {"ok": True})


def test_play_checks_the_url_then_plays_the_final_url(server, fakes):
    status, out = call(server, "POST", "/play", {"station": ST})
    assert (status, out) == (200, {"playing": ST})
    assert fakes.checked == [ST["url"]]
    assert fakes.started == ["http://radio.example/final"]


def test_play_cleans_text_fields_and_defaults_the_optional_ones(server):
    dirty = {"name": " Jazz\x1b[31m  FM\n", "url": ST["url"], "tags": "a\x00b"}
    status, out = call(server, "POST", "/play", {"station": dirty})
    assert status == 200
    assert out["playing"] == {"name": "Jazz FM", "url": ST["url"], "country": "", "tags": "ab", "bitrate": 0}


BAD_STATIONS = [
    "x",
    {},
    {"name": "x"},
    {"url": ST["url"]},
    {**ST, "name": 5},
    {**ST, "name": " \x1b[0m "},
    {**ST, "url": 5},
    {**ST, "url": "http://a.example/x y"},
    {**ST, "url": "http://a.example/\nx"},
    {**ST, "country": None},
    {**ST, "tags": ["a"]},
    {**ST, "bitrate": "128"},
    {**ST, "bitrate": True},
    {**ST, "bitrate": -1},
]


def test_play_rejects_invalid_stations_without_touching_the_player(server, fakes):
    for station in BAD_STATIONS:
        assert call(server, "POST", "/play", {"station": station})[0] == 400, station
    assert fakes.checked == [] and fakes.started == []


def test_play_with_a_bad_url_is_400_with_the_reason(server, fakes):
    status, out = call(server, "POST", "/play", {"station": {**ST, "url": "http://private.example/x"}})
    assert (status, out) == (400, {"error": "host is not a public address"})
    assert fakes.started == []


def test_play_without_a_player_is_500_with_its_message(server, fakes):
    fakes.start_error = player.NoPlayer("no player: install it")
    assert call(server, "POST", "/play", {"station": ST}) == (500, {"error": "no player: install it"})


def test_play_of_a_dead_stream_is_502(server, fakes):
    fakes.start_error = player.StreamFailed("it died")
    assert call(server, "POST", "/play", {"station": ST}) == (502, {"error": "it died"})
    assert call(server, "GET", "/now") == (200, {"station": None, "title": None})


def test_an_unexpected_error_is_a_500_with_the_type_and_a_cut_message(server, fakes, capsys):
    fakes.start_error = OSError("x" * 1000)
    status, out = call(server, "POST", "/play", {"station": ST})
    assert status == 500
    assert out["error"].startswith("OSError: xxx") and len(out["error"]) <= 500
    assert "Traceback" in capsys.readouterr().err
    assert call(server, "GET", "/health")[0] == 200  # the server carries on


def test_stop_reports_whether_something_was_playing(server):
    assert call(server, "POST", "/stop", {}) == (200, {"stopped": False})
    call(server, "POST", "/play", {"station": ST})
    assert call(server, "POST", "/stop", {}) == (200, {"stopped": True})
    assert call(server, "GET", "/now") == (200, {"station": None, "title": None})


def test_stop_needs_no_body_but_a_json_content_type(server):
    assert call(server, "POST", "/stop", None, {"Content-Type": "application/json", "Content-Length": "0"})[0] == 200
    assert call(server, "POST", "/stop", None, {"Content-Type": "text/plain"})[0] == 415


def test_stop_accepts_a_missing_content_length_but_other_routes_do_not(server):
    head = b"POST /stop HTTP/1.1\r\nHost: " + HOST.encode() + b"\r\nContent-Type: application/json\r\n"
    assert raw(server, head) == 200
    assert raw(server, head.replace(b"/stop", b"/play")) == 400


def test_now_is_idle_when_nothing_plays(server, fakes):
    assert call(server, "GET", "/now") == (200, {"station": None, "title": None})
    assert fakes.titled == []


def test_now_gives_the_original_station_and_the_title_of_the_final_url(server, fakes):
    call(server, "POST", "/play", {"station": ST})
    assert call(server, "GET", "/now") == (200, {"station": ST, "title": "Artist - Song"})
    assert fakes.titled == ["http://radio.example/final"]  # what ffplay plays, vetted, not the station's own url


def test_now_asks_for_the_title_once_per_five_seconds(server, fakes):
    call(server, "POST", "/play", {"station": ST})
    fakes.title = "First"
    assert call(server, "GET", "/now")[1]["title"] == "First"
    fakes.title = "Second"
    assert call(server, "GET", "/now")[1]["title"] == "First"
    assert len(fakes.titled) == 1


def test_now_asks_again_after_the_cache_expired(server, fakes, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(serve.time, "monotonic", lambda: clock[0])
    call(server, "POST", "/play", {"station": ST})
    call(server, "GET", "/now")
    clock[0] += serve.TITLE_TTL + 0.1
    call(server, "GET", "/now")
    assert len(fakes.titled) == 2


def test_play_and_now_answer_503_when_two_lookups_are_already_running(server, fakes):
    call(server, "POST", "/play", {"station": ST})
    slow = {"station": {**ST, "url": "http://slow.example/x"}}
    threads = [threading.Thread(target=call, args=(server, "POST", "/play", slow)) for _ in range(2)]
    for t in threads:
        t.start()
    for _ in range(100):
        if fakes.waiting == 2:
            break
        time.sleep(0.05)
    assert fakes.waiting == 2
    assert call(server, "POST", "/play", {"station": ST})[0] == 503
    fakes.playing = "http://radio.example/final"  # the two slow plays are still checking, ffplay still plays
    assert call(server, "GET", "/now")[0] == 503
    fakes.gate.set()
    for t in threads:
        t.join(5)
    assert call(server, "POST", "/play", {"station": ST})[0] == 200  # the slots were released


def test_now_forgets_a_player_that_exited(server, fakes):
    call(server, "POST", "/play", {"station": ST})
    fakes.playing = None  # ffplay ended (the stream dropped)
    assert call(server, "GET", "/now") == (200, {"station": None, "title": None})
    assert fakes.titled == []


def test_last_search_roundtrip_and_limit(server):
    assert call(server, "GET", "/last") == (200, {"stations": []})
    assert call(server, "PUT", "/last", {"stations": [ST, {**ST, "name": "B"}]}) == (200, {"stations": 2})
    assert call(server, "GET", "/last")[1]["stations"][1]["name"] == "B"
    assert call(server, "PUT", "/last", {"stations": [ST] * 21})[0] == 400
    assert call(server, "PUT", "/last", {"stations": [ST, 5]})[0] == 400
    assert call(server, "PUT", "/last", {"stations": "x"})[0] == 400
    assert len(call(server, "GET", "/last")[1]["stations"]) == 2  # failures changed nothing


def test_favorites_add_list_duplicate_remove(server):
    assert call(server, "GET", "/favorites") == (200, {"favorites": []})
    assert call(server, "POST", "/favorites", {"name": "Mine", "station": ST})[0] == 200
    assert call(server, "GET", "/favorites") == (200, {"favorites": [{"name": "Mine", "station": ST}]})
    assert call(server, "POST", "/favorites", {"name": "Mine", "station": ST})[0] == 409
    assert call(server, "DELETE", "/favorites", {"name": "Mine"}) == (200, {"removed": "Mine"})
    assert call(server, "DELETE", "/favorites", {"name": "Mine"})[0] == 404
    assert call(server, "GET", "/favorites") == (200, {"favorites": []})


def test_favorites_over_200_is_400(server):
    for i in range(200):
        store.add(f"s{i}", ST)
    assert call(server, "POST", "/favorites", {"name": "extra", "station": ST})[0] == 400


BAD_FIELDS = [
    ("POST", "/favorites", {"name": 5, "station": ST}),
    ("POST", "/favorites", {"name": " ", "station": ST}),
    ("POST", "/favorites", {"name": "x"}),
    ("POST", "/favorites", {"name": "x", "station": {"name": "x"}}),
    ("DELETE", "/favorites", {}),
    ("DELETE", "/favorites", {"name": 5}),
    ("POST", "/play", {}),
    ("POST", "/play", []),
    ("PUT", "/last", {}),
]


def test_bad_fields_are_400(server):
    for method, path, body in BAD_FIELDS:
        assert call(server, method, path, body)[0] == 400, (method, path, body)


def test_bad_json_is_400(server):
    assert call(server, "POST", "/play", "{not json")[0] == 400


def test_foreign_host_is_403_on_every_route(server, fakes):
    for method, path in ROUTE_LIST:
        body = "{}" if method != "GET" else None
        assert call(server, method, path, body, {"Host": "evil.example"})[0] == 403, (method, path)
    assert fakes.started == []


def test_host_allow_list_accepts_the_three_names_with_or_without_port(server):
    for host in ("127.0.0.1", "127.0.0.1:7864", "localhost:1", "host.docker.internal"):
        assert call(server, "GET", "/health", None, {"Host": host})[0] == 200
    assert call(server, "GET", "/health", None, {"Host": "localhost.evil.example"})[0] == 403


def test_wrong_content_type_is_415(server, fakes):
    assert call(server, "POST", "/play", json.dumps({"station": ST}), {"Content-Type": "text/plain"})[0] == 415
    assert call(server, "POST", "/play", json.dumps({"station": ST}), {"Content-Type": "application/json; charset=utf-8"})[0] == 200


def test_missing_content_type_is_415(server):
    head = b"POST /play HTTP/1.1\r\nHost: " + HOST.encode() + b"\r\nContent-Length: 2\r\n"
    assert raw(server, head, b"{}") == 415


def test_content_length_is_checked_before_reading(server):
    for length, status in [(b"65537", 413), (b"abc", 400), (b"-5", 400), (b"1_0", 400), (b"+5", 400), (b"", 400)]:
        head = b"POST /play HTTP/1.1\r\nHost: " + HOST.encode() + b"\r\nContent-Type: application/json\r\n"
        if length:
            head += b"Content-Length: " + length + b"\r\n"
        assert raw(server, head) == status, length


def test_a_body_of_exactly_the_limit_is_read(server):
    pad = " " * (65536 - len(b'{"station": null}'))
    assert call(server, "POST", "/play", '{"station": null}' + pad)[0] == 400  # read in full, then invalid


def test_other_methods_and_wrong_methods_are_405_and_unknown_paths_404(server):
    assert call(server, "PATCH", "/health")[0] == 405
    assert call(server, "OPTIONS", "/play")[0] == 405
    assert call(server, "GET", "/play")[0] == 405
    assert call(server, "POST", "/health", {})[0] == 405
    assert call(server, "GET", "/nope")[0] == 404
    assert call(server, "POST", "/nope", {})[0] == 404
    head = b"HEAD /health HTTP/1.1\r\nHost: " + HOST.encode() + b"\r\n"
    assert raw(server, head) == 405


def test_a_stalled_client_is_disconnected_after_the_read_timeout(server, monkeypatch):
    monkeypatch.setattr(serve.Handler, "timeout", 0.5)
    for partial in (b"POST /play HTT", b"POST /play HTTP/1.1\r\nHost: " + HOST.encode() + b"\r\n"
                    b"Content-Type: application/json\r\nContent-Length: 50\r\n\r\n{"):
        sock = socket.create_connection(("127.0.0.1", server.server_address[1]), timeout=3)
        sock.sendall(partial)
        t0 = time.monotonic()
        data = b""
        while chunk := sock.recv(4096):  # recv timing out would raise: the server must close first
            data += chunk
        sock.close()
        assert time.monotonic() - t0 < 2.5
        assert b"200" not in data


def test_play_to_stop_with_the_real_player_and_a_fake_ffplay(tmp_path, monkeypatch):
    rec = tmp_path / "rec"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "ffplay"
    script.write_text(f'#!/bin/sh\necho "$$ $@" >> {rec}\nexec sleep 30\n')
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(serve.urls, "check", lambda url: url)
    monkeypatch.setattr(serve.meta, "title", lambda url: None)
    monkeypatch.setattr(player, "START_WAIT", 0.4)
    monkeypatch.setattr(serve, "_station", None)
    monkeypatch.setattr(serve, "_final", None)
    monkeypatch.setattr(serve, "_cache", None)
    httpd = serve.make_server("127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        assert call(httpd, "POST", "/play", {"station": ST}) == (200, {"playing": ST})
        assert call(httpd, "GET", "/now") == (200, {"station": ST, "title": None})
        time.sleep(0.2)  # the script writes its record just after it starts
        assert rec.read_text().split(" ", 1)[1].strip().endswith("http://radio.example/jazz")
        assert call(httpd, "POST", "/stop", {}) == (200, {"stopped": True})
    finally:
        player.stop()
        httpd.shutdown()
        httpd.server_close()


def test_on_signal_stops_the_player_and_exits(fakes):
    fakes.playing = "http://x"
    with pytest.raises(SystemExit):
        serve.on_signal(signal.SIGTERM, None)
    assert fakes.playing is None


@pytest.mark.parametrize("name", ["DOCK_RADIO_PORT", "DOCK_SERVER_PORT"])
def test_the_script_serves_on_the_port_from_the_environment_and_exits_on_sigterm(tmp_path, name):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, name: str(port), "HOME": str(tmp_path)}
    proc = subprocess.Popen([sys.executable, str(SERVE_PY)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        for _ in range(100):
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
                conn.request("GET", "/health", headers={"Host": "127.0.0.1"})
                assert json.loads(conn.getresponse().read()) == {"ok": True}
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("server did not start")
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(5) == 0
    finally:
        proc.kill()
        if proc.stderr:
            proc.stderr.close()
