"""The folder of audio files, <data>/audio: for each recording <id>.part.m4a, the pieces as they were recorded, and once
it was asked for <id>.m4a, the same sound as a normal file. An id is the local start time. It is only ever looked up in
the folder's listing, never made into a path as given.

Every recording in the folder that is not in use is a kept one. That needs no other record, so audio left by a helper
that was killed is found too.

The plugin's container can write in the data folder, so nothing found there is trusted. The folder is opened anew for
each request, never through a link, and its files are reached only through that descriptor. ffmpeg gets an open file, and
is told that it is an MP4, so that it cannot be led to another one."""

import hashlib
import itertools
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Generator
from contextlib import contextmanager
from pathlib import Path

from errors import Refusal
from programs import Programs

FILE = re.compile(r"(\d{8}-\d{6}(?:-\d+)?)\.(part\.|new\.|)m4a", re.ASCII)
PIECES, NEW, DONE = "part.", "new.", ""  # what comes between an id and m4a; NEW is a repacked file on its way in
KEEP = 7 * 86400  # seconds
RATE = 8000  # bytes per second of sound, at 64 kbit/s
COPIES = 3  # the pieces, the repacked file in the temporary folder, and its copy here
SPARE = 200_000_000
SHORTER = 5  # seconds that a repacked file may miss
PACK_TIMEOUT = 280  # 4 hours took 2 s
PROBE_TIMEOUT = 30
INPUT = ["-protocol_whitelist", "file", "-f", "mp4", "-i"]


def free(folder: Path) -> int:
    return shutil.disk_usage(folder).free


class Store:
    def __init__(self, data: Path, programs: Programs, now: Callable[[], float] = time.time,
                 free: Callable[[Path], int] = free):
        self.folder = data / "audio"
        self.programs, self.now = programs, now
        self._free = free
        self._prefix = f"dock-record-{hashlib.sha256(os.fsencode(data)).hexdigest()[:12]}-"  # of temporary folders
        self._packing = threading.Lock()  # held for a whole repack
        self._lock = threading.Lock()  # held for a moment: while files are deleted or put in place
        self._children: set[subprocess.Popen] = set()
        self._closed = False

    def create(self) -> tuple[str, int]:
        """A new recording that starts now: its id, and its open, empty file for the pieces."""
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.now()))
        with self._open_folder() as folder:
            taken = self._files(folder)
            for n in itertools.count(1):
                name = stamp if n == 1 else f"{stamp}-{n}"
                if name in taken:
                    continue
                try:
                    return name, _new_file(folder, _file(name, PIECES))
                except FileExistsError:  # something else has this name
                    continue
        raise AssertionError("not reached")

    def check_room(self, seconds: int):
        """Refuses when the disk could not hold a recording of this length and what is made of it."""
        needed = seconds * RATE * 11 // 10 * COPIES + SPARE
        room = min(self._free(self.folder.parent), self._free(Path(tempfile.gettempdir())))
        if room < needed:
            raise Refusal(507, f"not enough free space on this Mac's disk: a recording of up to {-(-seconds // 60)} min "
                               f"needs {needed // 1_000_000} MB, and {room // 1_000_000} MB is free")

    def playable(self, name: str) -> bool:
        """Whether the recording holds at least one whole piece of sound."""
        with self._open_folder() as folder:
            kinds = self._files(folder).get(name, ())
            if DONE in kinds:
                return True
            try:
                with _reading(folder, _file(name, PIECES)) as pieces:
                    return _has_piece(pieces)
            except OSError:
                return False

    def kept(self, in_use: Collection[str] = ()) -> list[dict]:
        """The recordings except those in use, oldest first. One that cannot be read has the length 0."""
        with self._open_folder() as folder:
            files = self._files(folder)
            return [{"recording": name, "started": started(name),
                     "seconds": self._length(folder, _file(name, DONE if DONE in files[name] else PIECES))}
                    for name in sorted(files.keys() - set(in_use), key=_order)]

    def pack(self, name: str, heard: int | None = None) -> dict:
        """Makes the normal file of a recording, or finds the one made before. `heard`: the seconds recorded, when that is
        known; otherwise the pieces tell. The pieces stay until the recording is forgotten: `whole` is false when the
        file holds clearly less."""
        with self._packing, self._open_folder() as folder:
            if DONE not in self._known(folder, name):
                self._repack(folder, name)
            file = _file(name, DONE)
            seconds = self._length(folder, file)
            recorded = self._length(folder, _file(name, PIECES)) if heard is None else heard
            return {"file": file, "seconds": seconds, "whole": seconds >= recorded - SHORTER,
                    "bytes": os.stat(file, dir_fd=folder, follow_symlinks=False).st_size}

    def forget(self, name: str):
        with self._open_folder() as folder, self._lock:
            for kind in self._known(folder, name):
                _delete(folder, _file(name, kind))

    def sweep(self, in_use: Collection[str] = ()):
        """Deletes what is older than 7 days."""
        with self._open_folder() as folder, self._lock:
            for name, kinds in self._files(folder).items():
                try:
                    changed = [os.stat(_file(name, k), dir_fd=folder, follow_symlinks=False).st_mtime for k in kinds]
                    if name not in in_use and self.now() - min(changed) > KEEP:
                        for kind in kinds:
                            _delete(folder, _file(name, kind))
                except OSError:
                    pass  # the next command tries again; this one must not fail for it

    def clear(self):
        """Deletes the temporary folder of a helper that was killed during a repack. Only for the one helper that runs."""
        for left in Path(tempfile.gettempdir()).glob(f"{self._prefix}*"):
            shutil.rmtree(left, ignore_errors=True)

    def close(self):
        """Ends a repack because the helper stops, and waits until its temporary folder is gone."""
        with self._lock:
            self._closed = True
            for child in self._children:
                child.kill()
        if self._packing.acquire(timeout=10):
            self._packing.release()

    @contextmanager
    def _open_folder(self) -> Generator[int]:
        """The folder, as a descriptor; it is made when it is not there."""
        try:
            self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            folder = os.open(self.folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except (FileExistsError, NotADirectoryError):
            raise Refusal(500, "the place for the audio in the plugin's data folder is not a folder") from None
        except OSError as e:
            if not self.folder.is_symlink():
                raise
            raise Refusal(500, "the place for the audio in the plugin's data folder is a link") from e
        try:
            if stat.S_IMODE(os.fstat(folder).st_mode) != 0o700:
                os.fchmod(folder, 0o700)
            yield folder
        finally:
            os.close(folder)

    def _files(self, folder: int) -> dict[str, set[str]]:
        """The kinds of file there are of each recording. Links and anything with another name are left out."""
        found: dict[str, set[str]] = {}
        with os.scandir(folder) as entries:
            for entry in entries:
                named = FILE.fullmatch(entry.name)
                if named and entry.is_file(follow_symlinks=False):
                    found.setdefault(named[1], set()).add(named[2])
        return found

    def _known(self, folder: int, name: str) -> set[str]:
        kinds = self._files(folder).get(name)
        if kinds is None:
            raise Refusal(410, "there is no such recording any more")
        return kinds

    def _repack(self, folder: int, name: str):
        """ffmpeg writes to a private folder elsewhere: here, a link could be put in place of its file meanwhile."""
        ffmpeg = self.programs.find("ffmpeg")
        with tempfile.TemporaryDirectory(prefix=self._prefix) as temp:
            made = Path(temp) / "out.m4a"
            try:
                with _reading(folder, _file(name, PIECES)) as pieces:
                    ran = self._run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", *INPUT, _given(pieces),
                                     "-c", "copy", "-movflags", "+faststart", f"file:{made}"], PACK_TIMEOUT, pieces)
            except OSError:
                ran = None
            if ran is None or not made.exists() or not made.stat().st_size:
                raise Refusal(500, "the audio could not be made into a file")
            self._bring_in(folder, name, made)

    def _bring_in(self, folder: int, name: str, made: Path):
        """The finished file appears whole or not at all."""
        new = _file(name, NEW)
        _delete(folder, new)
        try:
            with os.fdopen(_new_file(folder, new), "wb") as copy, made.open("rb") as source:
                shutil.copyfileobj(source, copy, 1 << 20)
            with self._lock:
                if PIECES not in self._files(folder).get(name, ()):  # forgotten meanwhile
                    raise Refusal(410, "there is no such recording any more")
                os.rename(new, _file(name, DONE), src_dir_fd=folder, dst_dir_fd=folder)
        finally:
            _delete(folder, new)

    def _length(self, folder: int, file: str) -> float:
        """The seconds of sound in a file, 0 when it cannot be read."""
        ffprobe = self.programs.find("ffprobe")
        try:
            with _reading(folder, file) as opened:
                shown = self._run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", *INPUT,
                                   _given(opened)], PROBE_TIMEOUT, opened)
            return round(float(shown or 0), 2)
        except (OSError, ValueError):
            return 0.0

    def _run(self, command: list[str], timeout: float, opened: int) -> bytes | None:
        """What a program that gets this open file prints, or None when it fails. Its error text could name a file, so it
        is dropped."""
        with self._lock:
            if self._closed:
                return None
            child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     pass_fds=(opened,))
            self._children.add(child)
        try:
            shown = child.communicate(timeout=timeout)[0]
        except subprocess.TimeoutExpired:
            child.kill()
            child.communicate()
            return None
        finally:
            with self._lock:
                self._children.discard(child)
        return shown if child.returncode == 0 else None


def started(name: str) -> str:
    """The start time that an id stands for: 2026-12-26 14:32:05."""
    return f"{name[:4]}-{name[4:6]}-{name[6:8]} {name[9:11]}:{name[11:13]}:{name[13:15]}"


def _order(name: str) -> tuple[str, int]:
    return name[:15], int(name[16:] or 1)


def _file(name: str, kind: str) -> str:
    return f"{name}.{kind}m4a"


def _given(opened: int) -> str:
    """How a program that inherits this open file names it."""
    return f"file:/dev/fd/{opened}"


def _new_file(folder: int, file: str) -> int:
    return os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)


@contextmanager
def _reading(folder: int, file: str) -> Generator[int]:
    """Opens a file of the folder, but no link, and nothing that is not a plain file. OSError when that fails."""
    opened = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    try:
        if not stat.S_ISREG(os.fstat(opened).st_mode):
            raise OSError("not a plain file")
        yield opened
    finally:
        os.close(opened)


def _delete(folder: int, file: str):
    try:
        os.unlink(file, dir_fd=folder)
    except FileNotFoundError:
        pass


def _has_piece(opened: int) -> bool:
    """Whether an MP4 file holds a whole `mdat` box. Each box starts with its length and its kind."""
    size, at = os.fstat(opened).st_size, 0
    while at + 8 <= size:
        head = os.pread(opened, 8, at)
        length, kind = int.from_bytes(head[:4], "big"), head[4:]
        if length < 8 or at + length > size:
            return False
        if kind == b"mdat" and length > 8:
            return True
        at += length
    return False
