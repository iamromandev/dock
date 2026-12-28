"""Runs with picked files (--pick-files), over a real socket and in a real container."""

import json
import logging
import shlex
import shutil
import statistics
import time
from types import SimpleNamespace

import dockenv
import pytest
import serverkit
from hostkit import isolation
from hostkit.manifest import ManifestError
from hostkit.store import Store
from serverkit import Client

from src.client import conn

PICKER = "dev.dock.picker"


@pytest.fixture(scope="module")
def store():
    return serverkit.make_store("picker", prebuild=True)


@pytest.fixture
def in_dir(store, tmp_path, monkeypatch):
    """The server's --in folder, with one file that a run with picked files must not see."""
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "private.txt").write_text("private")
    monkeypatch.setattr(store, "dirs", SimpleNamespace(in_dir=folder, in_source="--in"), raising=False)
    return folder


@pytest.fixture
def url(store, in_dir):
    with serverkit.running(store, pick_files=True, max_runs=1) as (u, _srv):
        yield u


def authed(url):
    c = Client(url)
    c.hello()
    return c


def write(path, text="x") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return str(path)


def run(c, command, picked=None, inputs=None, run_id="r1", plugin=PICKER):
    """The run's last frame, and what the plugin printed (None when it did not)."""
    c.send(type="run", id=run_id, plugin=plugin, command=command, inputs=inputs or {}, picked=picked)
    said = None
    while True:
        frame = c.recv()
        if frame["type"] == "ui" and frame["method"] == "output":
            said = json.loads(frame["params"]["text"])
        elif frame["type"] in ("done", "error"):
            return frame, said


@pytest.mark.parametrize("over, extra", [({}, {}), ({"pick_files": True}, {"pick_files": True})])
def test_welcome_says_when_files_can_be_picked(store, over, extra):
    # bug: the app is not told that it may offer the picker, or an old server's welcome changes
    with serverkit.running(store, **over) as (u, _srv):
        assert Client(u).hello() == {"type": "welcome", "version": 2, "server": "0.1.0", **extra}


# AC3
def test_list_shows_the_file_widget_and_what_it_accepts(url):
    # bug: the client cannot tell that a field takes a file
    c = authed(url)
    c.send(type="list", id="L")
    (read, _many, _wait) = c.recv()["plugins"][0]["commands"]
    assert read["ui"]["fields"] == {
        "video": {"label": "Video", "widget": "file"},
        "subs": {"label": "Subtitles", "widget": "file", "accept": ["srt", "vtt"]},
    }


# AC4
def test_the_plugin_sees_the_picked_files_read_only_and_nothing_else(url, in_dir, tmp_path):
    # bug: a neighbour or the --in folder is visible, a file can be changed, or the plugin is told a host folder
    video = write(tmp_path / "a" / "film.mp4", "film")
    subs = write(tmp_path / "b" / "film.srt", "words")
    neighbour = write(tmp_path / "a" / "other.mp4")
    note = json.dumps([neighbour, video, str(tmp_path / "a"), str(in_dir), str(in_dir / "private.txt")])
    done, said = run(authed(url), "read", {"video": [video], "subs": [subs]}, {"note": note})
    assert done == {"type": "done", "run": "r1", "code": 0}
    assert said == {
        "inputs": {"video": "film.mp4", "subs": "film.srt", "note": note},
        "in_dir": "/dock/in",
        "files": {"film.mp4": "film", "film.srt": "words"},
        "writable": [],
        "seen": [],
        "changed": [],
    }


# AC4
def test_a_plugin_that_may_write_can_change_a_picked_file_in_the_out_folder_but_not_through_the_in_folder(
    tmp_path, monkeypatch
):
    # bug: the picked file's own mount becomes writable, or the out folder is no longer mounted as the docs say
    plugin = "dev.dock.pickwriter"
    copy = dockenv.plugin_copy(serverkit.FIXTURES / "picker", tmp_path, plugin)
    manifest = copy / "plugin.toml"
    manifest.write_text(manifest.read_text().replace('["fs:read:in"]', '["fs:read:in", "fs:write:cwd"]'))
    out = (tmp_path / "out").resolve()
    film, other = write(out / "film.mp4", "film"), write(out / "other.txt", "other")
    monkeypatch.chdir(out)  # as the server does with its out folder
    home = None
    try:
        dockenv.prebuild_plugins(copy)
        home = dockenv.make_home("dock-server-", copy)
        with serverkit.running(Store(home), pick_files=True) as (u, _srv):
            note = json.dumps([film, other])
            done, said = run(authed(u), "read", {"video": [film]}, {"note": note}, plugin=plugin)
    finally:
        dockenv.remove_image(f"dock/{plugin}:0.1.0")
        if home is not None:
            shutil.rmtree(home, ignore_errors=True)
    assert done["code"] == 0
    assert (said["files"], said["writable"]) == ({"film.mp4": "film"}, [])
    assert said["changed"] == [film, other]
    assert ((out / "film.mp4").read_text(), (out / "other.txt").read_text()) == ("film+", "other+")


# AC5, AC10
def test_a_refused_choice_starts_nothing_keeps_the_connection_and_no_file_reaches_the_log(
    store, in_dir, tmp_path, caplog
):
    # bug: a refused run holds the only slot or starts a container, or the server's log tells what was picked
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.DEBUG, logger="dock.server")
    wrapper, calls = dockenv.recording_runtime(tmp_path)
    film = write(tmp_path / "secretfolder" / "secretfilm.mp4", "film")
    config = store.home / "config.toml"
    before = config.read_text()
    try:
        dockenv.write_config(store.home, wrapper)
        with serverkit.running(store, pick_files=True, max_runs=1) as (u, _srv):
            c = authed(u)
            refused, _ = run(c, "read", {"video": [film + ".gone"]})
            assert refused == {
                "type": "error",
                "id": "r1",
                "code": "bad_inputs",
                "message": "video: secretfilm.mp4.gone: no such file",
            }
            assert [x for x in dockenv.calls_in(calls) if x[0] == "run"] == []
            done, said = run(c, "read", {"video": [film]}, run_id="r2")
            assert done["code"] == 0 and said["files"] == {"secretfilm.mp4": "film"}
        with serverkit.running(store) as (u, _srv):
            refused, _ = run(authed(u), "read", {"video": [film]})
            assert refused["code"] == "bad_inputs" and "--pick-files" in refused["message"]
    finally:
        config.write_text(before)
    assert "secretf" not in caplog.text


# AC9, AC10
def test_a_file_the_runtime_cannot_mount_ends_the_run_and_the_next_one_works(store, in_dir, tmp_path, caplog):
    # bug: the run has no done or waits without end, or its error or the server's log tells the folder
    caplog.set_level(logging.DEBUG, logger="dock.server")
    film = write(tmp_path / "secretfolder" / "secretfilm.mp4")
    real = dockenv.require_runtime()
    wrapper = tmp_path / "docker"
    wrapper.write_text(
        '#!/bin/sh\nfor a in "$@"; do case "$a" in *dst=/dock/in/*) echo "no mount $a" >&2; exit 125;; esac; done\n'
        f'exec {shlex.quote(real)} "$@"\n'
    )
    wrapper.chmod(0o755)
    config = store.home / "config.toml"
    before = config.read_text()
    try:
        dockenv.write_config(store.home, wrapper)
        with serverkit.running(store, pick_files=True, max_runs=1) as (u, _srv):
            c = authed(u)
            done, said = run(c, "read", {"video": [film]})
            assert (done["type"], done["code"], said) == ("done", 1, None)
            assert len(done["error"].splitlines()) == 1 and "secretf" not in done["error"]
            assert run(c, "many", run_id="r2")[0] == {"type": "done", "run": "r2", "code": 0}
    finally:
        config.write_text(before)
    assert "failed: PluginError" in caplog.text and "secretf" not in caplog.text


# AC9, AC10
def test_a_file_swapped_after_the_check_ends_the_run_and_the_next_one_works(
    store, url, tmp_path, monkeypatch, caplog
):
    # bug: the client is told "internal error", or the slot or the connection is lost with the refused start
    caplog.set_level(logging.DEBUG, logger="dock.server")
    film = tmp_path / "secretfolder" / "secretfilm.mp4"
    write(film, "film")

    def swap(*_args, **_kw):
        film.unlink()
        film.symlink_to(store.home / "config.toml")

    c = authed(url)
    with monkeypatch.context() as patch:
        patch.setattr(isolation, "ensure_image", swap)
        done, said = run(c, "read", {"video": [str(film)]})
    error = "a picked file changed or is gone; pick it again"
    assert (done, said) == ({"type": "done", "run": "r1", "code": 1, "error": error}, None)
    film.unlink()
    done, said = run(c, "read", {"video": [write(film, "again")]}, run_id="r2")
    assert done["code"] == 0 and said["files"] == {"secretfilm.mp4": "again"}
    assert "run r1 failed" in caplog.text and "secretf" not in caplog.text


# AC10
def test_a_failure_to_list_the_results_is_logged_without_its_text_only_for_a_run_with_picked_files(
    store, tmp_path, monkeypatch, caplog
):
    # bug: the traceback in the server's log names the picked file, or a run without one loses its details
    film = write(tmp_path / "secretfolder" / "secretfilm.mp4")

    def fail(*_args):
        raise RuntimeError(film)

    monkeypatch.setattr(conn.Session, "invoke_inputs", lambda *_args: {"exit_code": 0})
    monkeypatch.setattr(conn, "result_files", fail)
    message = "listing the result files of run r1 failed"
    with serverkit.running(store, pick_files=True) as (u, _srv):
        c = authed(u)
        assert run(c, "many", {"files": [film]})[0] == {"type": "done", "run": "r1", "code": 0}
        assert f"{message}: RuntimeError\n" in caplog.text and "secretf" not in caplog.text
        caplog.clear()
        assert run(c, "many")[0] == {"type": "done", "run": "r1", "code": 0}
    (record,) = [r for r in caplog.records if r.name == "dock.server" and r.levelno == logging.ERROR]
    assert record.getMessage() == message and record.exc_info and film in caplog.text


# AC10
def test_an_unexpected_failure_of_a_run_with_picked_files_is_logged_without_its_text(
    store, tmp_path, monkeypatch, caplog
):
    # bug: the traceback in the server's log ends with an error, or the one behind it, that names the picked file
    film = write(tmp_path / "secretfolder" / "secretfilm.mp4")

    def fail(self, *args):
        try:
            open(film + ".gone").close()
        except OSError as e:
            raise RuntimeError(film) from e

    monkeypatch.setattr(conn.Session, "invoke_inputs", fail)
    monkeypatch.setattr(conn.Session, "close", fail)
    with serverkit.running(store, pick_files=True) as (u, _srv):
        done, _ = run(authed(u), "read", {"video": [film]})
    assert done == {"type": "done", "run": "r1", "code": 1, "error": "internal error: RuntimeError"}
    assert caplog.text.count(": RuntimeError\n") == caplog.text.count("caused by FileNotFoundError\n") == 2
    assert "in fail" in caplog.text and "secretf" not in caplog.text


# AC10
def test_a_host_error_of_a_run_with_picked_files_is_logged_without_its_text(store, tmp_path, monkeypatch, caplog):
    # bug: the reason that the host gives, unlike the plugin's own error, goes into the log with the picked file
    caplog.set_level(logging.DEBUG, logger="dock.server")
    film = write(tmp_path / "secretfolder" / "secretfilm.mp4")

    def fail(*_args):
        raise ManifestError(f"cannot mount {film}")

    monkeypatch.setattr(conn.Session, "invoke_inputs", fail)
    with serverkit.running(store, pick_files=True) as (u, _srv):
        assert run(authed(u), "read", {"video": [film]})[0]["code"] == 1
    assert "run r1 failed: ManifestError" in caplog.text and "secretf" not in caplog.text


# AC11
def test_100_picked_files_add_at_most_a_second_to_a_run(url, tmp_path):
    # bug: files are copied, or each one costs a call of the runtime
    files = [write(tmp_path / "many" / f"{n}.txt") for n in range(100)]
    c = authed(url)

    def seconds(picked, expected):
        started = time.monotonic()
        done, said = run(c, "many", picked)
        assert done["code"] == 0 and len(said["files"]) == expected
        return time.monotonic() - started

    seconds(None, 1)  # the first start may be slower than the others
    without = statistics.median(seconds(None, 1) for _ in range(3))
    assert statistics.median(seconds({"files": files}, 100) for _ in range(3)) - without <= 1


# AC12
def test_odd_file_names_reach_the_plugin_unchanged(url, tmp_path):
    # bug: a character of the name changes the mount: another file, another mode, or no start at all
    names = ["a,readonly=false,b", 'say "hi"', "a:b", "a=b", "two  words", "-v", " lead", "film \U0001f3ac.mp4"]
    done, said = run(authed(url), "many", {"files": [write(tmp_path / "odd, src=/etc" / n, n) for n in names]})
    assert done["code"] == 0 and said["inputs"] == {"files": names}
    assert said["files"] == {n: n for n in names} and said["writable"] == []


# AC13
@pytest.mark.parametrize("end", ["cancel", "disconnect"])
def test_no_container_is_left_after_a_cancel_or_a_disconnect(url, tmp_path, end):
    # bug: the container of a stopped run lives on with the user's file mounted
    c = authed(url)
    c.send(type="run", id="r1", plugin=PICKER, command="wait", picked={"video": [write(tmp_path / "a.mp4")]})
    cid = json.loads(c.recv()["params"]["text"])["cid"]

    def exists():
        return bool(dockenv.run_runtime("ps", "-a", "-q", "--filter", f"id={cid}").stdout.strip())

    assert exists()
    if end == "cancel":
        c.send(type="cancel", run="r1")
        assert c.until_done("r1")[-1] == {"type": "done", "run": "r1", "code": 130}
    else:
        c.close()
    deadline = time.monotonic() + 15
    while exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not exists()
