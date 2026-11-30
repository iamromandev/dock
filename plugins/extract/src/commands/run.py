"""The extract command: checks the inputs, unpacks (or lists) the archive and publishes the new folder."""

import os
import shutil
import tempfile
import zipfile

from files.listing import human, list_archive, matcher
from files.readers import DAMAGE, Damaged, build_reader, guarded, sniff, zip_kind
from files.source import resolve_source
from files.writer import Extractor, write_error
from plugkit import env, rpc, ui
from plugkit.cancel import Cancelled, Failure, stop_if_cancelled
from text.names import check_name, dest_name
from work.checker import DEFAULT_MAX_BYTES, DEFAULT_MAX_ENTRIES, Limits, check_declared, too_many_entries
from work.progress import Progress

MAX_FILES_LISTED = 1000


def zip_password(fh, archive, limits, patterns, ctx):
    """The password (bytes) for a zip with ZipCrypto entries that would be extracted, asked of the host once; None when
    no such entry exists. AES anywhere refuses the run before any question, and so do the declared-size and --only
    checks that would refuse it anyway. The host closing the conversation (eof) stops the run like a cancel."""
    fh.seek(0)
    with zipfile.ZipFile(fh) as zf:
        infos = zf.infolist()
        if len(infos) > limits.max_entries:
            raise Failure(too_many_entries(limits))
        encrypted = False
        total = 0
        for info in infos:
            stop_if_cancelled()
            if info.compress_type == 99:
                raise Failure("AES-encrypted zips are not supported")
            encrypted = encrypted or (bool(info.flag_bits & 0x1) and not info.is_dir())
            if not info.is_dir():
                total += info.file_size
        if not encrypted:
            return None
        keep, matched, needed = matcher(patterns), False, False
        for info in infos:  # a hostile name fails the run later anyway; say so before asking
            stop_if_cancelled()
            name = check_name(info.orig_filename)
            if name and keep(name):
                matched = True
                needed = needed or (bool(info.flag_bits & 0x1) and zip_kind(info) != "dir")
    if not needed:
        return None
    check_declared(total, limits)
    if patterns and not matched:
        raise Failure("no entry matches --only")
    result = ctx.ask("form", {"title": f"Password for {archive}", "fields": [
        {"name": "password", "label": "Password", "type": "text", "secret": True}]})
    if result.get("eof"):
        raise Cancelled()
    values = result.get("values")
    password = values.get("password") if isinstance(values, dict) else None
    if not isinstance(password, str) or not password:  # an empty answer or an odd one
        raise Failure("no password given")
    try:
        return password.encode()
    except UnicodeEncodeError:  # a lone surrogate: its text must not reach the error
        raise Failure("no password given") from None


def unpack(fh, kind, comp, archive, dest, cwd, limits, patterns=(), password=None):
    size = os.fstat(fh.fileno()).st_size
    fh.seek(0)
    try:
        temp = tempfile.mkdtemp(prefix=".extract-", suffix=".part", dir=cwd)  # mode 0o700
    except OSError as e:
        raise write_error(e) from None
    reader = ex = None
    renamed = False
    try:
        reader = build_reader(kind, fh, comp, archive, size, limits, password)
        check_declared(reader.total, limits)
        progress = Progress(reader.total)
        ex = Extractor(temp, limits, progress.update, stop_if_cancelled, reader.archive_size, matcher(patterns))
        ui.bar(progress.percent())
        kept = 0
        for entry in guarded(reader.entries()):
            kept += ex.add(entry)
        if patterns and not kept:
            raise Failure("no entry matches --only")
        files = ex.finish()
        stop_if_cancelled()
        target = os.path.join(cwd, dest)
        if os.path.lexists(target):
            raise Failure(f"{dest} already exists")
        try:
            os.rename(temp, target)  # only now does the destination appear
        except OSError as e:
            raise write_error(e, dest) from None
        renamed = True
    finally:
        if ex:
            ex.close()
        if reader:
            reader.close()
        if not renamed:
            shutil.rmtree(temp, ignore_errors=True)  # only the folder this run made
    paths = [os.path.join(target, *p) for p in files[:MAX_FILES_LISTED]]
    ui.bar(100, done=True)
    links = len(ex.links)
    said = f"{len(files)} file{'s' if len(files) != 1 else ''}" + (
        f" and {links} link{'s' if links != 1 else ''}" if links else "")
    ui.say("info", f"extracted {said} ({human(ex.written)}) into {dest}/")
    return {"dir": target, "files": paths, "truncated": len(files) > MAX_FILES_LISTED}


def run(inputs, ctx):
    file = rpc.require_str(inputs, "file")
    dirname, listing, only = (inputs.get(k) for k in ("dir", "list", "only"))
    if not isinstance(dirname, str | None) or not isinstance(only, str | None) or not isinstance(listing, bool | None):
        raise Failure("dir and only must be strings and list a boolean", -32602)
    try:
        limits = Limits(env.positive_int("DOCK_EXTRACT_MAX_BYTES", DEFAULT_MAX_BYTES),
                        env.positive_int("DOCK_EXTRACT_MAX_ENTRIES", DEFAULT_MAX_ENTRIES))
        patterns = [p for p in (item.strip() for item in (only or "").split(",")) if p]
        with resolve_source(file, ctx.in_dir, ctx.work) as fh:
            archive = os.path.basename(file.rstrip("/")) or "archive"
            kind, comp = sniff(fh, archive)
            if listing:
                return list_archive(fh, kind, comp, archive, limits, patterns)
            dest = dest_name(archive, dirname, ctx.cwd)
            password = zip_password(fh, archive, limits, patterns, ctx) if kind == "zip" else None
            return unpack(fh, kind, comp, archive, dest, ctx.cwd, limits, patterns, password)
    except Damaged as e:
        raise Failure(f"archive is damaged: {e}") from None
    except DAMAGE as e:
        raise Failure(f"archive is damaged: {e or type(e).__name__}") from None
