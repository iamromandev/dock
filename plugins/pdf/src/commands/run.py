"""The pdf command: checks the request, then runs one action. Every write goes to an exclusive .part file and is
published by linking it into place, so a file is never replaced and a cancel leaves nothing behind."""

import os

import pikepdf

from files import output
from pdf import doc, pictures, shrink
from pdf.ranges import parse_ranges
from plugkit import rpc, ui
from plugkit.cancel import Cancelled, Failure

USAGE = -32602  # the host answers a usage error with this code, not a plain failure
ACTIONS = ("info", "merge", "split", "pages", "rotate", "compress", "decrypt", "encrypt", "images")
ANGLES = (90, 180, 270)


def usage(message):
    return Failure(f"pdf: {message}", USAGE)


MAX_FILES = 200  # most files one merge takes


def clean_stem(name, room=0):
    """The input's file name without its extension, for use in an output name: no control or format characters,
    and short enough that `room` more bytes still fit in MAX_STEM_BYTES."""
    stem = doc.clean(os.path.splitext(os.path.basename(name))[0], 1000) or "document"
    return stem.encode()[:output.MAX_STEM_BYTES - room].decode(errors="ignore").strip() or "document"


def stem_of(name, suffix):
    return clean_stem(name, len(suffix.encode())) + suffix


def edit_pdf(name, ctx, pages_limit, warn=True):
    """open_pdf for an input whose pages go into a new file, which carries no encryption unless the action adds it:
    says so when the input was encrypted (it opened, so with a password or with only owner restrictions)."""
    pdf = doc.open_pdf(name, ctx, pages_limit)
    if warn and pdf.is_encrypted:
        ui.say("warn", f"{doc.clean(name, 100)} had owner restrictions (printing/copying); the new file has none")
    return pdf


def check_shape(action, files, inputs):
    """Raises a usage error when the files and flags do not fit the action; returns the angle for rotate."""
    count = len(files)
    if action in ("info", "split", "compress", "decrypt", "encrypt") and count != 1:
        raise usage(f"{action} takes exactly one file")
    if action == "merge" and count < 2:
        raise usage("merge needs two or more files")
    if action == "merge" and count > MAX_FILES:
        raise usage(f"merge takes at most {MAX_FILES} files")
    if action == "pages" and count != 2:
        raise usage("pages takes a file and a page range, e.g. pdf pages report.pdf 1-3,5")
    if action == "rotate" and count != 2:
        raise usage("rotate takes a file and an angle: 90, 180 or 270")
    if action == "images" and count < 1:
        raise usage("images needs one or more image files")
    for flag, key, only in (("--every", "every", "split"), ("--pages", "pages", "rotate"),
                            ("--quality", "quality", "compress")):
        if inputs.get(key) is not None and action != only:
            raise usage(f"{flag} applies to {only} only")
    if action == "compress":
        try:
            shrink.level_of(inputs.get("quality"))
        except Failure as e:
            raise usage(str(e).removeprefix("pdf: ")) from None
    if action == "split" and inputs.get("out") is not None:
        raise usage("split writes a new folder; -o is not supported")
    every = inputs.get("every")
    if every is not None and (not isinstance(every, int) or isinstance(every, bool) or every < 1):
        raise usage("--every must be 1 or more")
    if action == "rotate":
        if files[1] not in {str(a) for a in ANGLES}:
            raise usage(f"the angle must be 90, 180 or 270, not {doc.clean(files[1], 20)!r}")
        return int(files[1])
    return None


def run(inputs, ctx):
    action = rpc.require_str(inputs, "action").lower()
    files = inputs.get("files")
    if not isinstance(files, list) or not all(isinstance(f, str) and f for f in files):
        raise usage("files must be a list of file names")
    if action not in ACTIONS:
        raise usage(f"unknown action '{doc.clean(action, 40)}'; use one of: {', '.join(ACTIONS)}")
    name = rpc.optional_str(inputs, "out") or None
    angle = check_shape(action, files, inputs)
    pages_limit = doc.max_pages()
    if action == "info":
        return info(files[0], ctx, pages_limit)
    if action == "split":
        return split(files[0], inputs.get("every") or 1, ctx, pages_limit)
    default = {"merge": "-merged", "pages": "-pages", "rotate": "-rotated", "compress": "-compressed",
               "decrypt": "-decrypted", "encrypt": "-encrypted", "images": ""}[action]
    stem = output.stem_for(name, stem_of(files[0], default))  # a bad -o name fails before any work
    if action == "compress":
        return compress(files[0], shrink.level_of(inputs.get("quality")), stem, ctx, pages_limit)
    if action == "decrypt":
        return write(ctx, stem, lambda: decrypt(files[0], ctx, pages_limit))
    if action == "encrypt":
        options = {}
        return write(ctx, stem, lambda: encrypt(files[0], options, ctx, pages_limit), save=options)
    if action == "images":
        return write(ctx, stem, lambda: pictures.build(files, ctx, pages_limit, lambda: checkpoint(ctx)))
    if action == "merge":
        return write(ctx, stem, lambda: merge(files, ctx, pages_limit))
    if action == "pages":
        return write(ctx, stem, lambda: pages(files[0], files[1], ctx, pages_limit))
    return write(ctx, stem, lambda: rotate(files[0], angle, inputs.get("pages"), ctx, pages_limit))


def checkpoint(ctx):
    if ctx.call.cancelled():
        raise Cancelled()


def write(ctx, stem, build, save=None, max_size=None):
    """Builds the document, saves it to a part file and publishes it under the stem; returns the outputs. `save` is
    pikepdf save options (a dict that `build` may fill in). With `max_size` the file is kept only when it is smaller than that, else None."""
    pdfs = []
    try:
        result, pdfs = build()
        count = len(result.pages)
        final = output.pick_name(ctx.cwd, stem)
        part, fd = output.make_part(ctx.cwd, final)
        try:
            checkpoint(ctx)
            output.write_part(fd, result, **(save or {}))
            if max_size is not None and os.stat(part).st_size >= max_size:
                output.remove(part)
                return None
            final = output.publish(part, final, ctx.call, ctx.cwd, stem)
        except BaseException:
            output.remove(part)
            raise
    finally:
        for p in pdfs:
            p.close()
    out = os.path.basename(final)
    ui.say("info", f"wrote {doc.clean(out)} ({count} pages, {doc.human(os.stat(final).st_size)})")
    return {"file": out}


def decrypt(name, ctx, pages_limit):
    src = edit_pdf(name, ctx, pages_limit, warn=False)
    if not src.is_encrypted:
        src.close()
        raise Failure(f"pdf: {doc.clean(name, 100)} is not encrypted")
    return src, [src]  # saved without encryption


def encrypt(name, options, ctx, pages_limit):
    src = edit_pdf(name, ctx, pages_limit, warn=False)  # the new file is encrypted: no "restrictions dropped" warning
    try:
        shown = doc.clean(name, 100)
        password = doc.ask_password(ctx, shown, confirm=True, title=f"New password for {shown}")
        options["encryption"] = pikepdf.Encryption(owner=password, user=password, aes=True, R=6)
    except BaseException:
        src.close()
        raise
    return src, [src]


def compress(name, level, stem, ctx, pages_limit):
    size = doc.source(name, ctx)[1]
    counts = []

    def build():
        src = edit_pdf(name, ctx, pages_limit)
        try:
            counts.extend(shrink.shrink(src, level, lambda: checkpoint(ctx)))
        except BaseException:
            src.close()
            raise
        return src, [src]

    saved = write(ctx, stem, build, save={"compress_streams": True,
                                          "object_stream_mode": pikepdf.ObjectStreamMode.generate}, max_size=size)
    done, skipped, kept = counts
    ui.say("info", f"compress: {done} images recompressed, skipped {skipped} (masks, other color spaces), "
                   f"{kept} not smaller")
    if saved is None:
        ui.say("warn", f"{doc.clean(name, 100)}: the compressed file is no smaller than the {doc.human(size)} "
                       "original; nothing written")
        return {"file": None}
    return saved


def info(name, ctx, pages_limit):
    pdf, recovered = doc.open_recovering(name, ctx, pages_limit)
    try:
        facts = doc.describe(pdf, recovered)
    finally:
        pdf.close()
    rows = [
        ["pages", str(facts["pages"])],
        ["size", "unknown" if facts["width_pt"] is None else
         f"{facts['width_mm']} x {facts['height_mm']} mm ({facts['width_pt']} x {facts['height_pt']} pt)"],
        ["version", facts["version"]],
        ["title", facts["title"] or "-"],
        ["author", facts["author"] or "-"],
        ["creator", facts["creator"] or "-"],
        ["producer", facts["producer"] or "-"],
        ["created", facts["created"] or "-"],
        ["encrypted", "yes" if facts["encrypted"] else "no"],
        ["text layer", facts["text_layer"]],
    ]
    if recovered:
        rows.append(["recovered", "yes (may be incomplete)"])
    ui.table("info", doc.clean(name, 100), ["field", "value"], rows)
    return {"info": facts}


def merge(files, ctx, pages_limit):
    doc.check_total([doc.source(f, ctx)[1] for f in files])
    result = pikepdf.new()
    opened = []
    total = 0
    try:
        for i, name in enumerate(files, 1):
            checkpoint(ctx)
            ui.say("info", f"merging {doc.clean(name, 100)} ({i}/{len(files)})…")
            src = edit_pdf(name, ctx, pages_limit)
            opened.append(src)
            total += len(src.pages)
            if total > pages_limit:
                raise Failure(f"pdf: merge would have more than {pages_limit} pages, "
                              f"over the limit DOCK_PDF_MAX_PAGES={pages_limit}")
            for page in src.pages:
                checkpoint(ctx)
                result.pages.append(page)
    except BaseException:
        for p in (*opened, result):
            p.close()
        raise
    return result, [*opened, result]


def pages(name, text, ctx, pages_limit):
    src = edit_pdf(name, ctx, pages_limit)
    result = pikepdf.new()
    try:
        picked = parse_ranges(text, len(src.pages), pages_limit)
        for i in picked:
            checkpoint(ctx)
            result.pages.append(src.pages[i])
    except BaseException:
        src.close()
        result.close()
        raise
    return result, [src, result]


def rotate(name, angle, text, ctx, pages_limit):
    src = edit_pdf(name, ctx, pages_limit)
    try:
        picked = range(len(src.pages)) if text is None else sorted(set(parse_ranges(text, len(src.pages), pages_limit)))
        for i in picked:
            checkpoint(ctx)
            page = src.pages[i]
            page.obj["/Rotate"] = (doc.rotation(page) + angle) % 360
    except BaseException:
        src.close()
        raise
    return src, [src]


def split(name, every, ctx, pages_limit):
    stem = clean_stem(name)
    src = edit_pdf(name, ctx, pages_limit)
    try:
        total = len(src.pages)
        folder = output.new_folder(ctx.cwd, stem)
        base = os.path.basename(folder)
        written = []
        try:
            for n, start in enumerate(range(0, total, every), 1):
                checkpoint(ctx)
                chunk = pikepdf.new()
                try:
                    for i in range(start, min(start + every, total)):
                        checkpoint(ctx)
                        chunk.pages.append(src.pages[i])
                    part_stem = f"{stem}-{n:03d}"
                    final = os.path.join(folder, f"{part_stem}.pdf")
                    part, fd = output.make_part(folder, final)
                    try:
                        output.write_part(fd, chunk)
                        checkpoint(ctx)
                        final = output.publish(part, final, ctx.call, folder, part_stem)
                    except BaseException:
                        output.remove(part)
                        raise
                finally:
                    chunk.close()
                written.append(final)
        except BaseException:
            for path in written:
                output.remove(path)
            try:
                os.rmdir(folder)
            except OSError:
                pass
            raise
    finally:
        src.close()
    files = [f"{base}/{os.path.basename(p)}" for p in written]
    ui.say("info", f"wrote {doc.clean(base)}/ ({len(files)} files, {total} pages)")
    return {"files": files, "folder": base}
