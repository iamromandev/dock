"""Where the page goes: a new .md name in the out folder, never an existing file."""

import os
import re
import secrets
import unicodedata
import urllib.parse

from plugkit.cancel import Cancelled, Failure
from plugkit.files import plain_name

MAX_SLUG = 80
MAX_STEM_BYTES = 150  # leaves room for -N, .md and the .part name inside a 255-byte file name
MAX_LINK_TRIES = 100


def slug(text):
    """Lowercase ASCII words joined by dashes, at most 80 characters; "" when nothing is left."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")[:MAX_SLUG].strip("-")


def stem_for(title, target, name):
    """The file name without .md: `name` (plain, .md added if missing) or the slug of the title, else of the last URL
    path segment (without its extension), else of the host."""
    if name is not None:
        name = plain_name(name, "output")
        stem = name[:-3] if name.lower().endswith(".md") and len(name) > 3 else name
        if len(stem.encode()) > MAX_STEM_BYTES:
            raise Failure("output name is too long")
        return stem
    segment = urllib.parse.unquote(target.path.partition("?")[0].rstrip("/").rpartition("/")[2])
    root, ext = os.path.splitext(segment)
    candidates = [title or "", root if re.fullmatch(r"\.[A-Za-z0-9]{1,5}", ext) else segment, target.host]
    return next((s for s in map(slug, candidates) if s), "page")


def pick_name(out_dir, stem):
    """The first free path: <stem>.md, then <stem>-1.md, -2 and so on."""
    stem = stem.encode()[:MAX_STEM_BYTES].decode(errors="ignore")
    n = 0
    while True:
        path = os.path.join(out_dir, f"{stem}{f'-{n}' if n else ''}.md")
        if not os.path.lexists(path):
            return path
        n += 1


def remove(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def make_part(out_dir, final):
    """(path, fd) of a new, empty .part file only this run owns: its name is random and it is created exclusively,
    never through a link. The caller writes through the fd (write_part closes it)."""
    for _ in range(10):
        part = os.path.join(out_dir, f".{os.path.basename(final)}.{secrets.token_hex(4)}.part")
        try:
            fd = os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644)
        except FileExistsError:
            continue
        except OSError as e:
            raise Failure(f"web: cannot write {os.path.basename(final)}: {e.strerror or e}") from None
        return part, fd
    raise Failure(f"web: cannot create a temporary file for {os.path.basename(final)}")


def write_part(fd, text):
    """Writes `text` through the open `fd` of the part file and closes it."""
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(text.encode("utf-8"))
    except OSError as e:
        raise Failure(f"web: cannot write the output file: {e.strerror or e}") from None


def publish(part, final, call, out_dir, stem):
    """Links `part` to `final` (the next -N name if that one appeared meanwhile; never replacing a file), removes
    the part and returns the final path. Held under the call lock, after the cancel check, so a cancel never lands halfway."""
    with call.lock:
        if call.cancelled():
            raise Cancelled()
        for _ in range(MAX_LINK_TRIES):
            try:
                os.link(part, final)
            except FileExistsError:
                final = pick_name(out_dir, stem)
                continue
            except OSError as e:
                raise Failure(f"web: cannot write {os.path.basename(final)}: {e.strerror or e}") from None
            remove(part)
            return final
    raise Failure("web: no free output name found")
