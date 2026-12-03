"""Where the result goes: a new .pdf name (or a new folder) in the out folder, never an existing file."""

import os
import secrets

from plugkit.cancel import Cancelled, Failure
from plugkit.files import plain_name

MAX_STEM_BYTES = 150  # leaves room for -N, .pdf and the .part name inside a 255-byte file name
MAX_LINK_TRIES = 100
MAX_FOLDER_TRIES = 1000


def stem_for(name, default):
    """The file name without .pdf: `name` (a plain name, .pdf added if missing) or `default`."""
    if name is None:
        return default
    try:
        name = plain_name(name, "output")
    except Failure as e:
        raise Failure(f"pdf: {e}") from None
    stem = name[:-4] if name.lower().endswith(".pdf") and len(name) > 4 else name
    if len(stem.encode()) > MAX_STEM_BYTES:
        raise Failure("pdf: output name is too long")
    return stem


def pick_name(out_dir, stem):
    """The first free path: <stem>.pdf, then <stem>-1.pdf, -2 and so on."""
    stem = stem.encode()[:MAX_STEM_BYTES].decode(errors="ignore")
    n = 0
    while True:
        path = os.path.join(out_dir, f"{stem}{f'-{n}' if n else ''}.pdf")
        if not os.path.lexists(path):
            return path
        n += 1


def remove(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def new_folder(out_dir, stem):
    """Creates <stem>-pages/ (or -1, -2 and so on) exclusively with mkdir and returns its path."""
    stem = stem.encode()[:MAX_STEM_BYTES].decode(errors="ignore")
    for n in range(MAX_FOLDER_TRIES):
        path = os.path.join(out_dir, f"{stem}-pages{f'-{n}' if n else ''}")
        try:
            os.mkdir(path, 0o755)
        except FileExistsError:
            continue
        except OSError as e:
            raise Failure(f"pdf: cannot create the folder {os.path.basename(path)}: {e.strerror or e}") from None
        return path
    raise Failure("pdf: no free folder name found")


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
            raise Failure(f"pdf: cannot write {os.path.basename(final)}: {e.strerror or e}") from None
        return part, fd
    raise Failure(f"pdf: cannot create a temporary file for {os.path.basename(final)}")


def write_part(fd, pdf, **options):
    """Saves the pikepdf document through the open `fd` of the part file (with pikepdf's save `options`) and closes it."""
    try:
        with os.fdopen(fd, "wb") as fh:
            pdf.save(fh, **options)
    except OSError as e:
        raise Failure(f"pdf: cannot write the output file: {e.strerror or e}") from None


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
                raise Failure(f"pdf: cannot write {os.path.basename(final)}: {e.strerror or e}") from None
            remove(part)
            return final
    raise Failure("pdf: no free output name found")
