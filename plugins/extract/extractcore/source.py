"""Opening the archive to read."""

import os
import stat

from dock_plugin.cancel import Failure


def inside(real, root):
    try:
        return os.path.commonpath([real, root]) == root
    except ValueError:
        return False


def resolve_source(name, in_dir, work):
    """Opens the archive: inside the in folder (or the flow's work folder), a regular file, never through a
    final symlink or a FIFO. Returns a binary file object or raises Failure. Unlike the kit's
    files.resolve_source (a path), this returns the open file, so nothing can be swapped in after the check."""
    base = in_dir or work
    if not base:
        raise Failure("extract needs the in folder (the host sent no in_dir)")
    if "\0" in name or "\0" in base or (work and "\0" in work):
        raise Failure("file must be a file name without NUL characters")
    real = os.path.realpath(os.path.join(base, name))
    roots = [os.path.realpath(r) for r in (in_dir, work) if r]
    if not any(inside(real, r) for r in roots):
        raise Failure("file must be inside the in folder")
    try:
        # O_NONBLOCK: opening a FIFO must not wait for a writer; O_NOFOLLOW: no symlink swapped in after the check
        fd = os.open(real, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError as e:
        raise Failure(f"cannot read {name}: {e.strerror or e}") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Failure(f"{name} is not a file in the in folder")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise
