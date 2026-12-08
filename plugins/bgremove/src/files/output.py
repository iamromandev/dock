"""Writing the clean file without ever replacing one. Adapted from plugins/clip (plugins cannot import each other)."""

import os
import secrets

from plugkit.cancel import Cancelled, Failure

MAX_LINK_TRIES = 100


def make_part(out_dir, final):
    """A new, empty hidden .part file only this run owns: its name is random and it is created exclusively."""
    for _ in range(10):
        part = os.path.join(out_dir, f".{os.path.basename(final)}.{secrets.token_hex(4)}.part")
        try:
            os.close(os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644))
        except FileExistsError:
            continue
        except OSError as e:
            raise Failure(f"bgremove: cannot write {os.path.basename(final)}: {e.strerror or e}") from None
        return part
    raise Failure(f"bgremove: cannot create a temporary file for {os.path.basename(final)}")


def remove(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def publish(part, final, call, again):
    """Links `part` to `final` (the next free name from `again()` if that one appeared meanwhile; never replacing a file),
    removes the part and returns the final path. Held under the call lock, after the cancel check."""
    with call.lock:
        if call.cancelled():
            raise Cancelled()
        for _ in range(MAX_LINK_TRIES):
            try:
                os.link(part, final)
            except FileExistsError:
                final = again()
                continue
            except OSError as e:
                raise Failure(f"bgremove: cannot write {os.path.basename(final)}: {e.strerror or e}") from None
            remove(part)
            return final
    raise Failure("bgremove: no free output name found")
