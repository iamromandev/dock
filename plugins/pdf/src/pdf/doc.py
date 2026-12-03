"""Opening a PDF safely (limits, readable error messages) and describing one."""

import os
import re
import stat
import unicodedata
import zlib

import pikepdf

from plugkit import env
from plugkit.cancel import Cancelled, Failure
from plugkit.files import resolve_source

DEFAULT_MAX_BYTES = 500 << 20
DEFAULT_MAX_PAGES = 5000
MERGE_FACTOR = 4  # merge may read this many times DOCK_PDF_MAX_BYTES in all
SAMPLE_PAGES = 10
MAX_STREAM_BYTES = 16 << 20  # a content stream over this (as stored or once inflated) is not scanned for text
TEXT_OPS = ("Tj", "TJ", "'", '"')


def max_bytes():
    return env.positive_int("DOCK_PDF_MAX_BYTES", DEFAULT_MAX_BYTES)


def max_pages():
    return env.positive_int("DOCK_PDF_MAX_PAGES", DEFAULT_MAX_PAGES)


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000


def clean(text, limit=200):
    """One printable line: format characters (bidi marks, zero-width) are dropped, control characters become spaces,
    and the text is cut at `limit`."""
    text = "".join(c for c in str(text) if unicodedata.category(c) != "Cf")
    return re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", text).strip()[:limit]


def source(name, ctx):
    """(path, size) of the input file: inside the in folder, and within DOCK_PDF_MAX_BYTES."""
    path = resolve_source(name, ctx.in_dir, ctx.work, "pdf")
    size = os.stat(path).st_size
    _check_size(name, size)
    return path, size


def _check_size(name, size):
    limit = max_bytes()
    if size > limit:
        raise Failure(f"pdf: {clean(name, 100)} is {human(size)}, over the limit DOCK_PDF_MAX_BYTES={limit}")


def open_file(name, ctx):
    """The input opened once: the path is validated, then that one file is opened without following a link and its
    size is read from the open file, so the size check and the parse see the same file."""
    path = resolve_source(name, ctx.in_dir, ctx.work, "pdf")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise Failure(f"pdf: cannot read {clean(name, 100)}: {e.strerror or e}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise Failure(f"pdf: {clean(name, 100)} is not a file in the in folder")
        _check_size(name, info.st_size)
        return os.fdopen(fd, "rb"), path
    except BaseException:
        os.close(fd)
        raise


def check_total(sizes):
    """Failure when the files merge reads add up to more than 4 times DOCK_PDF_MAX_BYTES."""
    limit = max_bytes() * MERGE_FACTOR
    if sum(sizes) > limit:
        raise Failure(f"pdf: merge inputs total {human(sum(sizes))}, over {MERGE_FACTOR} times DOCK_PDF_MAX_BYTES "
                      f"(limit {limit} bytes)")


def _reason(error, path, shown):
    text = str(error)
    return clean(text.splitlines()[0] if text else type(error).__name__, 150).replace(path, shown)


def _close_both(pdf, fh):
    """Makes pdf.close() close the file the document reads from as well."""
    close = pdf.close

    def both():
        try:
            close()
        finally:
            fh.close()

    pdf.close = both


MAX_TRIES = 3  # password prompts per input
MAX_PASSWORD = 1000  # characters


def ask_password(ctx, shown, confirm=False, title=None):
    """The password the user types into a form (asked twice with `confirm`); Cancelled when the form is cancelled,
    Failure for an empty or odd answer. The password is returned, never put in a message."""
    fields = [{"name": "password", "label": "Password", "type": "text", "secret": True}]
    if confirm:
        fields.append({"name": "confirm", "label": "Password again", "type": "text", "secret": True})
    answer = ctx.ask("form", {"title": title or f"Password for {shown}", "fields": fields})
    if answer.get("eof"):
        raise Cancelled()
    values = answer.get("values")
    values = values if isinstance(values, dict) else {}
    password = values.get("password")
    if not isinstance(password, str) or not password or len(password) > MAX_PASSWORD:
        raise Failure("pdf: no password given")
    try:
        password.encode()
    except UnicodeEncodeError:  # a lone surrogate: its text must not reach an error
        raise Failure("pdf: the password has characters that cannot be used") from None
    if confirm and values.get("confirm") != password:
        raise Failure("pdf: the two passwords do not match")
    return password


def _parse(fh, ctx, shown, attempt_recovery, known):
    """pikepdf.open on the open file; a file that needs a password asks for it, up to MAX_TRIES times. `known` is a
    one-item list that holds the last password tried, so a second parse of the same file starts with it."""
    for attempt in range(MAX_TRIES + 1):
        fh.seek(0)
        try:
            return pikepdf.open(fh, password=known[0], attempt_recovery=attempt_recovery)
        except pikepdf.PasswordError:
            if attempt == MAX_TRIES:
                raise Failure(f"pdf: wrong password for {shown}") from None
        known[0] = ask_password(ctx, shown)
    raise AssertionError("unreachable")


def open_pdf(name, ctx, pages_limit):
    """The pikepdf document of the input `name`. Failure for a file that is missing, too big, damaged or truncated
    (no recovery is attempted), empty or over `pages_limit` pages. A file that needs a password asks for it through
    a form (3 tries). Close it with pdf.close()."""
    return open_recovering(name, ctx, pages_limit, recover=False)[0]


def open_recovering(name, ctx, pages_limit, recover=True):
    """(pdf, recovered): like open_pdf, but with `recover` a damaged file is retried with pikepdf's repair and
    `recovered` is True when only that worked (the pages may be incomplete)."""
    fh, path = open_file(name, ctx)
    shown = clean(name, 100)
    pdf = None
    recovered = False
    known = [""]
    try:
        try:
            pdf = _parse(fh, ctx, shown, False, known)
        except pikepdf.PdfError as e:
            if not recover:
                raise Failure(f"pdf: {shown} is damaged or truncated ({_reason(e, path, shown)})") from None
            try:
                pdf = _parse(fh, ctx, shown, True, known)
            except pikepdf.PdfError as e2:
                raise Failure(f"pdf: {shown} is damaged or truncated ({_reason(e2, path, shown)})") from None
            recovered = True
        except (OSError, ValueError, RuntimeError) as e:
            raise Failure(f"pdf: {shown} is not a readable PDF ({_reason(e, path, shown)})") from None
        _close_both(pdf, fh)
        try:
            count = len(pdf.pages)
        except pikepdf.PdfError as e:
            raise Failure(f"pdf: {shown} is damaged or truncated ({_reason(e, path, shown)})") from None
        if count == 0:
            raise Failure(f"pdf: {shown} has no pages")
        if count > pages_limit:
            raise Failure(f"pdf: {shown} has {count} pages, over the limit DOCK_PDF_MAX_PAGES={pages_limit}")
    except BaseException:
        if pdf is not None:
            pdf.close()
        fh.close()
        raise
    return pdf, recovered


def _inherited(obj, key):
    """The value of a page attribute, looked up through the /Parent chain like a reader does."""
    for _ in range(64):
        if obj is None:
            return None
        if key in obj:
            return obj[key]
        obj = obj.get("/Parent")
    return None


def rotation(page):
    try:
        return int(_inherited(page.obj, "/Rotate") or 0) % 360
    except (TypeError, ValueError, pikepdf.PdfError):
        return 0


def _small(stream):
    """True when the content stream is within MAX_STREAM_BYTES as stored and, for a plain Flate stream, once inflated.
    The inflate stops one byte past the limit, so a stream that expands enormously is never fully read."""
    limit = MAX_STREAM_BYTES
    try:
        if int(stream.get("/Length", 0)) > limit:
            return False
        raw = stream.read_raw_bytes()
        if len(raw) > limit:
            return False
        kind = stream.get("/Filter")
        kinds = [] if kind is None else [str(k) for k in kind] if isinstance(kind, pikepdf.Array) else [str(kind)]
        if kinds == ["/FlateDecode"]:
            try:
                return len(zlib.decompressobj().decompress(raw, limit + 1)) <= limit
            except zlib.error:
                return True  # unreadable: the parse fails and is treated as no text
    except (TypeError, ValueError, pikepdf.PdfError):
        return False
    return True


def _scan(target, streams, resources, depth):
    """True when the content shows text, False when it does not, None when a stream was too big to scan. A Form
    XObject drawn with Do is scanned once (depth 1), with its own resources or else the caller's."""
    if not all(_small(s) for s in streams):
        return None
    try:
        ops = pikepdf.parse_content_stream(target)
    except (pikepdf.PdfError, ValueError, TypeError):
        return False
    fonts = resources is not None and "/Font" in resources
    unknown = False
    for op in ops:
        name = str(op.operator)
        if name in TEXT_OPS and fonts:
            return True
        if name == "Do" and depth == 0 and resources is not None and "/XObject" in resources:
            try:
                xobject = resources["/XObject"].get(str(op.operands[0]))
            except (IndexError, TypeError, pikepdf.PdfError):
                continue
            if xobject is not None and xobject.get("/Subtype") == "/Form":
                found = _scan(xobject, [xobject], xobject.get("/Resources", resources), 1)
                if found:
                    return True
                unknown = unknown or found is None
    return None if unknown else False


def _has_text(page):
    contents = page.obj.get("/Contents")
    streams = [] if contents is None else list(contents) if isinstance(contents, pikepdf.Array) else [contents]
    return _scan(page, streams, _inherited(page.obj, "/Resources"), 0)


def sample_indexes(count):
    """Up to 10 page indexes spread evenly from the first page to the last."""
    n = min(SAMPLE_PAGES, count)
    return [0] if n == 1 else sorted({round(i * (count - 1) / (n - 1)) for i in range(n)})


def text_layer(pdf):
    """"yes", "no" or "mixed" from up to 10 pages spread over the document, "unknown" when none could be scanned."""
    found = {r for i in sample_indexes(len(pdf.pages)) if (r := _has_text(pdf.pages[i])) is not None}
    return "unknown" if not found else "mixed" if len(found) == 2 else "yes" if found == {True} else "no"


def _date(raw):
    m = re.fullmatch(r"D:(\d{4})(\d{2})(\d{2})(?:(\d{2})(\d{2})(\d{2})?)?.*", raw)
    if not m:
        return raw
    y, mo, d, h, mi, s = m.groups()
    return f"{y}-{mo}-{d}" + (f" {h}:{mi}:{s or '00'}" if h else "")


def describe(pdf, recovered=False):
    """The facts `info` reports, as plain JSON values (None for what the file does not say)."""
    meta = pdf.docinfo

    def field(key):
        value = meta.get(key)
        return clean(value) if value is not None else None

    width = height = None
    try:
        page = pdf.pages[0]
        box = [float(x) for x in page.mediabox]
        width, height = abs(box[2] - box[0]), abs(box[3] - box[1])
        if rotation(page) in (90, 270):
            width, height = height, width
        unit = float(page.obj.get("/UserUnit", 1))
        if unit > 0:
            width, height = width * unit, height * unit
    except (TypeError, ValueError, KeyError, pikepdf.PdfError):
        pass
    created = field("/CreationDate")
    return {
        "pages": len(pdf.pages),
        "width_pt": None if width is None else round(width, 1) if width % 1 else int(width),
        "height_pt": None if height is None else round(height, 1) if height % 1 else int(height),
        "width_mm": None if width is None else round(width * 25.4 / 72, 1),
        "height_mm": None if height is None else round(height * 25.4 / 72, 1),
        "version": pdf.pdf_version,
        "title": field("/Title"),
        "author": field("/Author"),
        "creator": field("/Creator"),
        "producer": field("/Producer"),
        "created": None if created is None else _date(created),
        "encrypted": bool(pdf.is_encrypted),
        "text_layer": text_layer(pdf),
        "recovered": recovered,
    }
