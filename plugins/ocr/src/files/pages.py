"""The page images of a source file: a PDF is rendered by poppler one page at a time, WEBP and TIFF are
converted to PNG by Pillow (installed in the plugin's image); PNG and JPEG pass through unchanged."""

import io
import math
import os
import re
import subprocess
import tempfile

from commands.check import MAX_IMAGE
from plugkit.cancel import Cancelled, Failure

MAX_PAGES = 100
MAX_PIXELS = 40_000_000  # the host server's limit, for every rendered page or decoded frame
MAX_SIDE = 10_000  # pixels
DPI = 150  # the resolution of a PDF page; a bigger page is rendered at a lower one to fit the limits above
MIN_DPI = 10  # below this a page is too big to read at all
TIMEOUT = 120  # seconds per poppler run
MAX_STDERR = 4096  # bytes of poppler's error output that are kept


class Source:
    """`count` pages; iterating yields the image bytes of each page in order, doing the work lazily.
    One-shot: `make` opens the file once (or renders from the temp folder), so iterate a Source only once."""

    def __init__(self, count, make):
        self.count = count
        self.make = make

    def __iter__(self):
        return self.make()


def _run(cmd, call, timeout):
    """Runs a command without a shell; returns (exit code, stdout, the first MAX_STDERR bytes of stderr as text).
    Failure if it cannot run or takes too long, Cancelled on cancel."""
    with tempfile.TemporaryFile() as err:
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=err)
        except OSError as e:
            raise Failure(f"cannot run {cmd[0]}: {e.strerror or e}") from None
        call.track(proc)
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise Failure(f"{cmd[0]} took too long") from None
        if call.cancelled():
            raise Cancelled()
        err.seek(0)
        return proc.returncode, out, err.read(MAX_STDERR).decode("utf-8", "replace")


def too_many(name, count):
    return Failure(f"{name} has {count} pages; at most {MAX_PAGES} pages are read")


def too_big(name, what, width, height):
    return Failure(f"{what} of {name} is {width}x{height} pixels; at most {MAX_PIXELS // 1_000_000} megapixels "
                   f"and {MAX_SIDE} pixels a side are read")


def broken(name, err, text):
    """The Failure for a poppler error: a password problem is named, anything else gets `text`."""
    if "incorrect password" in err.lower():
        return Failure(f"{name} is password-protected")
    return Failure(text)


def render_dpi(name, n, width_pt, height_pt):
    """The resolution (at most DPI) that keeps page n within MAX_PIXELS and MAX_SIDE."""
    width, height = width_pt / 72, height_pt / 72  # inches
    if width <= 0 or height <= 0:
        raise Failure(f"page {n} of {name} has no size")
    dpi = min(DPI, (MAX_SIDE - 1) / max(width, height), math.sqrt(MAX_PIXELS * 0.999 / (width * height)))
    if dpi < MIN_DPI:
        raise Failure(f"page {n} of {name} is {width:.0f}x{height:.0f} inches, too big to render")
    return math.floor(dpi * 100) / 100


def page_sizes(text):
    """{page number: (width, height) in points} from pdfinfo's `Page N size:` lines (`Page size:` is page 1)."""
    sizes = {}
    for m in re.finditer(r"^Page(?:\s+(\d+))?\s+size:\s+([\d.]+) x ([\d.]+) pts", text, re.M):
        sizes[int(m.group(1) or 1)] = (float(m.group(2)), float(m.group(3)))
    return sizes


def pdf(data, name, work, call):
    folder = tempfile.mkdtemp(prefix="ocr-", dir=work)
    path = os.path.join(os.path.abspath(folder), "in.pdf")  # absolute, so it never starts with "-"
    with open(path, "wb") as fh:
        fh.write(data)
    code, out, err = _run(["pdfinfo", "-f", "1", "-l", str(MAX_PAGES), path], call, TIMEOUT)
    text = out.decode("utf-8", "replace")
    if code != 0:
        raise broken(name, err, f"{name} is damaged or not a readable PDF")
    m = re.search(r"^Pages:\s+(\d+)", text, re.M)
    count = int(m.group(1)) if m else 0
    if count == 0:
        raise Failure(f"{name} has no pages")
    if count > MAX_PAGES:
        raise too_many(name, count)
    sizes = page_sizes(text)

    def make():
        for n in range(1, count + 1):
            if n not in sizes:
                raise Failure(f"cannot read the size of page {n} of {name}")
            dpi = render_dpi(name, n, *sizes[n])
            prefix = os.path.join(os.path.abspath(folder), "page")
            code, _, err = _run(["pdftoppm", "-r", f"{dpi:g}", "-png", "-singlefile", "-f", str(n), "-l", str(n),
                                 path, prefix], call, TIMEOUT)
            image = prefix + ".png"
            try:
                if code != 0 or not os.path.exists(image):
                    raise broken(name, err, f"cannot render page {n} of {name}")
                if os.path.getsize(image) > MAX_IMAGE:
                    raise Failure(f"page {n} of {name} is over {MAX_IMAGE // 1_000_000} MB as an image")
                with open(image, "rb") as fh:
                    yield fh.read()
            finally:
                if os.path.exists(image):
                    os.remove(image)

    return Source(count, make)


def png(frame):
    if frame.mode not in ("L", "RGB", "RGBA"):
        frame = frame.convert("RGBA" if "A" in frame.mode or "transparency" in frame.info else "RGB")
    out = io.BytesIO()
    frame.save(out, "PNG")
    return out.getvalue()


def pillow(kind, data, name):
    try:
        from PIL import Image
    except ImportError:
        raise Failure(f"cannot read {kind.upper()} images: Pillow is not installed") from None
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS

    def bad():
        return Failure(f"{name} cannot be decoded as {kind.upper()}")

    def huge():
        return Failure(f"{name} is over {MAX_PIXELS // 1_000_000} megapixels")

    def fit(frame, n):
        """Pillow only refuses an image over twice MAX_IMAGE_PIXELS, so the limit is checked here."""
        width, height = frame.size
        if width * height > MAX_PIXELS or max(width, height) > MAX_SIDE:
            raise too_big(name, f"frame {n}", width, height)

    try:
        image = Image.open(io.BytesIO(data))
        count = getattr(image, "n_frames", 1) if kind == "tiff" else 1
    except Image.DecompressionBombError:
        raise huge() from None
    except Exception:  # Pillow's decoders raise many kinds of errors on a corrupt file
        raise bad() from None
    if count > MAX_PAGES:
        raise too_many(name, count)
    fit(image, 1)

    def make():
        for n in range(count):
            try:
                image.seek(n)
            except Exception:
                raise bad() from None
            fit(image, n + 1)
            try:
                body = png(image)
            except Image.DecompressionBombError:
                raise huge() from None
            except Exception:
                raise bad() from None
            if len(body) > MAX_IMAGE:
                raise Failure(f"page {n + 1} of {name} is over {MAX_IMAGE // 1_000_000} MB as an image")
            yield body

    return Source(count, make)


def load(kind, data, name, work, call):
    """Returns a Source of the page images of the file; raises Failure before anything is sent."""
    if kind == "pdf":
        return pdf(data, name, work, call)
    if kind in ("webp", "tiff"):
        return pillow(kind, data, name)
    return Source(1, lambda: iter([data]))
