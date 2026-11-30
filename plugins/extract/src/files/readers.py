"""Readers: sniffing the format of an archive and reading its entries (zip, tar, a single compressed file)."""

import bz2
import gzip
import lzma
import os
import stat
import tarfile
import time
import zipfile
import zlib
from compression import zstd

from plugkit.cancel import Failure, stop_if_cancelled
from text.names import MAX_NAME, TAR_SUFFIXES, single_name
from work.checker import Entry, too_many_entries

BLOCK = 1 << 20  # bytes read, written and checked per step
MAX_HEADER = 4 * 1024**2  # bytes of one tar member's headers (a PAX or GNU long-name header is held in memory)
MAGIC = {"gz": b"\x1f\x8b", "bz2": b"BZh", "xz": b"\xfd7zXZ\x00", "zst": b"\x28\xb5\x2f\xfd"}
# what a decompressor or archive reader raises on damaged data
DAMAGE = (zipfile.BadZipFile, tarfile.TarError, EOFError, lzma.LZMAError, zlib.error, zstd.ZstdError, OSError,
          ValueError, NotImplementedError, RuntimeError)


class Damaged(Exception):
    """The archive's data is bad; `reason` is the decompressor's or reader's message."""

    def __init__(self, reason):
        super().__init__(str(reason) or type(reason).__name__)


def decompressor(comp, fh):
    if comp == "gz":
        return gzip.GzipFile(fileobj=fh)
    return {"bz2": bz2.BZ2File, "xz": lzma.LZMAFile, "zst": zstd.ZstdFile}[comp](fh)


class CountingReader:
    """The bytes of a tar (already decompressed) as tarfile reads them, in "r:" mode: forward only, so tarfile's
    reads and seeks all pass through here. Every byte read or skipped counts against the byte limit and the stream's
    compression ratio (with `limits`), each read checks for a cancel, and a member's headers (a PAX or GNU long name
    is held whole in memory by tarfile) may not pass MAX_HEADER: tarfile asks for big headers in 1 MiB reads, so the
    size of a read says nothing; what a member's header reads add up to does."""

    def __init__(self, raw, stop, limits=None, archive_size=None):
        self.raw, self.stop, self.limits, self.archive_size = raw, stop, limits, archive_size
        self.pos = 0
        self.in_header = True  # tarfile reads the first header while it opens
        self.header_bytes = 0

    def begin_header(self):
        self.in_header, self.header_bytes = True, 0

    def tell(self):
        return self.pos

    def seekable(self):
        return True

    def close(self):
        pass

    def read(self, n=-1):
        if n is None or n < 0 or n > MAX_HEADER:
            raise Failure(f"the tar asks for a read of {n} bytes (over the {MAX_HEADER} byte limit)")
        return self.take(n, self.in_header)

    def seek(self, offset, whence=os.SEEK_SET):
        if whence != os.SEEK_SET or offset < self.pos:
            raise tarfile.ReadError("the tar data is out of order")
        while self.pos < offset:  # skipping is reading: the skipped bytes count too
            if not self.take(min(BLOCK, offset - self.pos), False):
                break
        return self.pos

    def take(self, n, header):
        self.stop()
        data = self.raw.read(n)
        self.pos += len(data)
        if header:
            self.header_bytes += len(data)
            if self.header_bytes > MAX_HEADER:
                raise Failure(f"a tar header is over {MAX_HEADER} bytes (the archive is damaged or hostile)")
        if self.limits:
            if self.pos > self.limits.max_bytes:
                raise Failure(f"the unpacked data is over {self.limits.max_bytes} bytes "
                               "(limit DOCK_EXTRACT_MAX_BYTES)")
            if self.pos > BLOCK and self.pos / max(self.archive_size or 1, 1) > self.limits.ratio:
                raise Failure(f"the archive unpacks over {self.limits.ratio}:1 (compression ratio limit)")
        return data


def open_tar(counting):
    return tarfile.open(fileobj=counting, mode="r:")  # the caller closes it; reads the first header


def sniff(fh, name=""):
    """(format, compression): ("zip", None), ("tar", None|comp) or ("single", comp). Failure if unsupported; Damaged
    for a tar that does not parse, when its content (a "ustar" magic) or the archive's name says it is a tar."""
    fh.seek(0)
    head = fh.read(8)
    comp = next((c for c, magic in MAGIC.items() if head.startswith(magic)), None)
    fh.seek(0)
    if comp is None and head[:4] in (b"PK\x03\x04", b"PK\x05\x06") and zipfile.is_zipfile(fh):
        return "zip", None
    fh.seek(0)
    raw = decompressor(comp, fh) if comp else fh
    try:
        with open_tar(CountingReader(raw, stop_if_cancelled)):  # a member, or none for a valid empty tar
            pass
        return "tar", comp
    except (*DAMAGE, StopIteration) as e:
        failure = e
    finally:
        if comp:
            raw.close()
    fh.seek(0)
    first = b""
    try:
        first = (decompressor(comp, fh) if comp else fh).read(512)
    except DAMAGE:
        pass  # no readable start: only the name can say
    if first[257:262] == b"ustar" or name.lower().endswith(TAR_SUFFIXES):
        raise Damaged(failure)
    if comp:
        return "single", comp
    raise Failure("unsupported archive format")


class CryptBody:
    """An encrypted entry's body: a bad password shows up as an error or a CRC mismatch, on any such entry."""

    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.body.close()
        return False

    def read(self, n=-1):
        try:
            return self.body.read(n)
        except (zipfile.BadZipFile, RuntimeError, zlib.error, EOFError):
            raise Failure("wrong password") from None


def zip_kind(info):
    mode = info.external_attr >> 16
    if info.is_dir() or stat.S_ISDIR(mode):
        return "dir"
    if stat.S_ISLNK(mode):
        return "symlink"
    if stat.S_IFMT(mode) in (stat.S_IFCHR, stat.S_IFBLK, stat.S_IFIFO, stat.S_IFSOCK):
        return "special"
    return "file"


class ZipReader:
    def __init__(self, fh, limits, stop, password=None):
        """`password` is bytes (or None); no error raised here or below may carry its text."""
        self.stop = stop
        self.zf = zipfile.ZipFile(fh)
        self.password = password
        if password:
            self.zf.setpassword(password)
        self.archive_size = None
        try:
            infos = self.zf.infolist()
            if len(infos) > limits.max_entries:  # before anything is summed or written
                raise Failure(too_many_entries(limits))
            total = 0
            for info in infos:
                stop()
                if not info.is_dir():
                    total += info.file_size
            self.total = total or None
        except BaseException:
            self.zf.close()
            raise

    def open(self, info):
        encrypted = bool(info.flag_bits & 0x1)
        try:
            body = self.zf.open(info)
        except NotImplementedError:  # a compression method zipfile cannot read (deflate64, ...)
            raise Failure("unsupported zip compression") from None
        except (zipfile.BadZipFile, RuntimeError, zlib.error, EOFError):
            if encrypted:  # "Bad password for file ..."; the text is replaced, whatever it holds
                raise Failure("wrong password") from None
            raise
        except Exception:
            if encrypted:
                raise Failure("cannot read an encrypted entry") from None
            raise
        return CryptBody(body) if encrypted else body

    def entries(self):
        for info in self.zf.infolist():
            self.stop()
            mode = info.external_attr >> 16
            kind = zip_kind(info)
            encrypted = "aes" if info.compress_type == 99 else "zipcrypto" if info.flag_bits & 0x1 else None
            when = None
            try:
                when = time.mktime((*info.date_time, 0, 0, -1))
            except (OverflowError, ValueError):
                pass
            # orig_filename: the name as stored; filename is cut at a NUL, which would hide the rest from check_name
            entry = Entry(info.orig_filename, kind, info.file_size, (mode & 0o7777) or None, when,
                          encrypted=encrypted, packed=info.compress_size)
            if encrypted and not (encrypted == "zipcrypto" and self.password):
                pass  # not read: listed only (AES, or no password)
            elif kind == "symlink":
                try:
                    with self.open(info) as body:
                        entry.target = body.read(MAX_NAME + 1).decode("utf-8", "surrogateescape")
                except Failure as e:  # told when the entry is checked, so a listing can mark the row
                    entry.problem = str(e)
                except DAMAGE as e:
                    entry.problem = f"archive is damaged: {e or type(e).__name__}"
            elif kind == "file":
                entry.open = lambda info=info: self.open(info)
            yield entry

    def close(self):
        self.zf.close()


class TarReader:
    def __init__(self, fh, comp, size, limits, stop):
        self.raw = decompressor(comp, fh) if comp else fh
        self.src = CountingReader(self.raw, stop, limits, size)
        try:
            self.tf = open_tar(self.src)
        except BaseException:
            self.close_raw(comp)
            raise
        self.comp = comp
        self.archive_size = size
        self.total = None

    def close_raw(self, comp):
        if comp:
            self.raw.close()

    def entries(self):
        while True:
            self.src.begin_header()
            m = self.tf.next()
            self.src.in_header = False
            if m is None:
                return
            kind = ("dir" if m.isdir() else "symlink" if m.issym() else "hardlink" if m.islnk()
                    else "file" if m.isreg() else "special")
            entry = Entry(m.name, kind, m.size, m.mode, m.mtime, m.linkname if kind in ("symlink", "hardlink") else None)
            if kind == "file":
                entry.open = lambda m=m: self.tf.extractfile(m)
            yield entry

    def close(self):
        self.tf.close()
        self.close_raw(self.comp)


class SingleReader:
    def __init__(self, fh, comp, name, size):
        self.fh, self.comp, self.name = fh, comp, name
        self.archive_size = size
        self.total = None

    def entries(self):
        yield Entry(self.name, "file", size=None, open=lambda: decompressor(self.comp, self.fh))

    def close(self):
        pass


def build_reader(kind, fh, comp, archive, size, limits, password=None):
    try:  # opening reads the archive's start (zip: the directory; tar: the first header)
        if kind == "zip":
            return ZipReader(fh, limits, stop_if_cancelled, password)
        if kind == "tar":
            return TarReader(fh, comp, size, limits, stop_if_cancelled)
        return SingleReader(fh, comp, single_name(archive), size)
    except DAMAGE as e:
        raise Damaged(e) from None


def guarded(entries):
    """The reader's entries, with a damaged archive's errors told as Damaged."""
    it = iter(entries)
    while True:
        try:
            entry = next(it)
        except StopIteration:
            return
        except DAMAGE as e:
            raise Damaged(e) from None
        yield entry
