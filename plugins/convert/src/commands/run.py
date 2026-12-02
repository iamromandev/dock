"""The convert command: checks the request, probes the file, runs ffmpeg into a .part file and publishes it."""

import os
import re
import secrets

from files.output import output_path
from media import plan
from media.encode import encode, remove
from media.probe import probe
from plugkit import env, rpc, ui
from plugkit.cancel import Cancelled, Failure
from plugkit.files import resolve_source
from text.times import parse_time

DEFAULT_MAX_BYTES = 4 << 30
DEFAULT_MAX_SECONDS = 3600
MIN_HEIGHT, MAX_HEIGHT = 16, 4320
MAX_LINK_TRIES = 100


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1000 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1000


def length(seconds):
    return f"{seconds:.1f} s" if seconds < 60 else f"{int(seconds // 60)}:{int(seconds % 60):02d}"


def usage(message):
    return Failure(f"convert: {message}", plan.USAGE)


def optional(inputs, name):
    value = inputs.get(name)
    if value is not None and not isinstance(value, str):
        raise usage(f"{name} must be a string")
    return value or None


def time_input(inputs, name):
    text = optional(inputs, name)
    if text is None:
        return None
    try:
        return parse_time(text)
    except ValueError:
        raise usage(f"--{name} must be ss[.ms], mm:ss or hh:mm:ss, not {text[:30]!r}") from None


def request(inputs):
    to = rpc.require_str(inputs, "to").lower().removeprefix(".")
    if to not in plan.TARGETS:
        raise usage(f"unsupported target '{to[:40]}'; use one of: {' '.join(plan.TARGETS)}")
    size, quality = optional(inputs, "size"), optional(inputs, "quality")
    height = None
    if size is not None:
        match = re.fullmatch(r"(\d{2,4})p", size.lower())
        if not match or not MIN_HEIGHT <= int(match.group(1)) <= MAX_HEIGHT:
            raise usage("--size must be <height>p, 16p-4320p (e.g. 480p, 720p, 1080p)")
        height = int(match.group(1))
    if quality is not None and quality.lower() not in plan.LEVELS:
        raise usage("--quality must be low, medium or high")
    req = plan.Request(to, time_input(inputs, "start"), time_input(inputs, "end"), height, quality.lower() if quality else None)
    plan.check(req)
    return req


def make_part(out_dir, final):
    """A new, empty .part file only this run owns: its name is random and it is created exclusively, never through a link."""
    for _ in range(10):
        part = os.path.join(out_dir, f".{os.path.basename(final)}.{secrets.token_hex(4)}.part")
        try:
            os.close(os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644))
        except FileExistsError:
            continue
        except OSError as e:
            raise Failure(f"convert: cannot write {os.path.basename(final)}: {e.strerror or e}") from None
        return part
    raise Failure(f"convert: cannot create a temporary file for {os.path.basename(final)}")


def publish(part, final, ctx, stem, name, src):
    """Links `part` to `final` (the next -N name if that one appeared meanwhile; never replacing a file), removes
    the part and returns the final path. Held under the call lock, after the cancel check, so a cancel never lands halfway."""
    with ctx.call.lock:
        if ctx.call.cancelled():
            raise Cancelled()
        for _ in range(MAX_LINK_TRIES):
            try:
                os.link(part, final)
            except FileExistsError:
                final = output_path(ctx.cwd, stem, os.path.splitext(final)[1][1:], name, src)
                continue
            except OSError as e:
                raise Failure(f"convert: cannot write {os.path.basename(final)}: {e.strerror or e}") from None
            remove(part)
            return final
    raise Failure("convert: no free output name found")


def run(inputs, ctx):
    file = rpc.require_str(inputs, "file")
    req = request(inputs)
    name = optional(inputs, "out")
    max_bytes = env.positive_int("DOCK_CONVERT_MAX_BYTES", DEFAULT_MAX_BYTES)
    max_seconds = env.positive_int("DOCK_CONVERT_MAX_SECONDS", DEFAULT_MAX_SECONDS)
    base = ctx.in_dir or ctx.work
    if "%" in file:
        raise Failure("convert: file names with % are not supported (ffmpeg would read them as a numbered sequence)")
    if base and "\0" not in file and not os.path.lexists(os.path.join(base, file)):
        raise Failure(f"convert: no such file {file[:200]} in {base}")
    src = resolve_source(file, ctx.in_dir, ctx.work, "convert")
    size = os.stat(src).st_size
    if size > max_bytes:
        raise Failure(f"convert: {file} is {human(size)}, over the limit DOCK_CONVERT_MAX_BYTES={max_bytes}")
    info = probe(src, file, ctx.call)
    stem = os.path.splitext(os.path.basename(file))[0] or "converted"
    final = output_path(ctx.cwd, stem, req.to, name, src)
    part = make_part(ctx.cwd, final)
    try:
        argv, expected = plan.build(req, info, src, part)
        for note in plan.notes(req, expected):
            ui.say("warn", note)
        encode(argv, expected, part, ctx.call, max_seconds)
        final = publish(part, final, ctx, stem, name, src)
    except BaseException:
        remove(part)
        raise
    out = os.path.basename(final)
    ui.say("info", f"wrote {out} ({human(os.stat(final).st_size)}, {length(expected)})")
    return {"file": out}
