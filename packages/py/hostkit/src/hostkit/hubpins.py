"""Which Hugging Face revisions each dock home pins now and has ever pinned: one record per dock home, kept beside
the hub (`<hub>/../dock-pins/<16 hex of sha256(home)>.json`, outside the hub so HF's scan-cache does not flag it).

Every dock home on a machine shares the one HF cache, so `dock clean` in one home must not delete what another home
pins. A record holds {"home": <resolved home>, "pinned": {repo: [revs]}, "seen": {repo: [revs]}}: `pinned` is what
the home's installed plugins pin now, `seen` every revision it has ever pinned (it only shrinks when clean deletes a
revision). Each home writes only its own record, atomically, under its own `<hash>.lock` (flock), so two commands of
one home cannot lose each other's update and no lock is shared between homes."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import secrets
import stat
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

DIR = "dock-pins"
MAX_RECORD = 4 << 20  # bytes read from one record
STALE_TMP = 3600.0  # seconds after which a writer's leftover temp file is swept


class PinsError(Exception):
    """A record that cannot be read or written."""


@dataclass(frozen=True)
class Record:
    home: str
    pinned: dict[str, set[str]]
    seen: dict[str, set[str]]
    path: Path | None = field(default=None, compare=False)  # the file it was read from


def records_dir(hub: Path) -> Path:
    return Path(hub).parent / DIR


def _home(home: Path | str) -> str:
    return str(Path(home).resolve())


def _folds_case(home: str) -> bool:
    """Whether the home's folder is on a case-insensitive disk (its other-case spelling is the same folder)."""
    other = home.swapcase()
    try:
        return other != home and os.path.samefile(home, other)
    except OSError:
        return False


def _key(home: str) -> str:
    """The home as its record is named for: case-folded where the disk ignores case, so one home reached through
    differently cased paths has one record (on a case-sensitive disk those are two homes)."""
    return home.casefold() if _folds_case(home) else home


def _name(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16] + ".json"


def record_path(hub: Path, home: Path | str) -> Path:
    return records_dir(hub) / _name(_key(_home(home)))


@contextlib.contextmanager
def _locked(hub: Path, home: Path | str) -> Iterator[None]:
    """This home's record lock (`<hash>.lock` beside it), held for a read-modify-write of the record."""
    path = record_path(hub, home).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # releases the lock


def _revs(value, what: str, path: Path) -> dict[str, set[str]]:
    if not isinstance(value, dict) or not all(
        isinstance(k, str) and isinstance(v, list) and all(isinstance(r, str) for r in v)
        for k, v in value.items()
    ):
        raise PinsError(f"{path} is damaged ({what} is not a map of repo to revisions)")
    return {k: set(v) for k, v in value.items()}


def read(path: Path) -> Record:
    """One record; PinsError when it is not a regular file, not valid, or not named for the home it holds."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)  # a FIFO must not block the open
    except OSError as e:
        raise PinsError(f"cannot read {path}: {e.strerror or e}") from e
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise PinsError(f"{path} is damaged (not a regular file)")
        data = json.loads(os.read(fd, MAX_RECORD).decode("utf-8"))
    except (OSError, ValueError) as e:
        raise PinsError(f"{path} is damaged ({type(e).__name__})") from e
    finally:
        os.close(fd)
    if not isinstance(data, dict) or not isinstance(data.get("home"), str) or not data["home"]:
        raise PinsError(f"{path} is damaged (no home)")
    rec = Record(
        data["home"], _revs(data.get("pinned"), "pinned", path), _revs(data.get("seen"), "seen", path), path
    )
    if path.name not in (_name(rec.home), _name(rec.home.casefold())):
        raise PinsError(f"{path} is damaged (it is not the record of {rec.home})")
    return rec


def read_all(hub: Path) -> list[Record]:
    """Every home's record (none when the folder is missing); PinsError on the first damaged one."""
    folder = records_dir(hub)
    try:
        with os.scandir(folder) as it:
            names = sorted(e.name for e in it if e.name.endswith(".json") and not e.name.startswith("."))
    except FileNotFoundError:
        return []
    except OSError as e:
        raise PinsError(f"cannot read {folder}: {e.strerror or e}") from e
    return [read(folder / n) for n in names]


def _own(hub: Path, home: Path | str) -> Record | None:
    """This home's record, or None when it is missing or damaged (it is rewritten from what is known now)."""
    path = record_path(hub, home)
    if not os.path.lexists(path):
        return None
    try:
        return read(path)
    except PinsError:
        return None


def _sweep(folder: Path) -> None:
    """Remove temp files writers left behind (a crash between create and replace) once they are an hour old."""
    cutoff = time.time() - STALE_TMP
    for old in folder.glob(".*.tmp"):
        try:
            if old.lstat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            pass


def _save(hub: Path, rec: Record) -> None:
    path = record_path(hub, rec.home)
    path.parent.mkdir(parents=True, exist_ok=True)
    _sweep(path.parent)
    body = {
        "home": rec.home,
        "pinned": {k: sorted(v) for k, v in sorted(rec.pinned.items()) if v},
        "seen": {k: sorted(v) for k, v in sorted(rec.seen.items()) if v},
    }
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(body, f, indent=1)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _nonempty(revs: dict[str, set[str]]) -> dict[str, set[str]]:
    return {k: set(v) for k, v in revs.items() if v}


def _write(hub: Path, home: Path | str, pinned: dict[str, set[str]]) -> Record:
    """write, with the home's lock already held; an unchanged record is not rewritten."""
    old = _own(hub, home)
    seen = {k: set(v) for k, v in (old.seen if old else {}).items()}
    for repo, revs in pinned.items():
        seen.setdefault(repo, set()).update(revs)
    rec = Record(_home(home), _nonempty(pinned), _nonempty(seen))
    if old is not None and (old.home, old.pinned, old.seen) == (rec.home, rec.pinned, rec.seen):
        return old
    _save(hub, rec)
    return rec


def write(hub: Path, home: Path | str, pinned: dict[str, set[str]]) -> Record:
    """Record what this home pins now; `seen` keeps every revision it pinned before. OSError when it cannot be
    written."""
    with _locked(hub, home):
        return _write(hub, home, pinned)


def forget_seen(hub: Path, home: Path | str, removed: dict[str, set[str]]) -> None:
    """Drop revisions clean deleted from this home's `seen` (matched by repo name, case-insensitively)."""
    with _locked(hub, home):
        old = _own(hub, home)
        if old is None:
            return
        gone: dict[str, set[str]] = {}
        for repo, revs in removed.items():
            gone.setdefault(repo.casefold(), set()).update(revs)
        seen = {k: v - gone.get(k.casefold(), set()) for k, v in old.seen.items()}
        if seen != old.seen:
            _save(hub, Record(old.home, old.pinned, seen))


def _warn(text: str) -> None:
    print(text, file=sys.stderr)


def refresh(store, hub: Path | None = None, warn: Callable[[str], None] | None = None) -> Record | None:
    """Rewrite this home's record from its installed plugins' weights locks. Never raises: a failure is a warning.
    A plugin that cannot be read keeps the revisions the record pinned before (its pins are unknown, not gone)."""
    from hostkit import hubclean, uimsg, weights

    hub = Path(weights.HUB if hub is None else hub)
    try:
        with _locked(
            hub, store.home
        ):  # index, old record and save in one step: an install meanwhile is not lost
            manifests, unreadable = [], False
            for pid in sorted(store.index()):
                try:
                    manifests.append(store.get(pid, any_api=True))
                except Exception:
                    unreadable = True
            pinned = hubclean.pins_of(manifests)
            if unreadable:
                old = _own(hub, store.home)
                for repo, revs in (old.pinned if old else {}).items():
                    pinned.setdefault(repo, set()).update(revs)
            return _write(hub, store.home, pinned)
    except Exception as e:
        (warn or _warn)(uimsg.sanitize(f"dock: could not record the pinned model weights: {e}"))
        return None
