"""What a removal that was killed halfway leaves, and that the next change of the same plugin settles it. No
container runtime is needed: nothing is run, and dropping an image is only recorded."""

from __future__ import annotations

import errno
import os
import shutil
from pathlib import Path

import pytest
from manage.test_change import ADDED, NEW, OLD, ask, home, leftovers, no_space, state
from manage.test_shelf import PID

from hostkit import isolation, manage
from hostkit import store as store_mod
from hostkit.manifest import ManifestError

__all__ = ["home"]  # the fixture

BEFORE_INDEX, BEFORE_FILES = "the index is written", "the files are deleted"


def killed(home, before):
    """Remove the plugin in a process that dies at once `before` a step, so that nothing is undone."""
    pid = os.fork()
    if pid == 0:
        try:
            if before == BEFORE_INDEX:
                home.store._save_index = lambda _idx: os._exit(9)
            else:
                isolation.forget_image = lambda *_a: os._exit(9)
            home.store.remove(PID)
        finally:
            os._exit(1)
    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 9
    assert len(leftovers(home)) == 1 and not (home.store.plugin_dir / PID).exists()
    assert (PID in home.store.index()) is (before == BEFORE_INDEX)


def leftover(home, version="0.1.0", plugin_id=PID, end="abc"):
    """A hidden folder as a removal of `plugin_id` leaves it."""
    stage = home.store.plugin_dir / f".gone-{plugin_id}-{end}"
    folder = home.put(f"{plugin_id}-{version}", version, plugin_id, parent=home.tmp / "src")
    shutil.copytree(folder, stage / "old" / version)
    return stage


# R22, R28. Bug caught: after a kill between the move and the index the plugin cannot be removed, installed or
# updated, its files stay for ever, or `manage` reads what it was granted before its folder is back.
@pytest.mark.parametrize(
    ("change", "version"),
    [
        (lambda home: home.store.remove(PID), None),
        (lambda home: home.install("0.1.0", extra=OLD), "0.1.0"),
        (lambda home: home.store.update(PID, home.put("p", "0.2.0", extra=NEW)), "0.2.0"),
        (lambda home: manage.remove(home.store, PID, print).manifest.id, None),
        (lambda home: home.put("p", "0.2.0", extra=NEW) and ask(home, grants=ADDED), "0.2.0"),
    ],
    ids=["remove", "install", "update", "manage.remove", "manage.install"],
)
def test_a_listed_plugin_gets_its_folder_back_before_the_next_change(home, change, version):
    home.install("0.1.0", extra=OLD, server_granted=True)
    killed(home, BEFORE_INDEX)
    said = []
    home.store.notice = said.append
    change(home)
    assert leftovers(home) == [] and said == []
    if version is None:
        assert state(home) == ({}, {})
    else:
        assert home.store.get(PID).version == version
        assert os.listdir(home.store.plugin_dir / PID) == [version]


# R28. Bug caught: the files of a plugin that is no longer listed stay for ever, or the image that the killed removal
# did not drop runs the plugin that is installed next.
def test_what_is_left_of_a_plugin_that_is_not_listed_goes_with_the_next_change(home, monkeypatch):
    forgotten = []
    for change in ("remove", "install"):
        home.install("0.1.0", extra=OLD)
        killed(home, BEFORE_FILES)
        with monkeypatch.context() as m:
            m.setattr(isolation, "forget_image", lambda _s, p: forgotten.append(p.version))
            if change == "remove":
                with pytest.raises(ManifestError, match="is not installed"):
                    home.store.remove(PID)
                assert leftovers(home) == [] and forgotten == []
            else:
                home.install("0.1.0", extra=OLD)
                assert leftovers(home) == [] and forgotten == ["0.1.0"]


# R22. Bug caught: the change that puts the folder back fails, and takes it away again or leaves it broken.
def test_a_folder_that_was_put_back_stays_when_the_change_fails(home, monkeypatch):
    home.install("0.1.0", extra=OLD, server_granted=True)
    before = state(home)
    killed(home, BEFORE_INDEX)
    monkeypatch.setattr(store_mod.shutil, "copytree", no_space)
    with pytest.raises(OSError, match="No space"):
        home.store.update(PID, home.put("p", "0.2.0", extra=NEW))
    assert state(home) == before and leftovers(home) == []
    assert home.store.server_granted(home.store.get(PID))


# R22. Bug caught: of several hidden folders the first one comes back, with another version than the index has.
@pytest.mark.parametrize("ends", [("a", "b"), ("b", "a")])
def test_of_several_leftovers_the_one_with_the_listed_version_comes_back(home, monkeypatch, ends):
    home.install("0.1.0")
    shutil.rmtree(home.store.plugin_dir / PID)
    leftover(home, "0.1.0", end=ends[0])
    leftover(home, "0.0.9", end=ends[1])
    monkeypatch.setattr(store_mod.shutil, "copytree", no_space)
    with pytest.raises(OSError):
        home.store.update(PID, home.tmp / "src" / f"{PID}-0.0.9")
    assert home.store.get(PID).version == "0.1.0"
    assert os.listdir(home.store.plugin_dir / PID) == ["0.1.0"] and leftovers(home) == []


# NFR1. Bug caught: the files of another plugin are deleted, whose id only starts the same or differs in case, or a
# link is followed.
def test_what_belongs_to_another_id_and_behind_a_link_is_not_touched(home):
    home.install("0.1.0")
    others = {leftover(home, plugin_id=i) for i in (f"{PID}-x", f"{PID}.q", PID.upper(), "dev.t")}
    outside = home.tmp / "outside"
    (outside / "old" / "0.1.0").mkdir(parents=True)
    (home.store.plugin_dir / f".gone-{PID}-link").symlink_to(outside)
    shutil.rmtree(home.store.plugin_dir / PID)
    home.store.remove(PID)
    assert set(leftovers(home)) == others and all((p / "old" / "0.1.0" / "plugin.toml").is_file() for p in others)
    assert (outside / "old" / "0.1.0").is_dir()


# R28. Bug caught: a leftover that cannot be deleted, or put back, stops every later change, is said more than once,
# or is lost.
@pytest.mark.parametrize("listed", [True, False])
def test_a_leftover_that_cannot_be_settled_is_one_notice_and_stops_nothing(home, monkeypatch, listed):
    (home.install("0.1.0", extra=OLD).root / "stuck").write_text("x")
    killed(home, BEFORE_INDEX if listed else BEFORE_FILES)
    (left,) = leftovers(home)
    said = []

    def refusing(real, name):
        def call(path, *args, **kw):
            if os.path.basename(path) == name and (name == "stuck" or Path(path).parent == left):
                raise PermissionError(errno.EPERM, "Operation not permitted")
            return real(path, *args, **kw)

        return call

    home.put("p", "0.2.0", extra=NEW)
    # the notice about the old image is right too: the folder that names it is not back
    home.store.notice = lambda text: "old image" in text or said.append(text)
    if listed:
        monkeypatch.setattr(Path, "rename", refusing(Path.rename, "old"))
        home.store.update(PID, home.cat / "p")
    else:
        monkeypatch.setattr(os, "unlink", refusing(os.unlink, "stuck"))
        ask(home)
    monkeypatch.undo()
    assert home.store.get(PID).version == "0.2.0"
    assert (left / "old" / "0.1.0" / "stuck").is_file()
    assert len(said) == 1 and str(left) in said[0] and "Operation not permitted" in said[0]
