"""The helper over real localhost HTTP: who gets an answer, and what the helper gives away."""

import http.client
import json
import os
import select
import shutil
import socket
import subprocess
import sys
import threading
import tomllib
from pathlib import Path

import pytest

import guard
import serve
from rig import Clock, fill, script

SERVE = Path(serve.__file__)


@pytest.fixture
def folder(tmp_path):
    return tmp_path / "data"


@pytest.fixture
def start(folder, home, tools):
    """Makes a helper that can only reach the fake home and the fake programs."""
    def start(port=0):
        return serve.make_server(port, folder, home, serve.Programs(tools.trash, tools.lsof, tools.ps, tools.mount),
                                 clock=Clock(), platform=("darwin", "15.0"))
    return start


@pytest.fixture
def server(start):
    s = start()
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


@pytest.fixture
def token(server, folder):
    return (folder / "token").read_text()


def call(server, method, path, headers=None, body=None):
    c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=60)
    try:
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        return r.status, r.read()
    finally:
        c.close()


@pytest.fixture
def ask(server, token):
    """POSTs an object as the container does; gives the status and the answer."""
    def ask(path, body):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        status, answer = call(server, "POST", path, {"X-Dock-Token": token}, data)
        return status, json.loads(answer)
    return ask


@pytest.fixture
def scan(server, ask):
    def scan(*categories):
        scan_id = ask("/scan", {"categories": categories})[1]["scan"]
        server.scans.join(30)
        status, found = ask("/scan/poll", {"scan": scan_id})
        assert (status, found["done"]) == (200, True)
        return found["items"]
    return scan


def test_health_needs_no_token_and_holds_only_the_status(server):
    status, data = call(server, "GET", "/health")
    assert (status, json.loads(data)) == (200, {"ok": True})


@pytest.mark.parametrize(("change", "status"), [
    ({"X-Dock-Token": None}, 401),
    ({"X-Dock-Token": "0" * 64}, 401),
    ({"X-Dock-Token": "\xe9"}, 401),
    ({"Host": "evil.example:7870"}, 403),
    ({"Host": ""}, 403),
    ({"Origin": "http://localhost:7870"}, 403),
], ids=["no token", "wrong token", "odd token", "foreign host", "no host", "browser origin"])
def test_a_request_that_is_not_from_the_plugin_is_refused(server, token, change, status):
    headers = {k: v for k, v in ({"X-Dock-Token": token} | change).items() if v is not None}
    for method in ("GET", "POST", "PUT", "DELETE"):
        assert call(server, method, "/scan", headers)[0] == status, method


@pytest.mark.parametrize("header", [{"Host": "evil.example"}, {"Origin": "https://evil.example"}])
def test_health_is_not_for_web_pages(server, header):
    assert call(server, "GET", "/health", header)[0] == 403


def test_the_container_with_the_token_gets_past_the_checks(server, token):
    headers = {"Host": "host.docker.internal:7870", "X-Dock-Token": token}
    assert call(server, "POST", "/nothing", headers)[0] == 404


def test_a_refusal_does_not_wait_for_the_body(server):
    c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    try:
        c.putrequest("POST", "/scan")
        c.putheader("Content-Length", "1000")  # announced, never sent
        c.endheaders()
        assert c.getresponse().status == 401
    finally:
        c.close()


def test_a_second_helper_that_cannot_have_the_port_leaves_the_token_alone(server, start, folder, token):
    with pytest.raises(OSError, match="in use"):
        start(server.server_port)
    assert (folder / "token").read_text() == token


@pytest.mark.parametrize("installed", [True, False], ids=["installed", "started by hand"])
def test_the_helper_as_dock_starts_it(home, tmp_path, installed):
    """The real program with the real lsof, ps and mount on a fake home. It is never asked to use the Trash."""
    cache, dock = fill(home / ".cache/uv", 10), home / "work/dock"
    env = {"PATH": os.environ["PATH"], "DOCK_SERVER_PORT": "0", "HOME": str(home)}
    manifest = tomllib.loads((SERVE.parents[2] / "plugin.toml").read_text())
    root = dock / "plugin" / manifest["id"] / manifest["version"]
    kept = [fill(home / ".dock"), dock]
    if installed:
        shutil.copytree(SERVE.parent, root / "server/src", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(SERVE.parents[2] / "plugin.toml", root)
        folder, command = dock / "data" / manifest["id"], [str(root / "server/src/serve.py")]
    else:
        fill(dock)
        kept.append(home / "second")
        folder = home / "second/data" / manifest["id"]
        command = [str(SERVE), "--data-dir", str(folder)]
        env["DOCK_HOME"] = str(dock)
    p = subprocess.Popen([sys.executable, *command], env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    watchdog = threading.Timer(60, p.kill)  # a hung helper fails the test instead of stalling it
    watchdog.start()
    try:
        assert p.stdout
        first = p.stdout.readline()
        token = (folder / "token").read_text()

        def ask(path, body):
            c = http.client.HTTPConnection("127.0.0.1", int(first.rsplit(":", 1)[1]), timeout=60)
            c.request("POST", path, json.dumps(body), {"X-Dock-Token": token})
            r = c.getresponse()
            return r.status, json.loads(r.read())

        for place in kept:
            status, answer = ask("/scan", {"large": {"folders": [str(place)], "min_mb": 1, "days": 1}})
            assert (status, "belongs to macOS or dock" in answer["error"]) == (400, True), place
        scan_id = ask("/scan", {"categories": ["dev"]})[1]["scan"]
        while not (found := ask("/scan/poll", {"scan": scan_id})[1])["done"]:
            pass
        assert [(i["path"], i["state"]) for i in found["items"]] == [(str(cache), "selected")]
        assert ask("/remove", {"item": found["items"][0]["id"], "mode": "delete"})[1]["result"] == "deleted"
        args = subprocess.run(["ps", "-ww", "-o", "args=", "-p", str(p.pid)], capture_output=True, text=True).stdout
    finally:
        watchdog.cancel()
        p.terminate()
        rest = p.communicate(timeout=10)[0]
    assert not cache.exists()
    assert "serve.py" in args
    assert token not in args + first + rest
    assert (str(cache) in rest, rest) == (False, "")


def test_a_scan_over_http(home, ask, scan):
    path = fill(home / ".cache/uv", 10)
    (item,) = scan("dev", "brew")
    assert item.keys() == {"id", "category", "name", "path", "size", "state", "reason"}
    assert (item["path"], item["state"], item["reason"]) == (str(path), "selected", None)
    assert ask("/scan", {"categories": ["/etc"]})[0] == 400
    assert ask("/scan/poll", {"scan": "nothing"})[0] == 410


def test_a_request_that_is_not_understood_is_refused(ask):
    for path, body in (("/scan", b""), ("/scan", b"[" * 60_000), ("/scan", {"categories": ["dev"], "folder": "/etc"}),
                       ("/scan/poll", {"scan": ["x"]})):
        status, answer = ask(path, body)
        assert (status, answer.keys()) == (400, {"error"}), body[:20] if isinstance(body, bytes) else body


def test_a_request_that_is_too_large_is_refused_before_it_is_read(server, token):
    headers = {"X-Dock-Token": token, "Content-Length": "65537"}  # announced, never sent
    assert call(server, "POST", "/scan", headers)[0] == 413


def test_a_scanned_item_is_moved_to_the_trash_or_deleted_once(home, tools, ask, scan):
    uv, brew = fill(home / ".cache/uv", 90_000), fill(home / "Library/Caches/Homebrew", 10)
    first, second = scan("dev", "brew")
    assert ask("/remove", {"item": first["id"], "mode": "erase"})[0] == 400  # and the id still works
    moved = ask("/remove", {"item": first["id"], "mode": "trash"})
    assert moved == (200, {"result": "moved", "reason": None, "bytes": first["size"]})
    assert ask("/remove", {"item": second["id"], "mode": "delete"})[1]["result"] == "deleted"
    assert ask("/remove", {"item": first["id"], "mode": "trash"})[0] == 410
    assert not uv.exists()
    assert not brew.exists()
    assert [p.name for p in tools.trashed.iterdir()] == ["uv"]


def test_an_item_is_not_removed_by_path_or_when_it_came_into_use(home, tools, ask, scan):
    path = fill(home / ".cache/uv", 10)
    (item,) = scan("dev")
    assert ask("/remove", {"path": str(path), "mode": "delete"})[0] == 400
    assert ask("/remove", {"item": str(path), "mode": "delete"})[0] == 410
    tools.open(path / "f0")
    answer = ask("/remove", {"item": item["id"], "mode": "delete"})
    assert answer == (200, {"result": "skipped", "reason": "in use by uv", "bytes": 0})
    assert (path / "f0").exists()


def test_one_item_is_removed_at_a_time(server, home, ask, scan):
    path = fill(home / ".cache/uv", 10)
    (item,) = scan("dev")
    with server.removing:
        assert ask("/remove", {"item": item["id"], "mode": "delete"})[0] == 409
    assert path.exists()
    assert ask("/remove", {"item": item["id"], "mode": "delete"})[0] == 200  # the refusal did not use up the id


def test_the_log_names_no_file_and_no_token(server, home, tools, token, ask, scan, capfd):
    fill(home / ".cache/uv", 10)
    first, second = scan("dev")[0], scan("dev")[0]
    Path(tools.trash).write_text("#!/bin/sh\necho \"cannot move $2\" >&2; exit 1\n")
    failed = ask("/remove", {"item": first["id"], "mode": "trash"})
    assert failed == (200, {"result": "failed", "reason": f"cannot move {second['path']}", "bytes": 0})

    def broken(apps):
        raise RuntimeError(f"{second['path']} {token}")

    server.scans.snapshot = broken
    assert ask("/remove", {"item": second["id"], "mode": "trash"})[0] == 500
    assert (home / ".cache/uv/f0").exists()
    try:
        raise OSError(second["path"])
    except OSError:
        server.handle_error(None, None)  # what http.server calls for an error outside a route
    out, err = capfd.readouterr()
    assert (out, err) == ("", "dock mac helper: RuntimeError in a request\ndock mac helper: OSError in a request\n")


def test_the_helper_listens_on_this_mac_only_and_answers_nobody_before_it_has_a_token(server):
    assert server.server_address[0] == "127.0.0.1"
    server.token = ""
    assert call(server, "POST", "/scan", {"X-Dock-Token": ""})[0] == 401


def test_a_body_shorter_than_announced_is_refused(server, token):
    body = b'{"categories": ["dev"]}'
    with socket.create_connection(("127.0.0.1", server.server_port), timeout=30) as s:
        s.sendall(b"POST /scan HTTP/1.0\r\nHost: localhost\r\nX-Dock-Token: %s\r\nContent-Length: 99\r\n\r\n%s"
                  % (token.encode(), body))
        s.shutdown(socket.SHUT_WR)
        assert b" 400 " in s.makefile("rb").readline()


def test_an_item_is_kept_when_the_one_who_asked_is_gone(server, home, tools, tmp_path, token, scan):
    path = fill(home / ".cache/uv", 10)
    (item,) = scan("dev")
    entered, go = tmp_path / "entered", tmp_path / "go"
    for pipe in (entered, go):
        os.mkfifo(pipe)
    waiting, release = (os.open(pipe, os.O_RDWR | os.O_NONBLOCK) for pipe in (entered, go))
    # Now lsof says that it runs, and answers only when it is told to.
    script(Path(tools.lsof), f"echo > '{entered}'; read x < '{go}'; printf 'p%s\\ncpython\\nfcwd\\nn/\\n' $PPID")
    c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
    c.request("POST", "/remove", json.dumps({"item": item["id"], "mode": "trash"}), {"X-Dock-Token": token})
    assert select.select([waiting], [], [], 30)[0]
    c.close()
    os.write(release, b"\n")
    assert server.removing.acquire(timeout=30)  # the helper is done with the request
    assert (path / "f0").exists()
    for fd in (waiting, release):
        os.close(fd)


def test_a_large_file_over_http_can_only_go_to_the_trash(home, tools, server, ask):
    path = home / "Movies/big"
    fill(path.parent)
    path.write_bytes(b"x" * 1_000_000)
    large = {"folders": [str(path.parent)], "min_mb": 1, "days": 9}
    for change in ({"min_mb": 0}, {"days": True}, {"days": "9"}, {"min_mb": 10**30}, {"folders": []}, {"folders": "/x"},
                   {"folders": [1]}, {"extra": 1}, {"folders": [str(home)]}):
        assert ask("/scan", {"large": large | change})[0] == 400, change
    assert ask("/scan", {"large": large, "categories": ["dev"]})[0] == 400
    assert ask("/scan", {"large": []})[0] == 400
    scan_id = ask("/scan", {"large": large})[1]["scan"]
    server.scans.join(30)
    (item,) = ask("/scan/poll", {"scan": scan_id})[1]["items"]
    status, answer = ask("/remove", {"item": item["id"], "mode": "delete"})
    assert (status, answer["error"]) == (400, "a large file can only be moved to the Trash")
    assert path.exists()
    assert ask("/remove", {"item": item["id"], "mode": "trash"})[1]["result"] == "moved"  # the id still worked
    assert (tools.trashed / "big").exists()


def test_delete_takes_only_what_the_scan_saw(home, ask, scan, monkeypatch):
    path = fill(home / ".cache/uv", 10)
    (item,) = scan("dev")
    path.rename(home / "old")
    fill(path, 10)
    monkeypatch.setattr(guard, "check", lambda *args: None)  # as if the swap came right after the check
    answer = ask("/remove", {"item": item["id"], "mode": "delete"})[1]
    assert (answer["result"], answer["reason"]) == ("failed", "changed since the scan")
    assert (path / "f0").exists()
