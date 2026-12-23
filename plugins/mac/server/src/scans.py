"""Scans, and the item ids they hand out. An id is the only way to name something for removal: it is random, lives in
memory only, works once and ends 10 minutes after its scan."""

import os
import secrets
import stat
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import apps
import guard
import large
import places
import sizes
from inuse import MOUNTED, Usage

ID_LIFE = 600  # seconds an id and the result of a scan are kept after the scan
UNWATCHED = 4  # seconds without a poll after which a scan stops: whoever wanted it is gone
MOST = 1_000_000  # the highest min_mb and days
MACOS = 15  # the first version with /usr/bin/trash


class Refusal(Exception):
    """A request that is not done: the HTTP status and the reason."""

    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status, self.reason = status, reason


_Look = tuple[list[places.Item], list[dict], int]  # items, what was skipped, and how many more matched


@dataclass
class _Scan:
    look: Callable[[_Scan], _Look]
    polled: float
    files: int = 0
    bytes: int = 0
    ended: float | None = None
    result: dict | None = None
    error: Refusal | None = None  # why it ended without a result

    def progress(self, size: int):
        self.files += 1
        self.bytes += size


class Scans:
    """Runs one scan at a time and keeps what the finished ones found.

    home: the only folder it looks in. clock: seconds, counting while the Mac sleeps. platform: (sys.platform, macOS
    version). snapshot: gives what is in use now. uid: whose files may be offered.
    dock_folders: dock's own, which are never searched for large files."""

    def __init__(self, home: Path, clock: Callable[[], float], platform: tuple[str, str],
                 snapshot: Callable[[bool], Usage], uid: int, dock_folders: Iterable[Path] = ()):
        if not home.is_absolute():
            raise ValueError(f"the home folder must be an absolute path, not {str(home)!r}")
        self.home = Path(os.path.realpath(home))  # as lsof prints it, and without a link that guard.look would refuse
        self.uid = uid
        self.snapshot = snapshot
        self._dock_folders = tuple(dock_folders)
        self._clock = clock
        self._platform = platform
        self._lock = threading.Lock()  # guards the fields below
        self._scans: dict[str, _Scan] = {}
        self._items: dict[str, tuple[places.Item, float]] = {}  # with the end of its scan
        self._thread: threading.Thread | None = None

    def start(self, categories: object) -> str:
        """Starts a scan of these categories and returns its id."""
        self._check_platform()
        if not isinstance(categories, list) or not categories or any(c not in places.CATEGORIES for c in categories):
            raise Refusal(400, f"categories must be a list of some of: {', '.join(places.CATEGORIES)}")
        return self._begin(partial(self._look_in_categories, categories))

    def start_large(self, folders: object, min_mb: object, days: object) -> str:
        """Starts a search in these folders for files of at least `min_mb`, or not used for `days`; returns its id.
        Every folder is checked before it starts."""
        self._check_platform()
        if not isinstance(folders, list) or not folders or not all(isinstance(f, str) for f in folders):
            raise Refusal(400, "folders must be a list of paths")
        if type(min_mb) is not int or type(days) is not int or not (1 <= min_mb <= MOST and 1 <= days <= MOST):
            raise Refusal(400, f"min_mb and days must be whole numbers from 1 to {MOST}")
        checked: list[Path] = []
        skipped: list[dict] = []
        name = ""
        try:
            kept = large.kept_folders(self.home, self._dock_folders)
            for name in folders:
                try:
                    checked.append(large.check_folder(name, self.home, kept))
                except large.Unreadable as e:
                    skipped.append({"path": name, "reason": str(e)})
        except guard.Unsafe as e:
            raise Refusal(400, f"{name} {e}".strip()) from None
        return self._begin(partial(self._look_for_large, checked, skipped, kept, min_mb * large.MB, days * large.DAY))

    def _check_platform(self):
        system, version = self._platform
        major = version.split(".")[0]
        if system != "darwin" or not major.isdecimal() or int(major) < MACOS:
            raise Refusal(400, f"dock mac needs macOS {MACOS} or later")

    def _begin(self, look: Callable[[_Scan], _Look]) -> str:
        with self._lock:
            self._forget_old()
            if any(s.ended is None for s in self._scans.values()):
                raise Refusal(409, "a scan is already running")
            scan = _Scan(look, self._clock())
            scan_id = secrets.token_urlsafe(16)
            self._scans[scan_id] = scan
            self._thread = threading.Thread(target=self._run, args=(scan,), daemon=True)
            self._thread.start()
        return scan_id

    def poll(self, scan_id: str) -> dict:
        """How far a scan is, or what it found. Asking also keeps it running."""
        with self._lock:
            self._forget_old()
            scan = self._scans.get(scan_id)
            if scan is None:
                raise Refusal(410, "no such scan, or it is too old: scan again")
            if scan.error:
                raise scan.error
            scan.polled = self._clock()
            return scan.result or {"done": False, "files": scan.files, "bytes": scan.bytes}

    def take(self, item_id: str, mode: str = "trash") -> places.Item:
        """The item with this id, to be removed this way (see remove.py). The id stops working now, unless the item
        cannot be removed this way."""
        with self._lock:
            self._forget_old()
            if mode != "trash" and item_id in self._items and self._items[item_id][0].category == large.CATEGORY:
                raise Refusal(400, "a large file can only be moved to the Trash")
            item, _ = self._items.pop(item_id, (None, 0))
        if item is None:
            raise Refusal(410, "no such item, or its scan is too old: scan again")
        return item

    def join(self, timeout: float):
        """Waits until the running scan has ended."""
        if self._thread:
            self._thread.join(timeout)

    def _forget_old(self):
        since = self._clock() - ID_LIFE
        self._items = {k: v for k, v in self._items.items() if v[1] > since}
        self._scans = {k: s for k, s in self._scans.items() if s.ended is None or s.ended > since}

    def _run(self, scan: _Scan):
        items: list[places.Item] = []
        result = error = None
        try:
            items, skipped, more = scan.look(scan)
            result = {"done": True, "items": [i.public() for i in items], "skipped": skipped, "more": more}
        except sizes.Stopped:
            error = Refusal(410, "the scan was stopped, because nobody asked for it any more")
        except Exception as e:  # only the kind: a message can name a file
            error = Refusal(500, f"the scan failed ({type(e).__name__})")
        with self._lock:
            scan.ended, scan.result, scan.error = self._clock(), result, error
            if result:
                self._items |= {i.id: (i, scan.ended) for i in items}

    def _unwatched(self, scan: _Scan) -> bool:
        return self._clock() - scan.polled > UNWATCHED

    def _look_in_categories(self, categories: list[str], scan: _Scan) -> _Look:
        found_places = [p for p in places.PLACES if p.category in categories]
        folders = [c for c in apps.FOLDERS if c in categories]  # their places are the entries of a folder
        items: list[places.Item] = []
        skipped: list[dict] = []
        seen: set[tuple[int, int]] = set()
        usage = self.snapshot(any(p.apps for p in found_places) or bool(folders))
        for category in folders:
            folder = self.home / apps.FOLDERS[category]
            try:
                guard.look(self.home, folder, self.uid)
                found_places += apps.entries(self.home, category)
            except (guard.Missing, FileNotFoundError):
                continue
            except (guard.Unsafe, OSError) as e:
                skipped.append({"path": str(folder), "reason": sizes.why(e) if isinstance(e, OSError) else str(e)})
        for place in found_places:
            path = self.home / place.path
            try:
                info = guard.look(self.home, path, self.uid)
                if place.category not in apps.FOLDERS and not stat.S_ISDIR(info.st_mode):
                    raise guard.Unsafe("not a folder")
                found = sizes.measure(path, seen, partial(self._unwatched, scan), scan.progress)
            except (guard.Missing, FileNotFoundError):
                continue
            except guard.Unsafe as e:
                skipped.append({"path": str(path), "reason": str(e)})
                continue
            except OSError as e:
                skipped.append({"path": str(path), "reason": sizes.why(e)})
                continue
            skipped += [{"path": p, "reason": reason} for p, reason in found.unreadable]
            mounted = MOUNTED if found.mounts else usage.mounted(path)
            if mounted:
                skipped.append({"path": str(path), "reason": mounted})
            elif str(path) not in dict(found.unreadable):
                items.append(self._item(place, path, info, found, usage))
        return sorted(items, key=lambda i: -i.size), skipped, 0

    def _look_for_large(self, folders: list[Path], skipped: list[dict], kept: set[large.Identity], min_bytes: int,
                        age: int, scan: _Scan) -> _Look:
        found = large.find(folders, kept, self.uid, min_bytes, time.time() - age, partial(self._unwatched, scan),
                           scan.progress)
        usage = self.snapshot(False)
        items = [large.item(path, info, usage) for path, info in found.files]
        return items, skipped + [{"path": p, "reason": reason} for p, reason in found.skipped], found.more

    @staticmethod
    def _item(place: places.Place, path: Path, info: os.stat_result, found: sizes.Measured,
              usage: Usage) -> places.Item:
        reason = usage.reason(path, place.apps, place.name if place.category in apps.FOLDERS else None)
        state = "in use" if reason else "selected" if place.preselected else "not selected"
        if found.unreadable and not reason:
            state, reason = "not selected", "a part of it cannot be read, so it is larger than shown"
        return places.Item(id=secrets.token_urlsafe(16), category=place.category, name=place.name, path=path,
                           size=found.bytes, state=state, reason=reason, apps=place.apps, device=info.st_dev,
                           inode=info.st_ino, kind=stat.S_IFMT(info.st_mode), owner=info.st_uid)
