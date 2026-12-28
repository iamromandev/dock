"""Changes of the installed plugins take turns (`Store.changing`). Nothing here needs a container runtime."""

from __future__ import annotations

import fcntl
import multiprocessing
import os
import threading

import pytest
from test_catalog import make_plugin

from hostkit import catalog, hubpins, isolation, manage
from hostkit import store as store_mod
from hostkit.manifest import ManifestError
from hostkit.store import Store

PID = "dev.t.p"
ROUNDS = 20


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(isolation, "forget_image", lambda *_a: None)
    made = Store(tmp_path / "home")
    made.install(make_plugin(tmp_path / "old", "p", PID, "0.1.0"))
    return made


def install_each(barrier, homes, folder) -> None:
    """One of two processes: install `folder` in every home, each time together with the other process."""
    for home in homes:
        store = Store(home)
        barrier.wait(60)
        store.install(folder)


# AC20, NFR5. Bug caught: two processes read the same index, and the one that writes last drops the other's plugin.
def test_two_processes_that_install_at_once_are_both_listed_each_time(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    homes = [tmp_path / f"home-{n}" for n in range(ROUNDS)]
    folders = [make_plugin(tmp_path / "src", name, f"dev.t.{name}") for name in ("one", "two")]
    both = [ctx.Process(target=install_each, args=(barrier, homes, f), daemon=True) for f in folders]
    for p in both:
        p.start()
    for p in both:
        p.join(90)
    listed = [sorted(Store(home).index()) for home in homes]
    lost = sum(ids != ["dev.t.one", "dev.t.two"] for ids in listed)
    assert (lost, [p.exitcode for p in both]) == (0, [0, 0])


# AC20. Bug caught: a change goes on without its turn, or waits for ever, or says something else than that it waited.
@pytest.mark.parametrize("change", ["install", "update", "remove"])
def test_a_change_that_does_not_get_its_turn_fails_and_changes_nothing(store, tmp_path, monkeypatch, change):
    monkeypatch.setattr(store_mod, "LOCK_WAIT", 0.2)
    new = make_plugin(tmp_path / "new", "p", PID, "0.2.0")
    before = store.index()
    fd = os.open(store.home / "index.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        with pytest.raises(ManifestError, match="another change of the installed plugins is under way"):
            {
                "install": lambda: store.install(new),
                "update": lambda: store.update(PID, new),
                "remove": lambda: store.remove(PID),
            }[change]()
    finally:
        os.close(fd)
    assert store.index() == before and store.get(PID).version == "0.1.0"
    assert os.listdir(store.plugin_dir / PID) == ["0.1.0"]


# Bug caught: the lock is one of the process, so two clients of one server change the index at once.
def test_two_threads_of_one_store_exclude_each_other_and_an_error_frees_the_lock(store, monkeypatch):
    monkeypatch.setattr(store_mod, "LOCK_WAIT", 0.2)
    said = []

    def other():
        try:
            with store.changing():
                said.append("in")
        except store_mod.StoreBusy:
            said.append("busy")

    def run():
        t = threading.Thread(target=other)
        t.start()
        t.join(10)

    with pytest.raises(RuntimeError), store.changing():
        with store.changing():  # the inner one ends first and must not free the outer one
            pass
        run()
        raise RuntimeError
    run()
    assert said == ["busy", "in"]


SERVER, KEY = '\n[server]\ncmd = "serve"\nport = 2000\n', "serve :2000"


# AC20, R16. Bug caught: a change reads what is installed before its turn, so what it checked or read may be replaced by
# another change before it writes.
@pytest.mark.parametrize(
    ("change", "between"),
    [
        (lambda s, _new: manage.install(s, PID, "0.2.0", [], None, print), (manage, "_newer")),
        (lambda s, _new: manage.approve(s, PID, manage.Program("serve", 2000)), (Store, "get")),
        (lambda s, _new: s.approve_server(PID, KEY), (Store, "get")),
        (lambda s, new: s.update(PID, new), (Store, "server_granted")),
    ],
    ids=["manage.install", "manage.approve", "approve_server", "update"],
)
def test_no_other_change_comes_between_the_check_and_the_write(tmp_path, monkeypatch, change, between):
    monkeypatch.setattr(catalog, "builtin_dir", lambda: None)
    monkeypatch.setattr(isolation, "forget_image", lambda *_a: None)
    monkeypatch.setattr(hubpins, "refresh", lambda *_a, **_k: None)
    monkeypatch.setattr(store_mod, "LOCK_WAIT", 0.2)
    store = Store(tmp_path / "home")
    (store.home / "config.toml").write_text(f"[catalog]\npaths = ['{tmp_path / 'cat'}']\n")
    old, new = (make_plugin(tmp_path / n, "p", PID, v) for n, v in (("old", "0.1.0"), ("cat", "0.2.0")))
    for folder in (old, new):
        with (folder / "plugin.toml").open("a") as f:
            f.write(SERVER)
    store.install(old)
    said = []

    def other():
        try:
            with store.changing():
                said.append("in")
        except store_mod.StoreBusy:
            said.append("busy")

    real = getattr(*between)

    def then_another(*args, **kw):
        result = real(*args, **kw)
        t = threading.Thread(target=other)
        t.start()
        t.join(10)
        return result

    assert store.get(PID).server.key() == KEY
    monkeypatch.setattr(*between, then_another)
    change(store, new)
    assert said and set(said) == {"busy"}


# Bug caught: `update`, or a caller that holds the lock around it, waits for itself and fails after 30 seconds.
def test_an_update_inside_a_held_lock_does_not_lock_itself_out(store, tmp_path, monkeypatch):
    monkeypatch.setattr(store_mod, "LOCK_WAIT", 0.2)
    with store.changing():
        store.update(PID, make_plugin(tmp_path / "new", "p", PID, "0.2.0"))
    assert store.get(PID).version == "0.2.0"
