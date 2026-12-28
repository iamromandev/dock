"""`install`, `approve` and `remove` over the socket: who may ask, what is refused and what the answer tells."""

from __future__ import annotations

import errno
import json
import logging
import shutil
import socket
import tempfile
import threading
from pathlib import Path

import dockenv
import pytest
import serverkit
from changes.test_list import SERVER, caps, catalog_home, listed, offer, source
from hostkit import catalog, manage
from hostkit import server as programs
from hostkit import store as store_mod
from hostkit.store import Store
from serverkit import TOKEN, Client

# no image of the user has this id: an update drops the images of the versions it replaces
NAME, PID = "changeprobe", "dev.dock.changeprobe"
CAPS = caps('["network"]', '["DOCK_A"]')
GRANTS = ["perm:network", "env:DOCK_A"]
PROGRAM = {"command": "serve 'a b'", "port": 2000}


@pytest.fixture
def home(tmp_path, monkeypatch):
    return catalog_home(tmp_path, monkeypatch)[0]


def client(url) -> Client:
    c = Client(url)
    c.hello()
    return c


def ask(c, kind="install", id="i1", **fields) -> dict:
    c.send(type=kind, id=id, **fields)
    return c.recv()


def request(version="1.1.0", **over) -> dict:
    return {"plugin": PID, "version": version, "grants": GRANTS, **over}


def files(folder) -> dict:
    """Every file under `folder` with its bytes: equal before and after means that nothing changed."""
    return {str(p.relative_to(folder)): p.read_bytes() for p in Path(folder).rglob("*") if p.is_file()}


def tells_a_folder(store, reply) -> bool:
    text = json.dumps(reply)
    folders = [store.home, tempfile.gettempdir(), Path.home(), *catalog.paths(store)]
    return any(str(f) in text or str(Path(f).resolve()) in text for f in folders)


# AC12, NFR1
def test_without_the_option_every_change_is_refused_before_anything_is_read(home, tmp_path, monkeypatch):
    # bug: a server that was not started for it installs plugins, or its answer tells what is installed or offered
    home.install(source(tmp_path, NAME, extra=SERVER.format(port=2000)))
    offer(tmp_path, NAME, NAME, "1.1.0", CAPS)
    monkeypatch.setattr(manage, "shelf", lambda *_a: 1 / 0)
    before = files(home.home)
    with serverkit.running(home) as (url, _srv):
        c = Client(url)
        assert "allow_install" not in c.hello()
        answers = [
            ask(c, "install", **request()),
            ask(c, "install", plugin="dev.dock.none", grants=7),
            ask(c, "approve", plugin=PID, program=PROGRAM),
            ask(c, "remove", plugin=PID),
        ]
    message = "installing is off; start the server with --allow-install"
    assert answers == [{"type": "error", "id": "i1", "code": "not_allowed", "message": message}] * 4
    assert files(home.home) == before


# AC12, AC14, AC17, AC29
def test_a_plugin_is_installed_updated_and_approved_with_one_log_line_each(home, tmp_path, caplog):
    # bug: the client is not told that it may ask, a change is not made, or the log lacks what was given to whom
    caplog.set_level(logging.INFO, logger="dock.server")
    offer(tmp_path, NAME, NAME, "1.0.0", CAPS + SERVER.format(port=2000))
    with serverkit.running(home, allow_install=True) as (url, _srv):
        c = Client(url)
        assert c.hello()["allow_install"] is True
        assert ask(c, **request("1.0.0")) == {"type": "changed", "id": "i1", "plugin": PID, "version": "1.0.0"}
        assert listed(c)["plugins"][0]["program"]["approved"] is False
        assert ask(c, "approve", plugin=PID, program=PROGRAM) == {
            "type": "changed", "id": "i1", "plugin": PID, "version": "1.0.0"
        }
        shutil.rmtree(tmp_path / "cat" / NAME)
        offer(tmp_path, NAME, NAME, "1.1.0", CAPS + SERVER.format(port=2000))
        assert ask(c, **request(grants=[]))["version"] == "1.1.0"
        assert listed(c)["plugins"][0]["program"]["approved"] is True
    assert [r.getMessage() for r in caplog.records if PID in r.getMessage()] == [
        f"installed {PID} 1.0.0; grants: perm:network, env:DOCK_A; own program: not approved",
        f"approved the own program of {PID} 1.0.0; grants: perm:network, env:DOCK_A; own program: approved",
        f"updated {PID} 1.0.0 to 1.1.0; grants: perm:network, env:DOCK_A; own program: approved",
    ]
    assert TOKEN not in caplog.text


# AC13, AC14, AC16, NFR1, NFR3
def test_a_request_that_is_not_what_was_shown_is_refused_and_changes_nothing(home, tmp_path, caplog):
    # bug: a folder is installed, a newer catalog passes unseen, the reason tells where the catalog is, or the owner of
    # the server finds nothing about a refusal in its log
    home.install(source(tmp_path, NAME, "1.0.0", SERVER.format(port=2000)))
    folder = offer(tmp_path, NAME, NAME, "1.1.0", CAPS + SERVER.format(port=2000))
    offer(tmp_path, "twice-a", "twice", "1.0.0")
    offer(tmp_path, "twice-b", "twice", "1.0.0")
    before = files(home.plugin_dir), home.index()
    cases = [
        ("unknown_plugin", request(plugin=str(folder))),
        ("unknown_plugin", request(plugin="../x")),
        ("unknown_plugin", request(plugin="dev.dock.none")),
        ("change_failed", {"plugin": "dev.dock.twice", "version": "1.0.0", "grants": []}),
        ("stale", request("1.0.0")),
        ("stale", request(grants=GRANTS[1:])),
        ("stale", request(grants=[*GRANTS, "perm:llm"])),
        ("stale", request(program={"command": "serve", "port": 2000})),
        ("stale", request(program={**PROGRAM, "port": 2001})),
    ]
    with serverkit.running(home, allow_install=True) as (url, _srv):
        c = client(url)
        for code, wrong in cases:
            reply = ask(c, **wrong)
            assert (reply["type"], reply["id"], reply["code"]) == ("error", "i1", code), wrong
            assert not tells_a_folder(home, reply), reply
        wrong = ask(c, "approve", plugin=PID, program={**PROGRAM, "port": 2001})
        unknown = ask(c, "approve", plugin="dev.dock.none", program=PROGRAM)
        assert (wrong["code"], unknown["code"]) == ("stale", "unknown_plugin")
    logged = [r.getMessage().partition(" was refused: ")[0] for r in caplog.records if "refused" in r.getMessage()]
    refused = [f"install of {fields['plugin']}" for _, fields in cases]
    assert logged == [*refused, f"approve of {PID}", "approve of dev.dock.none"]
    assert (files(home.plugin_dir), home.index()) == before


def test_a_malformed_request_is_a_bad_message(home, tmp_path):
    # bug: a wrong field raises, is taken for something else (a bool for a port), or counts as "no program"
    offer(tmp_path, NAME, NAME, "1.1.0", CAPS)
    bad = [
        ("install", request(plugin=7)),
        ("install", request(version=1)),
        ("install", request(grants="perm:network")),
        ("install", request(grants=[*GRANTS, 1])),
        ("install", {"plugin": PID, "version": "1.1.0"}),
        ("install", request(program=None)),
        ("install", request(program="serve")),
        ("install", request(program={"command": "serve"})),
        ("install", request(program={"command": ["serve"], "port": 2000})),
        ("install", request(program={"command": "serve", "port": True})),
        ("install", request(program={"command": "serve", "port": 2000.0})),
        ("approve", {"plugin": PID}),
        ("remove", {}),
    ]
    with serverkit.running(home, allow_install=True) as (url, _srv):
        c = client(url)
        for kind, fields in bad:
            reply = ask(c, kind, **fields)
            assert (reply["code"], reply.get("id")) == ("bad_message", "i1"), fields
        assert ask(c, id=7, **request())["code"] == "bad_message"
    assert home.index() == {}


def failing(error):
    def fail(*_a, **_k):
        raise error

    return fail


# AC19, R22, NFR3
@pytest.mark.parametrize(
    ("error", "code", "message"),
    [
        (OSError(errno.ENOSPC, "No space left on device", "/private/x"), "change_failed", "No space left on device"),
        (shutil.Error([("/secret/a", "/secret/b", "no")]), "change_failed", "could not be copied"),
        (RuntimeError("/secret"), "internal", "the server failed to make this change"),
    ],
)
def test_a_change_that_fails_says_why_without_a_folder_and_the_next_one_works(
    home, tmp_path, monkeypatch, error, code, message
):
    # bug: the reason holds a folder, the old approval is gone, or the connection stays busy after a failure
    home.install(source(tmp_path, NAME, "1.0.0", SERVER.format(port=2000)), server_granted=True)
    offer(tmp_path, NAME, NAME, "1.1.0", CAPS + SERVER.format(port=2000))
    before = files(home.plugin_dir), home.index()
    with serverkit.running(home, allow_install=True) as (url, _srv):
        c = client(url)
        with monkeypatch.context() as patch:
            patch.setattr(store_mod.shutil, "copytree", failing(error))
            assert ask(c, **request()) == {"type": "error", "id": "i1", "code": code, "message": message}
        assert (files(home.plugin_dir), home.index()) == before
        assert home.server_granted(home.get(PID))
        assert ask(c, **request())["type"] == "changed"


# R22, NFR3
def test_a_plugin_with_a_link_to_the_host_is_refused_without_its_target(home, tmp_path):
    # bug: the reason of the core goes out as it is, with the catalog's folder and the target of the link
    folder = offer(tmp_path, NAME, NAME, "1.1.0", CAPS)
    (folder / "evil").symlink_to("/opt/secret folder/key")
    with serverkit.running(home, allow_install=True) as (url, _srv):
        reply = ask(client(url), **request())
    assert reply["code"] == "change_failed" and "symlink evil points outside" in reply["message"]
    assert "secret" not in reply["message"] and not tells_a_folder(home, reply)
    assert home.index() == {}


class Gate:
    """Holds every install of the store until `go` is set."""

    def __init__(self, monkeypatch):
        self.entered, self.go = threading.Event(), threading.Event()
        real = Store.install

        def install(store, *args, **kw):
            self.entered.set()
            assert self.go.wait(60)
            return real(store, *args, **kw)

        monkeypatch.setattr(Store, "install", install)


# R24, R26
def test_a_second_change_waits_its_turn_on_a_connection_and_for_a_plugin(home, tmp_path, monkeypatch):
    # bug: two presses change a plugin twice, a client can start any number of changes, or a refusal frees the first one
    offer(tmp_path, NAME, NAME, "1.1.0", CAPS)
    offer(tmp_path, "other", "otherprobe", "1.0.0")
    other = {"plugin": "dev.dock.otherprobe", "version": "1.0.0", "grants": []}
    gate = Gate(monkeypatch)
    with serverkit.running(home, allow_install=True) as (url, _srv):
        a, b = client(url), client(url)
        try:
            a.send(type="install", id="first", **request())
            assert gate.entered.wait(30)
            assert (ask(a, id="second", **other)["code"], ask(a, id="third", **request())["code"]) == ("busy", "busy")
            for _ in range(2):
                reply = ask(b, **request())
                assert reply["code"] == "in_use" and PID in reply["message"]
        finally:
            gate.go.set()
        assert a.recv() == {"type": "changed", "id": "first", "plugin": PID, "version": "1.1.0"}
        assert ask(a, **other)["type"] == "changed"
        assert ask(b, **request())["code"] == "stale"


# R24
def test_a_change_whose_thread_cannot_start_leaves_the_plugin_and_the_connection_free(home, tmp_path, monkeypatch):
    # bug: after one moment without threads the plugin stays locked, or the connection busy, until a restart
    offer(tmp_path, NAME, NAME, "1.1.0", CAPS)
    real = threading.Thread.start

    def start(thread):
        if thread.name.startswith("change "):
            raise RuntimeError("can't start new thread")
        real(thread)

    with serverkit.running(home, allow_install=True) as (url, _srv):
        a, b = client(url), client(url)
        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", start)
            reply = ask(a, **request())
            assert (reply["code"], reply.get("id")) == ("internal", "i1")  # with the id, or the client waits for ever
        assert ask(a, plugin="dev.dock.none", version="1", grants=[])["code"] == "unknown_plugin"  # not busy
        assert ask(b, **request())["type"] == "changed"  # not in_use


def test_removing_is_known_but_not_supported_yet(home, tmp_path):
    # bug: the type is unknown to a server that announces the option, or it removes without the checks still to come
    home.install(source(tmp_path, NAME))
    with serverkit.running(home, allow_install=True) as (url, _srv):
        reply = ask(client(url), "remove", plugin=PID)
    assert (reply["code"], "not supported yet" in reply["message"]) == ("change_failed", True)
    assert PID in home.index()


def evidence(store, frames) -> str:
    """What a failed run leaves to look at: every frame, and the end of the log of the plugin's program."""
    log = store.logs_dir / f"{PID}-server.log"
    tail = log.read_text(errors="replace")[-2000:] if log.exists() else "(no log)"
    return "\n".join([*map(json.dumps, frames), f"{log.name}:", tail])


# AC16, NFR2; needs the container runtime
@pytest.mark.parametrize("allowed", [False, True])
def test_only_an_allowed_program_is_started_by_a_run(home, tmp_path, allowed):
    # bug: an install without the approval still lets dock start the plugin's program on the host
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    folder = dockenv.plugin_copy(serverkit.FIXTURES / "uiprobe", tmp_path / "cat", PID)
    with (folder / "plugin.toml").open("a") as f:
        args = json.dumps(["-m", "http.server", str(port), "--bind", "127.0.0.1"])
        f.write(f'\n[server]\ncmd = "python3"\nargs = {args}\nport = {port}\nhealth = "/"\n')
    command = f"python3 -m http.server {port} --bind 127.0.0.1"
    try:
        with serverkit.running(home, allow_install=True) as (url, _srv):
            c = client(url)
            more = {"program": {"command": command, "port": port}} if allowed else {}
            assert ask(c, plugin=PID, version="0.1.0", grants=[], **more)["type"] == "changed"
            c.send(type="run", id="r1", plugin=PID, command="show", inputs={"script": "invalid"})
            frames = c.until_done("r1")
            assert frames[-1]["code"] == 0, evidence(home, frames)
            started = [p["id"] for p in programs.running(home)]
            assert started == ([PID] if allowed else []), evidence(home, frames)
    finally:
        programs.stop(home, PID)
        dockenv.remove_image(f"dock/{PID}:0.1.0")
