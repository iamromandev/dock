"""The subtitle command: checks the request, writes a clean copy of the subtitles into a private system temp dir, runs
ffmpeg into a .part file and publishes it. Mostly copied from plugins/convert's run.py (plugins cannot import each other)."""

import os
import secrets
import shutil
import tempfile

from files.output import output_path, sweep_parts
from media import plan
from media.encode import encode, remove
from media.probe import probe
from plugkit import rpc, ui
from plugkit.cancel import Cancelled, Failure
from plugkit.files import resolve_source
from subs import read

MAX_SECONDS = 3600
MAX_LINK_TRIES = 100


def optional(inputs, name):
    value = inputs.get(name)
    if value is not None and not isinstance(value, str):
        raise plan.usage(f"{name} must be a string")
    return value or None


def source(name, ctx):
    base = ctx.in_dir or ctx.work
    if base and "\0" not in name and not os.path.lexists(os.path.join(base, name)):
        raise Failure(f"subtitle: no such file {name[:200]} in {base}")
    return resolve_source(name, ctx.in_dir, ctx.work, "subtitle")


def make_part(out_dir, final):
    """A new, empty .part file only this run owns: its name is random and it is created exclusively, never through a link."""
    for _ in range(10):
        part = os.path.join(out_dir, f".{os.path.basename(final)}.{secrets.token_hex(4)}.part")
        try:
            os.close(os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644))
        except FileExistsError:
            continue
        except OSError as e:
            raise Failure(f"subtitle: cannot write {os.path.basename(final)}: {e.strerror or e}") from None
        return part
    raise Failure(f"subtitle: cannot create a temporary file for {os.path.basename(final)}")


def publish(part, final, ctx, stem, name, src):
    """Links `part` to `final` (the next free name if that one appeared meanwhile, a Failure for a taken -o name;
    never replacing a file), removes the part and returns the final path. Held under the call lock, after the cancel check."""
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
                raise Failure(f"subtitle: cannot write {os.path.basename(final)}: {e.strerror or e}") from None
            remove(part)
            return final
    raise Failure("subtitle: no free output name found")


def run(inputs, ctx):
    video = rpc.require_str(inputs, "video")
    subs = rpc.require_str(inputs, "subs")
    container, kind = plan.check_names(video, subs)
    lang = optional(inputs, "lang")
    code = plan.language(lang) if lang else None
    name = optional(inputs, "output")
    burn = inputs.get("burn") is True
    if burn:
        plan.check_burn_name(name)
    vsrc, ssrc = source(video, ctx), source(subs, ctx)
    try:
        kind, cues = read.load(ssrc)
    except read.SubsError as e:
        raise Failure(f"subtitle: {e}") from None
    info = probe(vsrc, video, ctx.call)
    if not info.has_video:
        raise Failure(f"subtitle: {video} has no video stream")
    late = next((c for c in cues if c.start_ms / 1000 > info.duration), None) if info.duration else None
    if late:
        raise Failure(f"subtitle: {subs}: the cue at {read.stamp(late.start_ms, '.')} starts after the end of the video "
                      f"({info.duration:.1f} s); fix or cut the subtitles")
    if burn and code:
        ui.say("warn", "--lang is ignored with --burn")
    ext = "mp4" if burn else container
    stem = os.path.splitext(os.path.basename(video))[0] or "video"
    final = output_path(ctx.cwd, stem, ext, name, vsrc)
    sweep_parts(ctx.cwd)
    part = make_part(ctx.cwd, final)
    try:
        tmp = tempfile.mkdtemp(prefix="dock-subtitle-")
    except OSError as e:
        remove(part)
        raise Failure(f"subtitle: cannot make a temporary folder: {e.strerror or e}") from None
    try:
        if burn:
            read.write(cues, kind, tmp, burn=True)
            argv = plan.burn(vsrc, kind, info.audio_codec, part, info.video_index)
        else:
            written = read.write(cues, "vtt" if container == "webm" else kind, tmp, escape_text=container == "webm" and kind == "srt")
            argv = plan.soft(vsrc, str(written), container, info.subtitle_count, code, part)
        encode(argv, info.duration or 0.0, part, ctx.call, MAX_SECONDS, cwd=tmp)
        final = publish(part, final, ctx, stem, name, vsrc)
    except BaseException:
        remove(part)
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    out = os.path.basename(final)
    ui.say("info", f"wrote {out}")
    return {"file": out}
