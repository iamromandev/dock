"""One checked change of the installed plugins (`manage.install`, `manage.approve`) on a real store. No container
runtime is needed: nothing is run, and dropping an old image is left out."""

from __future__ import annotations

import errno
import json
import os
import shutil
from pathlib import Path

import pytest
from manage.test_shelf import PID, Home, server

from hostkit import catalog, hubpins, isolation, manage, weights
from hostkit import store as store_mod
from hostkit.manifest import ManifestError

CAPS = '\n[capabilities]\npermissions = {}\nenv = {}\n'
OLD = CAPS.format('["network"]', '["DOCK_A"]') + server("one")
NEW = CAPS.format('["network", "llm"]', '["DOCK_A", "DOCK_B"]') + server("one")
ALL = ["perm:network", "perm:llm", "env:DOCK_A", "env:DOCK_B"]
ADDED = ["perm:llm", "env:DOCK_B"]
SHOWN = manage.Program("serve one", 2000)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "builtin_dir", lambda: None)
    monkeypatch.setattr(isolation, "forget_image", lambda *_a: None)
    made = Home(tmp_path)
    made.configure(made.cat)
    return made


def ask(home, version="0.2.0", grants=ALL, allowed=None, plugin_id=PID):
    return manage.install(home.store, plugin_id, version, list(grants), allowed, home.warnings.append)


def state(home):
    """The index and every installed file with its text: equal before and after means that nothing changed."""
    root = home.store.plugin_dir
    return home.store.index(), {str(p.relative_to(root)): p.read_text() for p in root.rglob("*") if p.is_file()}


# AC14, AC16. Bug caught: a right request is refused, more or less is installed than was shown, a program is approved
# that nobody allowed, or another dock home's `clean` may delete what the plugin pins.
@pytest.mark.parametrize("allowed", [None, SHOWN])
def test_a_right_request_installs_exactly_what_was_shown(home, allowed):
    home.put("p", "0.2.0", extra=NEW)
    old, new = ask(home, grants=[*reversed(ALL), ALL[0]], allowed=allowed)
    installed = home.store.get(PID)
    assert (old, new.version, installed.version) == (None, "0.2.0", "0.2.0")
    assert sorted(manage.asks(installed, None, home.store)) == sorted(ALL)
    assert home.store.server_granted(installed) is (allowed is not None)
    assert hubpins.record_path(weights.HUB, home.store.home).is_file()


# AC14, AC16, NFR1. Bug caught: something else than what the user read is installed or approved.
@pytest.mark.parametrize("installed", [False, True])
def test_a_request_that_is_not_what_the_catalog_has_changes_nothing(home, installed):
    if installed:
        home.install("0.1.0", extra=OLD, server_granted=True)
    home.put("p", "0.2.0", extra=NEW)
    right = ADDED if installed else ALL
    before = state(home)
    for wrong in (
        {"version": "0.1.0"},
        {"version": "0.3.0"},
        {"grants": right[1:]},
        {"grants": [*right, "perm:fs:read:in"]},
        {"grants": [*right, "server:serve one :2000"]},
        {"grants": ALL if installed else ADDED},
        {"allowed": manage.Program("serve two", 2000)},
        {"allowed": manage.Program("serve one", 2001)},
    ):
        with pytest.raises(manage.Stale):
            ask(home, **{"grants": right, **wrong})
        assert state(home) == before, wrong


# AC13, NFR1. Bug caught: an id is used as a path, or one of several copies is picked for the user.
def test_only_an_id_that_the_catalog_has_once_is_installed(home):
    folder = home.put("p", "0.2.0")
    home.put("twice-a", "0.2.0", "dev.t.twice")
    home.put("twice-b", "0.2.0", "dev.t.twice")
    home.install("0.2.0", "dev.t.same")
    home.put("same", "0.2.0", "dev.t.same")
    before = state(home)
    for plugin_id in ("dev.t.none", "../x", "p", "../cat/p", str(folder), ""):
        with pytest.raises(manage.Unknown):
            ask(home, grants=[], plugin_id=plugin_id)
    with pytest.raises(ManifestError, match="several catalog folders") as several:
        ask(home, grants=[], plugin_id="dev.t.twice")
    assert not isinstance(several.value, manage.Stale | manage.Unknown) and str(home.tmp) not in str(several.value)
    with pytest.raises(manage.Stale):  # there is nothing newer any more: another client was faster
        ask(home, grants=[], plugin_id="dev.t.same")
    assert state(home) == before


def newer(home):
    home.store.install(home.put("later", "0.3.0", extra=OLD, parent=home.tmp / "src"))


# R16. Bug caught: what `shelf` read is trusted, so a plugin that changed since then, or an install by somebody else, is
# installed over what the user was shown.
@pytest.mark.parametrize(
    "change",
    [
        lambda home: home.put("p", "0.2.0", extra=NEW.replace('"llm"', '"llm", "fs:read:in"')),
        lambda home: home.put("p", "0.2.1", extra=NEW),
        lambda home: home.put("p", "0.2.0", "dev.t.other", extra=NEW),
        lambda home: home.put("p", "0.2.0", extra=NEW.replace('"one"', r'"on\u202ee"')),
        newer,
    ],
    ids=["grant", "version", "id", "unprintable", "installed meanwhile"],
)
def test_the_private_copy_is_checked_not_what_the_catalog_said_before(home, monkeypatch, change):
    home.install("0.1.0", extra=OLD)
    home.put("p", "0.2.0", extra=NEW)
    real, after = manage.shelf, []

    def then_changed(store, warn):
        found = real(store, warn)
        change(home)
        after.append(state(home))
        return found

    monkeypatch.setattr(manage, "shelf", then_changed)
    with pytest.raises(manage.Stale):
        ask(home, grants=ADDED)
    assert state(home) == after[0]


# NFR1. Bug caught: the catalog's folder is installed instead of the private copy that was checked, so a permission that
# is added right after the check is installed unseen.
@pytest.mark.parametrize("installed", [False, True])
def test_a_catalog_that_changes_after_the_check_does_not_change_what_is_installed(home, monkeypatch, installed):
    if installed:
        home.install("0.1.0", extra=OLD)
    home.put("p", "0.2.0", extra=NEW)
    real = manage._newer

    def then_changed(version, entry):
        home.put("p", "0.2.0", extra=NEW.replace('"llm"', '"llm", "fs:read:in"'))
        return real(version, entry)

    monkeypatch.setattr(manage, "_newer", then_changed)
    ask(home, grants=ADDED if installed else ALL)
    assert "fs:read:in" in Path(home.cat / "p" / "plugin.toml").read_text()
    assert sorted(manage.asks(home.store.get(PID), None, home.store)) == sorted(ALL)


# R18, AC16. Bug caught: an update takes back an approval that still fits, or carries it over to another command.
@pytest.mark.parametrize(("args", "kept"), [("one", True), ("two", False)])
def test_an_update_without_a_program_keeps_only_an_approval_of_the_same_command(home, args, kept):
    home.install("0.1.0", extra=OLD, server_granted=True)
    home.put("p", "0.2.0", extra=NEW.replace('"one"', f'"{args}"'))
    old, new = ask(home, grants=ADDED)
    assert (old, new.version) == ("0.1.0", "0.2.0")
    assert home.store.server_granted(home.store.get(PID)) is kept


# R16. Bug caught: the list and the install read a broken or old install differently, so its right update is refused.
@pytest.mark.parametrize(
    ("damage", "grants"),
    [(lambda text: "not [ toml", ALL), (lambda text: text.replace('api_version = "2"', 'api_version = "1"'), ADDED)],
)
def test_an_install_that_no_longer_loads_is_updated_by_what_the_list_said(home, damage, grants):
    manifest = home.install("0.1.0", extra=OLD).root / "plugin.toml"
    manifest.write_text(damage(manifest.read_text()))
    home.put("p", "0.2.0", extra=NEW)
    assert ask(home, grants=grants)[0] == "0.1.0"
    assert home.store.get(PID).version == "0.2.0"


def no_space(*_a, **_k):
    raise OSError(errno.ENOSPC, "No space left on device")


def half_a_copy(src, dst, **_k):
    (dst / "half").mkdir(parents=True)
    no_space()


# AC19, R22. Bug caught: a failed change leaves a half copied version, an index without its plugin, or no approval.
@pytest.mark.parametrize("installed", [False, True])
@pytest.mark.parametrize("fails", ["copy", "index"])
def test_a_change_that_fails_leaves_what_was_installed(home, monkeypatch, installed, fails):
    if installed:
        home.install("0.1.0", extra=OLD, server_granted=True)
    home.put("p", "0.2.0", extra=NEW)
    before = state(home)
    if fails == "index":
        monkeypatch.setattr(home.store, "_save_index", no_space)
    else:
        real = shutil.copytree
        monkeypatch.setattr(
            store_mod.shutil,
            "copytree",
            lambda src, dst, **k: (half_a_copy if home.store.home in dst.parents else real)(src, dst, **k),
        )
    with pytest.raises(OSError, match="No space"):
        ask(home, grants=ADDED if installed else ALL, allowed=SHOWN)
    monkeypatch.undo()
    assert state(home) == before
    if installed:
        assert home.store.server_granted(home.store.get(PID))


# R22. Bug caught: a reinstall whose index cannot be written has replaced the files of a plugin already.
def test_a_reinstall_whose_index_cannot_be_written_keeps_the_old_files(home, monkeypatch):
    home.install("0.1.0", extra=OLD, server_granted=True)
    before = state(home)
    again = home.put("again", "0.1.0", extra=NEW, parent=home.tmp / "src")
    monkeypatch.setattr(home.store, "_save_index", no_space)
    with pytest.raises(OSError, match="No space"):
        home.store.install(again)
    assert state(home) == before


def interrupt_after(monkeypatch, method, target):
    """Ctrl-C right after the first `Path.<method>` to a path named `target` was carried out."""
    real, done = getattr(Path, method), []

    def then_interrupted(path, to):
        result = real(path, to)
        if Path(to).name == target and not done:
            done.append(to)
            raise KeyboardInterrupt
        return result

    monkeypatch.setattr(Path, method, then_interrupted)


# R22. Bug caught: a Ctrl-C at the wrong moment leaves an index that names files which were rolled back, or removes the
# old files of a version that is installed again.
@pytest.mark.parametrize(
    ("installed", "version", "method", "target"),
    [
        (False, "0.2.0", "replace", "index.json"),
        (True, "0.2.0", "replace", "index.json"),
        (True, "0.1.0", "rename", "old"),
    ],
    ids=["first install", "update", "same version"],
)
def test_an_interrupted_install_keeps_the_files_and_the_index_together(
    home, monkeypatch, installed, version, method, target
):
    if installed:
        home.install("0.1.0", extra=OLD, server_granted=True)
    folder = home.put("p", version, extra=NEW)
    before = state(home), home.store.index_path.exists()
    interrupt_after(monkeypatch, method, target)
    with pytest.raises(KeyboardInterrupt):
        home.store.update(PID, folder) if installed else home.store.install(folder)
    monkeypatch.undo()
    assert (state(home), home.store.index_path.exists()) == before


# R22. Bug caught: an index that cannot be put back hides why the install ended, or keeps the old files from coming back.
def test_an_index_that_cannot_be_put_back_is_said_and_the_files_still_are(home, monkeypatch):
    home.install("0.1.0", extra=OLD)
    folder = home.put("p", "0.1.0", extra=NEW)
    files, said = state(home)[1], []
    home.store.notice = said.append
    interrupt_after(monkeypatch, "replace", "index.json")
    monkeypatch.setattr(home.store, "_put_index_back", no_space, raising=False)
    with pytest.raises(KeyboardInterrupt):
        home.store.install(folder)
    assert state(home)[1] == files
    assert len(said) == 1 and "No space left" in said[0]


# Bug caught: on a disk that ignores case, as on macOS, the plugin is written into the folder of another one.
def test_an_id_that_differs_from_an_installed_one_only_in_case_is_refused(home):
    home.install("0.1.0", "dev.t.dm")
    folder = home.put("upper", "0.1.0", "dev.t.DM")
    before = state(home)
    with pytest.raises(ManifestError, match=r"dev\.t\.DM.*dev\.t\.dm"):
        home.store.install(folder)
    assert state(home) == before and os.listdir(home.store.plugin_dir) == ["dev.t.dm"]
    home.install("0.1.0", "dev.t.dm")  # the same id again
    home.store.update("dev.t.dm", home.put("dm", "0.2.0", "dev.t.dm"))
    assert home.store.get("dev.t.dm").version == "0.2.0"


# AC17, R19. Bug caught: the approval needs a reinstall, or another command or port than the shown one is approved.
def test_an_installed_program_is_approved_as_shown_without_a_reinstall(home):
    home.install("0.1.0", extra=OLD)
    home.install("0.1.0", "dev.t.plain")
    index, files = state(home)
    for wrong in (manage.Program("serve two", 2000), manage.Program("serve one", 2001)):
        with pytest.raises(manage.Stale):
            manage.approve(home.store, PID, wrong)
    with pytest.raises(manage.Stale):  # it has no program at all
        manage.approve(home.store, "dev.t.plain", SHOWN)
    with pytest.raises(manage.Unknown):
        manage.approve(home.store, "dev.t.none", SHOWN)
    assert state(home) == (index, files)
    assert manage.approve(home.store, PID, SHOWN).version == "0.1.0"
    assert home.store.server_granted(home.store.get(PID))
    index[PID]["server_granted"] = home.store.get(PID).server.key()
    assert state(home) == (index, files)


# R19. Bug caught: the app is told to ask again for ever, since the cleaned command it shows can never match.
def test_an_installed_program_with_a_hidden_character_is_refused_with_its_own_reason(home):
    home.install("0.1.0", extra=server("x\u202ey"))
    before = state(home)
    for command in ("serve x\ufffdy", "serve 'x\u202ey'"):
        with pytest.raises(ManifestError) as e:
            manage.approve(home.store, PID, manage.Program(command, 2000))
        assert str(e.value) == "its command has unprintable characters; approve it in a terminal"
        assert not isinstance(e.value, manage.Stale)
    assert state(home) == before


# R19. Bug caught: the store approves whatever key it is given, so a plugin updated in between starts another program.
def test_the_store_approves_only_the_command_that_is_installed(home):
    home.install("0.1.0", extra=OLD)
    before = json.dumps(home.store.index())
    with pytest.raises(ManifestError):
        home.store.approve_server(PID, "serve two :2000")
    assert json.dumps(home.store.index()) == before
