"""Where a recording goes: a new name in the out folder, never an existing file. A copy that does not finish leaves the
out folder as it was."""

import errno
import os
import secrets
import shutil
from collections.abc import Iterator
from pathlib import Path

from plugkit import files, rpc
from plugkit.cancel import Cancelled, Failure

ENDING = ".m4a"
BLOCK = 1 << 20  # bytes copied between two looks for a cancel
BYTES_PER_SECOND = 8000 * 1.1  # 64 kbit/s and some room for the format
MAX_TRIES = 10_000  # numbered names tried


class Missing(Failure):
    """The helper has no such file any more."""


def check_name(name: str):
    """Raises a usage error unless `name` is a plain file name that ends in .m4a."""
    if not name.endswith(ENDING) or name == ENDING:
        raise Failure(f"--output must be a file name that ends in {ENDING}, such as idea{ENDING}", -32602)
    try:
        files.plain_name(name, "--output")
    except Failure as e:
        raise Failure(str(e), -32602) from None


def check(folder: str, name: str | None, seconds: float):
    """Raises Failure unless a recording of this length can be saved in `folder`, under `name` if one is given."""
    if name is not None and os.path.lexists(os.path.join(folder, name)):
        raise Failure(f"{name} already exists: choose another name")
    probe = os.path.join(folder, f".record-{secrets.token_hex(8)}.part")
    linked = f"{probe}.2"
    try:
        os.close(os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))
        os.link(probe, linked)  # what `copy` ends with, and what some disks cannot do
        free = shutil.disk_usage(folder).free
    except OSError as e:
        raise _failure(e) from None
    finally:
        _remove(linked)
        _remove(probe)
    need = seconds * BYTES_PER_SECOND
    if free < need:
        raise Failure(f"the disk of the out folder has too little room: this recording may need {need / 1e6:.0f} MB, "
                      f"and {free / 1e6:.0f} MB are free. Free some space, or record for less time with --minutes")


def copy(ctx: rpc.Context, file: str, name: str, size: int) -> str:
    """Copies `file` from the helper's audio folder to `name` in the out folder, or to name-2 and so on when that is
    taken. Gives the path. The copy must have `size` bytes: the original is deleted after it."""
    source = Path(ctx.data_dir or "") / "audio" / file
    try:
        reading = os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW), "rb")
    except FileNotFoundError:
        raise Missing("the file of the recording is not there any more") from None
    except OSError as e:
        raise Failure(f"cannot read the recording: {e.strerror or type(e).__name__}") from None
    with reading:
        part = None
        try:
            part, writing = _part(ctx.cwd, name)
            with writing:
                while block := reading.read(BLOCK):
                    _stop_if_cancelled(ctx)
                    writing.write(block)
                writing.flush()
                os.fsync(writing.fileno())
                written = os.fstat(writing.fileno()).st_size
            if written != size:
                raise Failure(f"the copy is not complete: it has {written} of {size} bytes")
            with ctx.call.lock:  # a cancel waits here, so it never lands halfway
                _stop_if_cancelled(ctx)
                return _link(part, ctx.cwd, name)
        except OSError as e:
            raise _failure(e) from None
        finally:
            if part is not None:
                _remove(part)


def _names(name: str) -> Iterator[str]:
    """The name, then the name with -2, -3 and so on."""
    stem = name.removesuffix(ENDING)
    yield name
    for n in range(2, MAX_TRIES + 1):
        yield f"{stem}-{n}{ENDING}"


def _part(folder: str, name: str):
    """(path, file) of a new, empty, hidden file. One with the first name can be left from a run that was killed."""
    for candidate in _names(name):
        path = os.path.join(folder, f".{candidate}.part")
        try:
            return path, open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644), "wb")
        except FileExistsError:
            continue
    raise Failure("no free output name found")


def _link(part: str, folder: str, name: str) -> str:
    for candidate in _names(name):
        path = os.path.join(folder, candidate)
        try:
            os.link(part, path)  # fails on a taken name, also one that appeared a moment ago
            return path
        except FileExistsError:
            continue
    raise Failure("no free output name found")


def _stop_if_cancelled(ctx: rpc.Context):
    if ctx.call.cancelled():
        raise Cancelled()


def _remove(path: str):
    try:
        os.unlink(path)
    except OSError:
        pass


def _failure(error: OSError) -> Failure:
    if error.errno in (errno.ENOSPC, errno.EDQUOT):
        return Failure("the disk is full")
    return Failure(f"cannot write to the out folder: {error.strerror or type(error).__name__}")
