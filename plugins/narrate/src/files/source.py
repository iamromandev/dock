"""Reading the text file to narrate."""

import os
import stat

from commands.check import MAX_FILE
from plugkit import files as kitfiles
from plugkit.cancel import Failure


def read_source(name, in_dir, work):
    """Returns (file name, text) of a .md or .txt file in the in folder; raises Failure."""
    if not name.lower().endswith((".md", ".txt")):
        raise Failure("file must end with .md or .txt")
    real = kitfiles.resolve_source(name, in_dir, work, "narrate")
    try:
        # O_NONBLOCK: opening a FIFO must not wait for a writer; O_NOFOLLOW: no symlink swapped in after the check
        fd = os.open(real, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise Failure(f"{name} is not a file in the in folder")
            if info.st_size > MAX_FILE:
                raise Failure(f"{name} is larger than {MAX_FILE} bytes")
            data = b""
            while len(data) <= MAX_FILE:
                block = os.read(fd, MAX_FILE + 1 - len(data))
                if not block:
                    break
                data += block
        finally:
            os.close(fd)
    except OSError as e:
        raise Failure(f"cannot read {name}: {e.strerror or e}") from None
    if len(data) > MAX_FILE:
        raise Failure(f"{name} is larger than {MAX_FILE} bytes")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Failure(f"{name} is not valid UTF-8 text") from None
    return os.path.basename(real), text.replace("\r\n", "\n").replace("\r", "\n")
