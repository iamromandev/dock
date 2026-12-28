"""One checked change of the installed plugins (`manage.install`, `manage.approve`) on a real store. No container
runtime is needed: nothing is run, and dropping an old image is left out."""

from __future__ import annotations

import contextlib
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


def broken_disk(*_a, **_k):
    raise OSError(errno.EIO, "Input/output error")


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


def leftovers(home):
    """The hidden folders that a removal keeps a plugin's files in until they are deleted."""
    return [p for p in home.store.plugin_dir.iterdir() if p.name.startswith(".")]


# AC24, R28. Bug caught: a removal leaves the folder (one without write permission cannot be moved on macOS), the image, the
# approval or the own program, takes the plugin's data with it, or reads what the plugin was granted only when it is gone.
def test_a_removed_plugin_leaves_only_its_data(home, monkeypatch):
    installed = home.install("0.1.0", extra=OLD, server_granted=True)
    kept = home.store.data_dir(PID) / "model.bin"
    kept.write_text("weights")
    (installed.root / "plugin.toml").chmod(0o400)
    for folder in (installed.root, installed.root.parent):
        folder.chmod(0o500)
    stopped, forgotten = [], []
    monkeypatch.setattr(store_mod.server, "stop", lambda _s, pid: stopped.append((pid, installed.root.is_dir())))
    monkeypatch.setattr(isolation, "forget_image", lambda _s, m: forgotten.append((m.id, m.version)))
    gone = manage.remove(home.store, PID, home.warnings.append)
    assert (gone.version, gone.allowed) == ("0.1.0", True)
    assert gone.manifest is not None and manage.asks(gone.manifest, None, home.store) == ["perm:network", "env:DOCK_A"]
    assert home.store.index() == {} and list(home.store.plugin_dir.iterdir()) == []
    assert (stopped, forgotten) == ([(PID, True)], [(PID, "0.1.0")])
    assert kept.read_text() == "weights"
    assert hubpins.record_path(weights.HUB, home.store.home).is_file()
    again = home.install("0.1.0", extra=OLD)
    assert not home.store.server_granted(again)


# R15, NFR1. Bug caught: an id from a client is used as a path before it was looked up.
def test_only_an_id_that_is_installed_is_removed(home):
    home.install("0.1.0")
    before = state(home)
    for plugin_id in ("dev.t.none", "", ".", "..", f"../plugin/{PID}", str(home.store.plugin_dir / PID)):
        with pytest.raises(manage.Unknown):
            manage.remove(home.store, plugin_id, home.warnings.append)
    assert state(home) == before


# AC25, R28. Bug caught: a folder that cannot be removed is emptied first, so the plugin is listed but no longer loads.
def test_a_plugin_whose_folder_cannot_be_moved_stays_as_it_was(home):
    home.install("0.1.0", extra=OLD, server_granted=True)
    before = state(home)
    home.store.plugin_dir.chmod(0o500)
    try:
        with pytest.raises(ManifestError) as e:
            home.store.remove(PID)
    finally:
        home.store.plugin_dir.chmod(0o700)
    assert str(e.value).startswith(f"cannot remove {home.store.plugin_dir / PID}: ")
    assert state(home) == before and leftovers(home) == []
    assert home.store.server_granted(home.store.get(PID))


# AC25, R28. Bug caught: the first file that cannot be deleted keeps all the others, or it is told as a failed
# removal, more than once, or not at all.
def test_files_that_cannot_be_deleted_are_named_once_and_all_others_go(home, monkeypatch):
    root = home.install("0.1.0", extra=OLD).root
    for name in ("a", "b", "c"):
        (root / name).mkdir()
        for file in ("1", "stuck", "z"):
            (root / name / file).write_text("x")
        (root / name).chmod(0o500)
    said, real = [], os.unlink

    def unlink(path, **kw):
        if os.path.basename(path) == "stuck":
            raise PermissionError(errno.EPERM, "Operation not permitted", path)
        real(path, **kw)

    home.store.notice = said.append
    monkeypatch.setattr(os, "unlink", unlink)
    home.store.remove(PID)
    monkeypatch.undo()
    (left,) = leftovers(home)
    assert home.store.index() == {} and not (home.store.plugin_dir / PID).exists()
    assert {p.name for p in left.rglob("*") if p.is_file()} == {"stuck"}
    assert len(list(left.rglob("stuck"))) == 3
    assert len(said) == 1 and str(left) in said[0] and "Operation not permitted" in said[0]


# R28. Bug caught: the image is dropped only after the files, or an interrupt in one of the two skips the other or
# is swallowed.
@pytest.mark.parametrize("ends", [None, "image", "files"])
def test_the_image_goes_before_the_files_and_an_interrupt_skips_neither(home, monkeypatch, ends):
    home.install("0.1.0", extra=OLD)
    (home.store.plugin_dir / PID / "0.1.0" / "more").write_text("x")
    done, real = [], os.unlink

    def forget(*_a):
        done.append("image")
        if ends == "image":
            raise KeyboardInterrupt

    def unlink(path, **kw):
        if "files" not in done:
            done.append("files")
            if ends == "files":
                raise KeyboardInterrupt
        real(path, **kw)

    monkeypatch.setattr(isolation, "forget_image", forget)
    monkeypatch.setattr(os, "unlink", unlink)
    with pytest.raises(KeyboardInterrupt) if ends else contextlib.nullcontext():
        home.store.remove(PID)
    monkeypatch.undo()
    assert done == ["image", "files"] and home.store.index() == {}
    assert bool(leftovers(home)) is (ends == "files")


def fill_the_disk(home, monkeypatch, at, code=errno.ENOSPC):
    """The step `at` of a removal finds no space for as long as the plugin's files are there."""
    owner, name = {
        "folder": (store_mod.tempfile, "mkdtemp"),
        "move": (Path, "rename"),
        "index": (home.store, "_save_index"),
    }[at]
    real = getattr(owner, name)

    def full(*args, **kw):
        if os.path.lexists(home.store.plugin_dir / PID) or any(home.store.plugin_dir.rglob("plugin.toml")):
            raise OSError(code, "No space left on device")
        return real(*args, **kw)

    monkeypatch.setattr(owner, name, full)


# AC25, R28. Bug caught: on a full disk nothing can be removed, although removing is what makes room.
@pytest.mark.parametrize(
    ("at", "code"),
    [("folder", errno.ENOSPC), ("move", errno.ENOSPC), ("index", errno.ENOSPC), ("index", errno.EDQUOT)],
)
def test_a_plugin_is_removed_on_a_full_disk(home, monkeypatch, at, code):
    home.install("0.1.0", extra=OLD)
    fill_the_disk(home, monkeypatch, at, code)
    home.store.remove(PID)
    assert home.store.index() == {} and list(home.store.plugin_dir.iterdir()) == []


# R28, NFR1. Bug caught: on a full disk, where the files go without being moved first, a link is followed.
def test_a_linked_folder_loses_only_the_link_on_a_full_disk(home, monkeypatch):
    home.install("0.1.0", extra=OLD)
    outside = home.tmp / "outside"
    (home.store.plugin_dir / PID).rename(outside)
    (home.store.plugin_dir / PID).symlink_to(outside)
    fill_the_disk(home, monkeypatch, "move")
    home.store.remove(PID)
    assert (outside / "0.1.0" / "plugin.toml").is_file()
    assert home.store.index() == {} and list(home.store.plugin_dir.iterdir()) == []


# R28. Bug caught: a plugin whose files are gone and whose index entry is not is told as removed.
def test_an_index_that_still_cannot_be_written_on_a_full_disk_is_an_error(home, monkeypatch):
    home.install("0.1.0", extra=OLD)
    monkeypatch.setattr(home.store, "_save_index", no_space)
    with pytest.raises(ManifestError, match=r"files of dev\.t\.p are deleted.*still listed.*No space left"):
        home.store.remove(PID)
    monkeypatch.undo()
    assert list(home.store.plugin_dir.iterdir()) == []
    home.store.remove(PID)  # and it can be tried again
    assert home.store.index() == {}


# NFR1. Bug caught: an index entry that is no plain name moves or deletes a folder outside the plugins.
def test_an_index_entry_that_leaves_the_plugin_folder_is_refused(home):
    home.install("0.1.0")
    index = home.store.index()
    home.store._save_index({"../data": index[PID]})
    (home.store.data_root / "model.bin").write_text("weights")
    with pytest.raises(ManifestError, match="not a plain name"):
        home.store.remove("../data")
    assert (home.store.data_root / "model.bin").read_text() == "weights"
    assert list(home.store.index()) == ["../data"]


# R22, R28. Bug caught: an index that cannot be read counts as one without the plugin: its files are deleted.
@pytest.mark.parametrize("fails", [broken_disk, no_space])
def test_no_file_is_deleted_while_the_index_cannot_be_read(home, monkeypatch, fails):
    home.install("0.1.0", extra=OLD)
    files = state(home)[1]

    def damaged(_idx):
        home.store.index_path.write_text("{")
        fails()

    monkeypatch.setattr(home.store, "_save_index", damaged)
    with pytest.raises(OSError):
        home.store.remove(PID)
    home.store.index_path.write_text("{}")
    assert state(home)[1] == files and leftovers(home) == []


# R22, R28. Bug caught: a removal that ends in the middle leaves a listed plugin without files, or files of a plugin that is
# not listed.
@pytest.mark.parametrize(
    ("ends", "error", "removed"),
    [
        (lambda m, _home: interrupt_after(m, "rename", "old"), KeyboardInterrupt, False),
        (lambda m, home: m.setattr(home.store, "_save_index", broken_disk), OSError, False),
        (lambda m, _home: interrupt_after(m, "replace", "index.json"), KeyboardInterrupt, True),
    ],
    ids=["interrupted after the move", "index not written", "interrupted after the index"],
)
def test_a_removal_that_ends_in_the_middle_keeps_the_files_and_the_index_together(
    home, monkeypatch, ends, error, removed
):
    home.install("0.1.0", extra=OLD, server_granted=True)
    before = state(home)
    ends(monkeypatch, home)
    with pytest.raises(error):
        home.store.remove(PID)
    monkeypatch.undo()
    assert state(home) == (({}, {}) if removed else before)
    assert leftovers(home) == []


# R28. Bug caught: files that cannot be put back are deleted with the hidden folder they were moved to.
def test_files_that_cannot_be_put_back_are_kept_and_named(home, monkeypatch):
    home.install("0.1.0", extra=OLD)
    said, real = [], Path.rename
    home.store.notice = said.append
    monkeypatch.setattr(home.store, "_save_index", broken_disk)
    monkeypatch.setattr(Path, "rename", lambda path, to: broken_disk() if path.name == "old" else real(path, to))
    with pytest.raises(OSError, match="Input/output"):
        home.store.remove(PID)
    (left,) = leftovers(home)
    assert (left / "old" / "0.1.0" / "plugin.toml").is_file()
    assert len(said) == 1 and str(left / "old") in said[0]
