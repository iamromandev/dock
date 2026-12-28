"""`remove` over the socket. The test that starts a plugin uses a copy of `uiprobe` under an id of its own, whose image is
the only one that it removes."""

from __future__ import annotations

import logging
import threading

import dockenv
import pytest
import serverkit
from changes.test_beside_a_run import slow_started, start, until
from changes.test_install import CAPS, ask, client, files, tells_a_folder
from changes.test_list import SERVER, catalog_home, listed, source
from hostkit.store import Store

NAME, PID = "removeprobe", "dev.dock.removeprobe"
TAG = f"dock/{PID}:0.1.0"


@pytest.fixture
def home(tmp_path, monkeypatch):
    return catalog_home(tmp_path, monkeypatch)[0]


def remove(c, plugin=PID) -> dict:
    return ask(c, "remove", plugin=plugin)


# AC24, AC29, R28. Bug caught: the answer names a version that is no longer there, or the log lacks what was removed and
# what it had been granted, which is gone with its folder.
def test_a_plugin_is_removed_with_one_log_line(home, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="dock.server")
    home.install(source(tmp_path, NAME, extra=CAPS + SERVER.format(port=2000)), server_granted=True)
    made = tmp_path / "result.txt"
    made.write_text("made by it")
    with serverkit.running(home, allow_install=True) as (url, _srv):
        c = client(url)
        assert remove(c) == {"type": "changed", "id": "i1", "plugin": PID}
        assert listed(c, catalog=True)["installed"] == []
        assert remove(c)["code"] == "unknown_plugin"
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.INFO and PID in r.getMessage()] == [
        f"removed {PID} 1.0.0; grants: perm:network, env:DOCK_A; own program: approved"
    ]
    assert files(home.plugin_dir) == {} and made.read_text() == "made by it"


# AC24, AC29. Bug caught: a plugin that is broken cannot be removed because its grants cannot be read for the log.
def test_a_plugin_that_no_longer_loads_can_be_removed(home, tmp_path, caplog):
    caplog.set_level(logging.INFO, logger="dock.server")
    (home.install(source(tmp_path, NAME)).root / "plugin.toml").write_text("not [ toml")
    with serverkit.running(home, allow_install=True) as (url, _srv):
        assert remove(client(url))["type"] == "changed"
    assert home.index() == {}
    assert f"removed {PID} 1.0.0; grants: unknown; own program: unknown" in caplog.messages


# AC25, NFR1, NFR3. Bug caught: an id is used as a path, a failed removal takes the plugin from the list, or its reason tells
# where dock's home is.
def test_what_cannot_be_removed_stays_and_the_reason_names_no_folder(home, tmp_path):
    home.install(source(tmp_path, NAME))
    before = files(home.plugin_dir), home.index()
    with serverkit.running(home, allow_install=True) as (url, _srv):
        c = client(url)
        for wrong in ("../x", f"../plugin/{PID}", str(home.plugin_dir / PID)):
            assert remove(c, wrong)["code"] == "unknown_plugin"
        home.plugin_dir.chmod(0o500)
        try:
            reply = remove(c)
        finally:
            home.plugin_dir.chmod(0o700)
        assert reply["code"] == "change_failed" and reply["message"].startswith("cannot remove <dock>/")
        assert not tells_a_folder(home, reply)
        assert [p["id"] for p in listed(c)["plugins"]] == [PID]
    assert (files(home.plugin_dir), home.index()) == before


# AC21, AC24, R24; needs the container runtime. Bug caught: a running plugin, or one that a run needs, is removed under it,
# a plugin is run while it is removed, or its image stays.
def test_a_plugin_is_not_removed_under_a_run_nor_run_while_it_is_removed(home, tmp_path, monkeypatch):
    probe = dockenv.plugin_copy(serverkit.FIXTURES / "uiprobe", tmp_path / "src", PID)
    with (probe / "plugin.toml").open("a") as f:
        f.write('\n[capabilities]\npermissions = ["llm"]\n')
    home.install(probe)
    entered, go, real = threading.Event(), threading.Event(), Store.remove

    def held(store, plugin_id):
        entered.set()
        assert go.wait(60)
        return real(store, plugin_id)

    monkeypatch.setattr(Store, "remove", held)
    try:
        with serverkit.running(home, allow_install=True) as (url, _srv):
            a, b = client(url), client(url)
            start(a, plugin=PID)
            until(a, slow_started)
            assert dockenv.run_runtime("image", "inspect", TAG).returncode == 0
            for plugin in (PID, "dev.dock.llm"):  # the second is not installed: the run's claim is asked first
                reply = remove(b, plugin)
                assert reply["code"] == "in_use" and plugin in reply["message"]
            a.send(type="cancel", run="r1")
            assert a.until_done("r1")[-1]["code"] == 130
            a.send(type="remove", id="i1", plugin=PID)
            try:
                assert entered.wait(30)
                start(b, plugin=PID)
                reply = b.recv()
                assert (reply["code"], reply["id"]) == ("in_use", "r1") and PID in reply["message"]
            finally:
                go.set()
            assert a.recv() == {"type": "changed", "id": "i1", "plugin": PID}
        assert dockenv.run_runtime("image", "inspect", TAG).returncode != 0
        assert home.index() == {}
    finally:
        dockenv.remove_image(TAG)
