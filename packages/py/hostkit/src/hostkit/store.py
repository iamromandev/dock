"""The local plugin store under $DOCK_HOME (default ~/.dock).

plugin/<id>/<version>/    installed plugin files
plugin/.gone-<id>-*/      the files of a plugin that is being removed (Store.settle)
index.json                cached manifests -> command lookup without spawning anything
index.lock                held while the installed plugins change (Store.changing)
data/<id>/                each plugin's private data dir
logs/<id>.log             each plugin's stderr
history                   shell input history
config.toml               optional; [container] runtime names the container runtime (else docker, then podman),
                          [shell] idle_timeout sets the idle stop (seconds), [mesh] weights_timeout bounds the
                          copy of plugin weights from a peer before a server starts (seconds, 0 = off),
                          [mesh] jobs_dir is where jobs sent by peers are kept (default <home>-jobs, next to the
                          dock home: dock refuses to mount a folder inside it)
"""

from __future__ import annotations

import errno
import fcntl
import functools
import json
import os
import shutil
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from hostkit import catalog, isolation, kit, server
from hostkit.manifest import Manifest, ManifestError, NotAContainerPlugin, check_removed_tables
from hostkit.notice import default_notice

LOCK_WAIT = 30.0  # seconds a change of the installed plugins waits for its turn


_GONE = ".gone-"  # begins the folder that holds a plugin while it is removed; no plugin id starts with "."


class StoreBusy(ManifestError):
    """Another process or thread kept the installed plugins locked for too long; nothing was changed."""

    def __init__(self):
        super().__init__("another change of the installed plugins is under way; try again")


def child(root: Path, name: str, what: str) -> Path:
    """`root/name`, refusing a name that is not a plain single component (so never outside `root`)."""
    path = root / name
    if name in ("", ".", "..") or Path(name).name != name or path.parent != root:
        raise ManifestError(f"{what} '{name}' is not a plain name and would leave {root}")
    return path


def _refuse_escaping_symlinks(root: Path, ignore) -> None:
    """Refuse a plugin folder holding a symlink that points outside it: a copy would hand over the host file."""
    real_root = Path(os.path.realpath(root))
    for here, dirs, files in os.walk(root):  # os.walk does not descend into symlinked folders
        skipped = ignore(here, dirs + files)
        dirs[:] = [d for d in dirs if d not in skipped]
        for name in dirs + [f for f in files if f not in skipped]:
            entry = Path(here, name)
            if entry.is_symlink() and not Path(os.path.realpath(entry)).is_relative_to(real_root):
                raise ManifestError(
                    f"{root}: symlink {entry.relative_to(root)} points outside the plugin folder "
                    f"({os.readlink(entry)}); plugin folders must hold their files, not links to the host"
                )


# The Dockerfile builds from the installed folder, so a plugin keeps all its sources.
_IGNORE = shutil.ignore_patterns(
    ".git", "__pycache__", "node_modules", "target", ".venv"
)  # target: a Rust build's output; .venv: a uv environment


def _copy_plugin(root: Path, dest: Path) -> None:
    """Copy a plugin folder to `dest`; links stay links (never followed) and an escaping link is refused first."""
    _refuse_escaping_symlinks(root, _IGNORE)  # before anything is written
    shutil.copytree(root, dest, ignore=_IGNORE, symlinks=True)


def _refuse_own_kit(manifest: Manifest, allow_copy: bool = False) -> None:
    """A plugin that declares the kit must not ship one: dock adds it, so the two cannot drift.

    allow_copy: a staged copy already holds the kit dock added; that exact copy is accepted.
    """
    own = manifest.root / kit.KIT
    if manifest.kit and os.path.lexists(own) and not (allow_copy and kit.is_kit_copy(own)):
        raise ManifestError(f"{own}: remove it; dock adds the kit when it installs the plugin")


@contextmanager
def staged(src: Path) -> Iterator[Path]:
    """A private copy of the plugin folder `src`, removed on exit.

    What the user approves is read from the copy and installed from the copy, so a change to `src` in between
    cannot add anything. The copy lives outside $DOCK_HOME: a declined install leaves the store untouched.
    """
    manifest = Manifest.load(src)  # the same errors as an install: no manifest, a broken one
    root = manifest.root
    _refuse_own_kit(manifest)
    stage = Path(tempfile.mkdtemp(prefix="dock-stage-"))  # mode 0700
    try:
        copy = stage / "plugin"
        _copy_plugin(root, copy)
        if manifest.kit:
            kit.add_kit(copy)  # what is approved and built is what is installed
        yield copy
    finally:
        _make_writable(stage)  # a read-only plugin file or folder would stop the removal
        shutil.rmtree(stage, ignore_errors=True)  # never follows a link


def _make_writable(path: Path) -> None:
    """Give the owner access to a folder tree so it can be listed, deleted or replaced.

    Symlinks are never followed (not even `path` itself): a link could lead outside the store.
    """
    if path.is_symlink() or not path.exists():
        return
    mode = path.stat().st_mode
    if path.is_dir():
        path.chmod(mode | 0o700)  # read and search too: a folder that cannot be listed cannot be emptied
        for entry in path.iterdir():
            _make_writable(entry)
    else:
        path.chmod(mode | 0o200)


def _delete(path: Path) -> Exception | None:
    """Delete a file, a link or a folder tree as far as possible; why something is left, if anything is.

    Links are deleted, never followed, not even `path` itself."""
    failed: list[Exception] = []
    if path.is_dir() and not path.is_symlink():
        _open_folders(path)
        shutil.rmtree(path, onexc=lambda _call, _path, e: failed.append(e))  # goes on after each
    else:
        try:
            path.unlink(missing_ok=True)
        except OSError as e:
            failed.append(e)
    return failed[0] if failed and os.path.lexists(path) else None


def _open_folders(path: Path) -> None:
    """Give the owner access to every folder of a tree, to empty it; where that fails, deleting says why."""
    with suppress(OSError):
        path.chmod(path.stat().st_mode | 0o700)
    for here, dirs, _files in os.walk(path):  # each folder is opened before os.walk goes into it
        for folder in (Path(here, name) for name in dirs):
            with suppress(OSError):
                if not folder.is_symlink():
                    folder.chmod(folder.stat().st_mode | 0o700)


def _disk_full(e: BaseException) -> bool:
    cause = e.__cause__ if isinstance(e, ManifestError) else e
    return isinstance(cause, OSError) and cause.errno in (errno.ENOSPC, errno.EDQUOT)


def _in_turn(method):
    """A method of Store that runs whole inside `changing()`."""

    @functools.wraps(method)
    def locked(self, *args, **kwargs):
        with self.changing():
            return method(self, *args, **kwargs)

    return locked


class Store:
    def __init__(self, home: Path | None = None, notice: Callable[[str], None] | None = None):
        self.home = Path(
            os.path.abspath(home or os.environ.get("DOCK_HOME") or Path.home() / ".dock")
        )  # never relative: it is mounted
        self.plugin_dir = self.home / "plugin"
        self.data_root = self.home / "data"
        self.logs_dir = self.home / "logs"
        self.index_path = self.home / "index.json"
        self.history_path = self.home / "history"
        self._warned_idle_timeout = False
        # .depth: how often this thread is inside changing(); .settled: see settle()
        self._turn = threading.local()
        self.notice = notice or default_notice  # every line the core says to the user
        self.dirs = None  # paths.Dirs, set by main() once the in/out folders are resolved
        for d in (self.plugin_dir, self.data_root, self.logs_dir):
            d.mkdir(parents=True, exist_ok=True)

    # index ---------------------------------------------------------------
    def index(self) -> dict:
        if not self.index_path.exists():
            return {}
        return json.loads(self.index_path.read_text(encoding="utf-8"))

    def _save_index(self, idx: dict) -> None:
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(idx, indent=2), encoding="utf-8")
        tmp.replace(self.index_path)

    def _put_index_back(self, before: bytes | None) -> None:
        """Undo what a failed change wrote; `before` is the index file as it was, None when there was none."""
        if before is None:
            self.index_path.unlink(missing_ok=True)
        elif self.index_path.read_bytes() != before:
            tmp = self.index_path.with_suffix(".tmp")
            tmp.write_bytes(before)
            tmp.replace(self.index_path)

    @contextmanager
    def changing(self) -> Iterator[None]:
        """Held from the first read of the index to its last write, so that no two changes lose each other: neither
        of two processes nor of two threads, since each opens the lock file itself. A thread may enter it again.

        StoreBusy after LOCK_WAIT seconds. Never held while a user is asked something."""
        depth = getattr(self._turn, "depth", 0)
        if depth:
            self._turn.depth = depth + 1
            try:
                yield
            finally:
                self._turn.depth = depth
            return
        fd = os.open(self.home / "index.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            end = time.monotonic() + LOCK_WAIT
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        raise StoreBusy from None
                    time.sleep(0.05)
            self._turn.depth, self._turn.settled = 1, {}
            try:
                yield
            finally:
                self._turn.depth = 0
        finally:
            os.close(fd)  # releases the lock

    # install / remove ----------------------------------------------------
    @_in_turn
    def install(self, src: Path, server_granted: bool = False) -> Manifest:
        manifest = Manifest.load(src)
        dest = child(child(self.plugin_dir, manifest.id, "plugin id"), manifest.version, "plugin version")
        _refuse_own_kit(manifest, allow_copy=True)  # before anything is replaced
        _refuse_escaping_symlinks(manifest.root, _IGNORE)
        for other in self.index():
            if other != manifest.id and other.casefold() == manifest.id.casefold():
                raise ManifestError(  # on a disk that ignores case they would share one folder
                    f"{manifest.id} differs only in upper and lower case from the installed {other}; remove that first"
                )
        cut_off = self.settle(manifest.id)
        plugin_root = dest.parent
        if plugin_root.is_symlink():
            raise ManifestError(f"{plugin_root} is a symlink; not installing through it")
        plugin_root.mkdir(parents=True, exist_ok=True)
        # Copy, then swap, in a private hidden folder beside dest (versions cannot start with "."): a failure
        # leaves the old install as it was, and a link at dest is moved aside, never followed.
        stage = Path(tempfile.mkdtemp(dir=plugin_root, prefix=".new-"))
        try:
            new, old = stage / "new", stage / "old"
            _copy_plugin(manifest.root, new)
            if Manifest.load(new).kit and not os.path.lexists(new / kit.KIT):
                kit.add_kit(new)
            replaces = os.path.lexists(dest)
            index_before = self.index_path.read_bytes() if self.index_path.exists() else None
            try:
                if replaces:
                    dest.rename(old)
                new.rename(dest)
                installed = Manifest.load(dest)
                idx = self.index()
                reinstall = installed.id in idx  # a first install has no image of its own to go stale
                idx[installed.id] = {
                    "version": installed.version,
                    "path": str(dest),
                    "description": installed.description,
                    "commands": {c.name: c.summary for c in installed.commands},
                    "keywords": {c.name: c.keywords for c in installed.commands if c.keywords},
                }
                if server_granted and installed.server:  # the key, not a flag: another command line is another grant
                    idx[installed.id]["server_granted"] = installed.server.key()
                self._save_index(idx)
            except BaseException:  # the files and the index change together or not at all
                try:
                    self._put_index_back(index_before)
                except Exception as e:  # the files must still come back, and the first error is the one to tell
                    self.notice(f"dock: could not put {self.index_path} back: {e}")
                finally:
                    moved = os.path.lexists(old)
                    if os.path.lexists(dest) and (moved or not replaces):  # else dest still is the old install
                        dest.rename(stage / "failed")
                    if moved:
                        old.rename(dest)
                raise
        finally:
            _make_writable(stage)  # a read-only old install would stop the removal
            shutil.rmtree(stage, ignore_errors=True)  # never follows a link
        if reinstall or cut_off:  # a removal that was cut off may have left its image
            isolation.forget_image(self, installed)
        return installed

    @_in_turn
    def update(self, plugin_id: str, folder: Path, server_granted: bool = False) -> tuple[str, Manifest]:
        """Install `folder` over the installed plugin, then drop the old version's folder and image.

        The old folder goes only after the index names the new version; a failed install changes nothing.
        """
        self.settle(plugin_id)
        entry = self.index().get(plugin_id)
        if entry is None:  # removed while this change waited for its turn
            raise ManifestError(f"{plugin_id} is not installed")
        old_version = entry["version"]
        plugin_root = child(self.plugin_dir, plugin_id, "plugin id")
        if plugin_root.is_symlink():
            raise ManifestError(f"{plugin_root} is a symlink; not updating through it")
        old_dir = child(plugin_root, old_version, "plugin version")
        try:
            old_manifest = Manifest.load(Path(entry["path"]), any_api=True)
        except (ManifestError, OSError, KeyError) as e:
            old_manifest = None
            self.notice(
                f"dock: old image dock/{plugin_id}:{old_version} was not removed: "
                f"could not read the old manifest ({e})"
            )
        try:
            new_dir = child(plugin_root, Manifest.load(folder).version, "plugin version")
        except ManifestError:
            new_dir = None  # install reports it
        new_existed = new_dir is not None and os.path.lexists(new_dir)
        was_granted = old_manifest is not None and self.server_granted(old_manifest)
        try:
            manifest = self.install(folder, server_granted)  # ManifestError: nothing was changed
        except ManifestError, OSError:
            if new_dir is not None and not new_existed and new_dir.is_dir() and not new_dir.is_symlink():
                _make_writable(new_dir)
                shutil.rmtree(new_dir, ignore_errors=True)  # a half-copied folder
            raise
        old_key = old_manifest.server.key() if old_manifest is not None and old_manifest.server else None
        new_key = manifest.server.key() if manifest.server else None
        if old_manifest is None or old_key != new_key or (was_granted and not self.server_granted(manifest)):
            self._stop_server(
                plugin_id
            )  # another command line, or no approval: the old one must not keep running
        if old_dir != child(plugin_root, manifest.version, "plugin version"):
            if Path(os.path.abspath(entry["path"])) != old_dir:
                self.notice(f"dock: left {entry['path']} in place: it is not {old_dir}")
            elif old_dir.is_symlink():
                self.notice(f"dock: left {old_dir} in place: it is a symlink")
            elif old_dir.exists():
                try:
                    _make_writable(old_dir)
                    shutil.rmtree(old_dir)
                except OSError as e:
                    self.notice(f"dock: could not remove old version folder {old_dir}: {e}")
        if old_manifest is not None and old_manifest.version != manifest.version:
            isolation.forget_image(self, old_manifest)
        return old_version, manifest

    @_in_turn
    def remove(self, plugin_id: str) -> None:
        """Move the plugin's folder aside, take it from the index, then delete its files: it is removed whole or
        not at all. Files that cannot be deleted after that are said, not raised.

        On a full disk the first two steps fail for want of space, so there the files are deleted before the
        index is written: only then can a failure leave a plugin that is listed without its files."""
        self.settle(plugin_id)
        idx = self.index()
        if plugin_id not in idx:
            raise ManifestError(f"{plugin_id} is not installed")
        folder = child(self.plugin_dir, plugin_id, "plugin id")
        try:
            installed = Manifest.load(
                Path(idx[plugin_id]["path"]), any_api=True
            )  # before the folder goes: names the image to drop
        except ManifestError, OSError, KeyError:
            installed = None  # damaged or old install: there is nothing to name an image by
        self._stop_server(plugin_id)  # it runs from this folder
        del idx[plugin_id]
        stage, ended, full = None, None, False
        try:
            try:
                if folder.is_dir() and not folder.is_symlink():
                    # macOS moves no folder that cannot be written
                    folder.chmod(folder.stat().st_mode | 0o700)
                stage = Path(tempfile.mkdtemp(dir=self.plugin_dir, prefix=f"{_GONE}{plugin_id}-"))
                if os.path.lexists(folder):  # else only the index entry was left
                    folder.rename(stage / "old")  # of a link only the link: what it points to is not ours
            except OSError as e:
                raise ManifestError(f"cannot remove {folder}: {e}") from e
            self._save_index(idx)
        except BaseException as e:
            listed = self._still_listed(plugin_id)
            full = listed is True and _disk_full(e)
            if listed is not False and not full:
                self._put_folder_back(stage, folder)
                raise
            # removed, or about to be: its files go too before an interrupt goes on
            ended = None if isinstance(e, Exception) else e
        try:
            if installed is not None:  # before the files: they tell `settle` that a removal was cut off
                isolation.forget_image(self, installed)
        finally:
            if full:
                self._delete_and_unlist(plugin_id, folder, idx)
            elif stage is not None:
                self._delete_or_say(stage, f"{plugin_id} is removed, but its files")
        if ended is not None:
            raise ended

    def _still_listed(self, plugin_id: str) -> bool | None:
        """None when the index cannot be read: then nothing may be deleted."""
        try:
            return plugin_id in self.index()
        except (OSError, ValueError):
            return None

    def _put_folder_back(self, stage: Path | None, folder: Path) -> None:
        """Undo the first half of a removal; what cannot be put back is kept, and said."""
        if stage is None:
            return
        old = stage / "old"
        try:
            if os.path.lexists(old):
                old.rename(folder)
            stage.rmdir()
        except OSError as e:
            self.notice(f"dock: could not put {old} back to {folder}: {e}")

    def _delete_and_unlist(self, plugin_id: str, folder: Path, idx: dict) -> None:
        """Remove a plugin on a full disk: its files, wherever they are by now, make room for `idx`."""
        for path in (folder, *self._leftovers(plugin_id)):
            self._delete_or_say(path, f"{plugin_id} is removed, but its files")
        try:
            self._save_index(idx)
        except OSError as e:
            raise ManifestError(
                f"the files of {plugin_id} are deleted, but it is still listed: "
                f"cannot write {self.index_path}: {e}; free some space and remove it again"
            ) from e

    def _delete_or_say(self, path: Path, what: str) -> None:
        """Delete all of `path` that can be deleted; one notice about `what` when something is left."""
        why: object = "interrupted"
        try:
            why = _delete(path)
        finally:
            if why is not None:
                self.notice(f"dock: {what} in {path} could not be deleted: {why}")

    def _leftovers(self, plugin_id: str) -> list[Path]:
        """The hidden folders of removals of exactly this plugin; the random end of mkdtemp holds no "-"."""
        return sorted(p for p in self.plugin_dir.iterdir() if p.name.rpartition("-")[0] == _GONE + plugin_id)

    @_in_turn
    def settle(self, plugin_id: str) -> bool:
        """Finish or undo a removal of this plugin that was cut off, as by a kill; whether there was one.

        A plugin that is listed without its folder gets it back, everything else is deleted. What cannot be
        settled is said once and stops nothing. To be called before a change reads the plugin; only the first
        call in a turn acts."""
        settled: dict[str, bool] = self._turn.settled
        if plugin_id not in settled:
            try:
                found = self._leftovers(plugin_id)
            except OSError as e:
                self.notice(f"dock: could not look for what earlier removals of {plugin_id} left: {e}")
                found = []
            settled[plugin_id] = bool(found)
            if found:
                self._settle(plugin_id, found)
        return settled[plugin_id]

    def _settle(self, plugin_id: str, found: list[Path]) -> None:
        folder = child(self.plugin_dir, plugin_id, "plugin id")
        entry = self.index().get(plugin_id)
        held = [stage for stage in found if not stage.is_symlink() and os.path.lexists(stage / "old")]
        if entry is not None and held and not os.path.lexists(folder):
            version = entry["version"]
            self._put_folder_back(
                next((stage for stage in held if os.path.lexists(stage / "old" / version)), held[0]), folder
            )
            if not os.path.lexists(folder):
                return  # said; the files are all there is of the plugin
        for stage in found:
            if os.path.lexists(stage):
                self._delete_or_say(stage, f"what an earlier removal of {plugin_id} left")

    def _stop_server(self, plugin_id: str) -> None:
        """Stop the server dock started for this plugin, if any; a failure is said, not raised."""
        try:
            server.stop(self, plugin_id)
        except OSError as e:
            self.notice(f"dock: could not stop the {plugin_id} server: {e}")

    def server_granted(self, m: Manifest) -> bool:
        """Whether the user approved this exact [server] (command line and port). Old installs never did."""
        if m.server is None:
            return False
        entry = self.index().get(m.id)
        return entry is not None and entry.get("server_granted") == m.server.key()

    @_in_turn
    def approve_server(self, plugin_id: str, key: str) -> Manifest:
        """Record the user's yes to the [server] with this key; ManifestError when the installed plugin has another."""
        manifest = self.get(plugin_id)
        if manifest.server is None or manifest.server.key() != key:
            raise ManifestError(f"{plugin_id}: its [server] is not the one that was approved")
        idx = self.index()
        idx[plugin_id]["server_granted"] = key
        self._save_index(idx)
        return manifest

    # lookup ----------------------------------------------------------------
    def get(self, plugin_id: str, any_api: bool = False) -> Manifest:
        entry = self.index().get(plugin_id)
        if entry is None:
            raise ManifestError(f"{plugin_id} is not installed")
        try:
            return Manifest.load(Path(entry["path"]), any_api=any_api)
        except NotAContainerPlugin as e:  # an install from before dock ran only containers
            raise ManifestError(
                f"{e}; reinstall a container build of it (dock plugin install <folder>)"
            ) from e

    def resolve(self, name: str, help_hint: str = "'dock help'") -> tuple[Manifest, str]:
        """'dm' -> the plugin that owns it. 'dev.dock.dm:dm' picks explicitly. `help_hint` names how to get help."""
        if ":" in name:
            plugin_id, command = name.split(":", 1)
            return self.get(plugin_id), command

        owners = [pid for pid, e in self.index().items() if name in e["commands"]]
        if not owners:
            raise ManifestError(catalog.hint(self, name) or f"unknown command '{name}'. Run {help_hint}.")
        if len(owners) > 1:
            choices = ", ".join(f"{pid}:{name}" for pid in owners)
            raise ManifestError(f"'{name}' is provided by several plugins; use one of: {choices}")
        return self.get(owners[0]), name

    def config(self) -> dict:
        path = self.home / "config.toml"
        if not path.exists():
            return {}
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError, OSError) as e:
            raise ManifestError(f"{path}: {e}") from e
        check_removed_tables(data, path)
        return data

    def idle_timeout(self) -> float:
        """Seconds a shell keeps an idle plugin running; 0 = never stop. Default 300."""
        value = self.config().get("shell", {}).get("idle_timeout", 300)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            if not self._warned_idle_timeout:  # every prompt asks; say it once
                self._warned_idle_timeout = True
                self.notice(f"dock: invalid [shell] idle_timeout {value!r}; using 300")
            return 300
        return value

    def weights_timeout(self) -> int:
        """Seconds the automatic weight copy may take before a server starts; 0 = off. Default 600."""
        value = self.config().get("mesh", {}).get("weights_timeout", 600)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 86400:
            self.notice(f"dock: invalid [mesh] weights_timeout {value!r}; using 600")
            return 600
        return value

    def jobs_dir(self) -> Path:
        """Where jobs sent by peers are kept: [mesh] jobs_dir (`~` expanded, absolute), else `<home>-jobs` beside the
        dock home (outside it: dock refuses to mount a folder inside the dock home). ManifestError when not a path."""
        value = self.config().get("mesh", {}).get("jobs_dir")
        if value is None:
            return self.home.parent / f"{self.home.name}-jobs"
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            raise ManifestError(f"invalid [mesh] jobs_dir {value!r}: it must be a folder path")
        try:
            path = Path(value).expanduser()
        except RuntimeError, OSError:  # `~user` of nobody, or no home directory at all
            raise ManifestError(f"invalid [mesh] jobs_dir {value!r}: its ~ cannot be expanded") from None
        if not path.is_absolute():
            raise ManifestError(
                f"invalid [mesh] jobs_dir {value!r}: it must be an absolute path (or start with ~)"
            )
        return path

    # per-plugin paths ----------------------------------------------------
    def data_dir(self, plugin_id: str) -> Path:
        d = child(self.data_root, plugin_id, "plugin id")
        d.mkdir(parents=True, exist_ok=True)
        return d

    def log_path(self, plugin_id: str) -> Path:
        return self.logs_dir / f"{plugin_id}.log"
