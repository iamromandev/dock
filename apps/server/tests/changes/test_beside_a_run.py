"""Changes and runs side by side. The tests that start a plugin use a copy of `uiprobe` under an id of its own, so that
no shared or real image is touched."""

from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any

import dockenv
import pytest
import serverkit
from changes.test_install import Gate, ask, client, tells_a_folder
from changes.test_list import caps, catalog_home, offer
from hostkit.store import Store

from src.client import conn
from src.client.uses import Hold, Uses

NAME, PID, LLM = "besideprobe", "dev.dock.besideprobe", "dev.dock.llm"
OLD, NEW = "0.1.0", "0.2.0"
LLM_VERSION = "0.0.901"  # of no real image
UPDATE = {"plugin": PID, "version": NEW, "grants": []}
OTHER = {"plugin": "dev.dock.otherprobe", "version": "1.0.0", "grants": []}
INSTALL_LLM = {"plugin": LLM, "version": LLM_VERSION, "grants": []}


@pytest.fixture
def home(tmp_path, monkeypatch):
    """`besideprobe` 0.1.0 is installed and needs the model plugin; the catalog has 0.2.0 of it and two more plugins."""
    probe = dockenv.plugin_copy(serverkit.FIXTURES / "uiprobe", tmp_path / "src", PID)
    with (probe / "plugin.toml").open("a") as f:
        f.write(caps('["llm"]'))
    store, _ = catalog_home(tmp_path, monkeypatch, [probe])
    offer(tmp_path, NAME, NAME, NEW, caps('["llm"]'))
    offer(tmp_path, "llm", "llm", LLM_VERSION)
    offer(tmp_path, "other", "otherprobe", "1.0.0")
    yield store
    for version in (OLD, NEW):
        dockenv.remove_image(f"dock/{PID}:{version}")


def start(c, run="r1", plugin=PID):
    c.send(type="run", id=run, plugin=plugin, command="show", inputs={"script": "slow"})


def until(c, found) -> dict:
    while not found(frame := c.recv()):
        assert frame["type"] == "ui", frame
    return frame


def slow_started(frame) -> bool:
    return "slow started" in str(frame.get("params"))


# AC21
def test_what_a_run_uses_is_not_changed_until_the_run_has_ended(home):
    # bug: the files of a running plugin, or of one it needs, are replaced, or they stay locked after `done`
    with serverkit.running(home, allow_install=True) as (url, _srv):
        a, b = client(url), client(url)
        start(a)
        until(a, slow_started)
        for wanted in (UPDATE, INSTALL_LLM):
            reply = ask(b, **wanted)
            assert reply["code"] == "in_use" and wanted["plugin"] in reply["message"]
        assert home.index()[PID]["version"] == OLD and LLM not in home.index()
        a.send(type="cancel", run="r1")
        assert a.until_done("r1")[-1]["code"] == 130
        for wanted in (UPDATE, INSTALL_LLM):
            assert ask(a, **wanted)["type"] == "changed"
    assert home.index()[PID]["version"] == NEW


# AC23
def test_a_run_goes_on_and_can_be_cancelled_while_an_install_takes_long(home, monkeypatch):
    # bug: the install runs on the thread that reads the connection, so output stops and cancel waits for it
    gate = Gate(monkeypatch)
    with serverkit.running(home, allow_install=True) as (url, _srv):
        c = client(url)
        start(c)
        until(c, slow_started)
        c.send(type="install", id="i1", **OTHER)
        try:
            assert gate.entered.wait(30)
            now = until(c, lambda f: f["type"] == "ui" and f["method"] == "bar")["params"]["percent"]
            until(c, lambda f: f["method"] == "bar" and f["params"]["percent"] > now + 2)
            c.send(type="cancel", run="r1")
            assert c.until_done("r1")[-1]["code"] == 130
        finally:
            gate.go.set()
        assert c.recv() == {"type": "changed", "id": "i1", "plugin": OTHER["plugin"], "version": "1.0.0"}


# AC23
def test_a_change_is_finished_when_the_client_disconnects_in_the_middle(home, monkeypatch):
    # bug: the change dies with its connection or with the process, or the plugin stays locked for everybody
    gate = Gate(monkeypatch)
    with serverkit.running(home, allow_install=True) as (url, _srv):
        c = client(url)
        c.send(type="install", id="i1", **UPDATE)
        assert gate.entered.wait(30)
        (change,) = [t for t in threading.enumerate() if t.name.startswith("change ")]
        c.close()
        gate.go.set()
        change.join(30)
        assert not change.is_alive() and not change.daemon
        assert home.get(PID).version == NEW
        assert ask(client(url), **UPDATE)["code"] == "stale"  # and not in_use


# AC21
def test_a_plugin_that_is_being_changed_is_not_run(home, monkeypatch):
    # bug: a run starts from files that are being replaced, or a refused run keeps its own plugin locked
    gate = Gate(monkeypatch)
    with serverkit.running(home, allow_install=True) as (url, _srv):
        a, b = client(url), client(url)
        a.send(type="install", id="i1", **INSTALL_LLM)
        assert gate.entered.wait(30)
        start(b)  # it needs the model plugin
        reply = b.recv()
        assert (reply["code"], reply["id"]) == ("in_use", "r1") and LLM in reply["message"]
        gate.go.set()
        assert a.recv()["type"] == "changed"
        gate.entered.clear()
        gate.go.clear()
        a.send(type="install", id="i2", **UPDATE)
        assert gate.entered.wait(30)
        for c in (a, b):
            start(c)
            reply = c.recv()
            assert (reply["code"], reply["id"]) == ("in_use", "r1") and PID in reply["message"]
        gate.go.set()
        assert a.recv()["type"] == "changed"


# AC21, R24
def test_a_run_keeps_its_plugin_until_its_containers_are_gone():
    # bug: the plugin is free as soon as the command returned, so its files are replaced under a live container
    uses, slots, seen = Uses(), threading.BoundedSemaphore(1), []

    class Stub:
        picked = ()

        def invoke_inputs(self, *_a):
            return {"exit_code": 1}

        def close(self):
            seen.append(uses.change(PID))

    slots.acquire()
    hold = uses.run([PID])
    assert isinstance(hold, Hold)
    c = conn.Connection(SimpleNamespace(send=lambda _text: None), None, None, slots, uses)
    session: Any = Stub()
    c._work("r1", session, None, "show", None, hold)
    assert seen == [PID]  # refused
    assert isinstance(uses.change(PID), Hold)


# R24
def test_a_run_that_does_not_start_or_fails_leaves_its_plugin_free(home, monkeypatch):
    # bug: one of the ways out of a run keeps the plugin locked until the server is started again
    wrong = {**UPDATE, "version": "9"}  # refused as stale once the plugin is free, so that nothing is changed
    monkeypatch.setattr(conn.Session, "invoke_inputs", lambda *_a: 1 / 0)

    def run(c, **over):
        fields = {"plugin": PID, "command": "show", "inputs": {"script": "slow"}, **over}
        c.send(type="run", id="r1", **fields)
        return c.recv()

    def broken(*_a, **_k):
        raise RuntimeError

    with serverkit.running(home, allow_install=True, max_runs=1) as (url, _srv):
        c = client(url)

        def free():
            return ask(c, **wrong)["code"] == "stale"

        assert run(c, command="none")["code"] == "unknown_plugin" and free()
        assert run(c, inputs={"x": 1})["code"] == "bad_inputs" and free()
        assert run(c)["type"] == "done" and free()
        with monkeypatch.context() as patch:
            patch.setattr(conn, "Session", broken)
            assert run(c)["code"] == "internal" and free()
        with monkeypatch.context() as patch:
            patch.setattr(threading.BoundedSemaphore, "acquire", lambda *_a, **_k: False)
            assert run(c)["code"] == "capacity" and free()
        assert run(c)["type"] == "done" and free()  # the slot is free too


# AC22
def test_an_image_build_is_said_before_the_run_goes_on_and_only_once(home):
    # bug: the client of a run waits for minutes without a word, or is told so on every run
    text = f"Preparing {PID}: its image is built once, which can take minutes."
    with serverkit.running(home) as (url, _srv):
        c = client(url)
        for run, said in (("r1", [text]), ("r2", [])):
            c.send(type="run", id=run, plugin=PID, command="show", inputs={"script": "invalid"})
            frames = c.until_done(run)
            assert [f["params"]["message"] for f in frames if f.get("method") == "warn"] == said
            assert frames[-1]["code"] == 0 and (not said or frames[0]["method"] == "warn")


# AC22, NFR3
def test_a_failed_build_ends_the_run_with_a_reason_without_a_folder(home):
    # bug: the client reads "internal error: ManifestError", or where dock's home is
    (home.get(PID).root / "Dockerfile").write_text("FROM scratch\nCOPY missing /x\n")
    with serverkit.running(home) as (url, _srv):
        c = client(url)
        start(c)
        done = c.until_done("r1")[-1]
    assert done["code"] == 1 and done["error"].startswith(f"{PID}: image build failed (see <dock>/")
    assert not tells_a_folder(home, done)


# NFR3
def test_a_plugin_that_no_longer_loads_is_refused_without_the_real_folder(home, tmp_path):
    # bug: only the home as it is written is hidden, while the reason names it with its links resolved
    link = tmp_path / "link"
    link.symlink_to(home.home)
    (home.get(PID).root / "plugin.toml").write_text("not [ toml")
    linked = Store(link)
    with serverkit.running(linked) as (url, _srv):
        c = client(url)
        start(c)
        reply = c.recv()
    assert reply["code"] == "unknown_plugin" and not tells_a_folder(linked, reply)
