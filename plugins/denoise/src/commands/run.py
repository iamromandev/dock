"""The denoise command: checks the file, has the server remove noise chunk by chunk, levels the loudness in two ffmpeg
passes and writes <name>.clean.<ext>. Structure after plugins/clip's run.py (checks, worker, client, part + link)."""

import os
import shutil
import tempfile

import level
from clients import client
from files import names, output
from media import pcm, wav
from media.encode import LIMITER, argv, encode, have_encoder, keep_subtitles, video_argv
from media.probe import probe
from plugkit import cancel, net, rpc, ui
from plugkit.cancel import Cancelled, Failure
from plugkit.files import resolve_source
from work import chunks

DEFAULT_URL = "http://host.docker.internal:7867"
MAX_SECONDS = 7200  # 2 hours of audio
RATE = 48000
ENCODE_TIMEOUT = 3600  # seconds
VIDEO = (".mp4", ".mov", ".mkv", ".webm")
AUDIO = (".wav", ".mp3", ".m4a", ".flac", ".ogg")
USAGE = -32602  # the host answers a usage error with this code, not a plain failure
EXTRACTED, DENOISED, MEASURED = 10, 80, 85  # where the bar is after each stage


def clock(seconds):
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def refuse_video_as_audio(ext, info):
    """A file with an audio name that holds a video stream would lose it silently; refuse it like any video."""
    if info.has_video and ext in AUDIO:
        raise Failure("denoise: video not supported yet, give it an audio file (this audio file holds a video stream)")


def mux(src, clean, filter_, ext, dst, info):
    """The ffmpeg command for the clean audio: a new audio file, or a video with its streams copied and the audio replaced."""
    if ext not in VIDEO:
        return argv(clean, filter_, ext, dst, have_encoder)
    kept, lost = keep_subtitles(ext, info.subtitles)
    if lost:
        ui.say("warn", f"{len(lost)} subtitle stream(s) cannot be stored in a {ext} file and were dropped")
    if info.audio_count > 1:
        ui.say("warn", f"only the first of the {info.audio_count} audio tracks was cleaned; the others were dropped")
    if info.data_count:
        ui.say("warn", f"{info.data_count} data stream(s) (such as timecode) were dropped")
    return video_argv(src, clean, filter_, ext, dst, have_encoder, kept, info.audio_offset, info.audio_tags)


def produce(ctx, src, ext, channels, info, lufs, base, final, again):
    """Runs in a thread: extract, denoise in chunks, level and encode. Returns the result dict."""
    call = ctx.call
    duration = info.duration
    tmp = tempfile.mkdtemp(prefix="dock-denoise-")
    try:
        ui.bar(0)
        samples = pcm.extract(src, channels, call, MAX_SECONDS * RATE * channels * 4)
        if not samples:
            raise Failure("denoise: no audio to clean")
        ui.bar(EXTRACTED)
        parts = chunks.split(samples, channels)
        del samples
        cleaned = []
        for i, part in enumerate(parts, 1):
            cleaned.append(client.denoise(base, part, channels, call))
            parts[i - 1] = None  # the raw chunk is no longer needed
            ui.bar(EXTRACTED + (DENOISED - EXTRACTED) * i // len(parts))
        parts.clear()

        def check():
            if call.cancelled():
                raise Cancelled()

        joined = chunks.join(cleaned, channels, consume=True, stop=check)
        del cleaned
        clean = os.path.join(tmp, "clean.wav")
        wav.write(clean, joined, channels, check)
        del joined
        filter_ = before = None
        if lufs is None:
            filter_ = LIMITER  # no loudness change, but the model's output must not clip
        if lufs is not None:
            measured = level.parse(pcm.measure(clean, level.measure_filter(lufs), call))
            if measured is None:
                ui.say("warn", "the audio is silent, so its loudness was left alone")
            else:
                before, filter_ = measured.input_i, level.apply_filter(lufs, measured)
        ui.bar(MEASURED)
        part_path = output.make_part(ctx.cwd, final)
        try:
            cmd = mux(src, clean, filter_, ext, part_path, info)
            log = encode(cmd, duration, part_path, call, ENCODE_TIMEOUT, span=(MEASURED, 99))
            path = output.publish(part_path, final, call, again)
        except BaseException:
            output.remove(part_path)
            raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ui.bar(100, done=True)
    shown = os.path.basename(path)
    if before is not None:
        try:
            after = f"{level.output_loudness(log):.1f}"
        except Failure:
            after = "?"
        if level.is_dynamic(log):
            ui.say("warn", "the audio could not be leveled with a plain gain, so loudnorm compressed it (dynamic mode)")
        ui.say("info", f"wrote {shown}: loudness {before:.1f} LUFS before, {after} LUFS after")
    else:
        ui.say("info", f"wrote {shown}")
    return {"file": path}


def run(inputs, ctx):
    source = rpc.require_str(inputs, "file")
    override = inputs.get("output") or None
    if not isinstance(override, str | None) or inputs.get("no_normalize") not in (None, True, False):
        raise Failure("output must be a string and --no-normalize takes no value", USAGE)
    lufs = None if inputs.get("no_normalize") else level.target(inputs.get("lufs"))
    name = os.path.basename(source.rstrip("/")) or "audio"
    ext = names.extension(name)
    base = (os.environ.get(client.URL_VAR) or DEFAULT_URL).rstrip("/")
    net.check_url(base, client.URL_VAR)
    src = resolve_source(source, ctx.in_dir, ctx.work, "denoise")
    info = probe(src, name, ctx.call)
    if not info.has_audio:
        raise Failure(f"denoise: {name} has no audio stream")
    if info.duration > MAX_SECONDS:
        raise Failure(f"denoise: {name} is {clock(info.duration)}, longer than the {clock(MAX_SECONDS)} denoise handles")
    refuse_video_as_audio(ext, info)
    stem = os.path.splitext(name)[0]
    def again():
        return names.output(stem, ext, ctx.cwd, override)

    final = again()
    channels = 1 if info.channels <= 1 else 2
    args = (ctx, src, ext, channels, info, lufs, base, final, again)
    return cancel.run_worker(produce, args, ctx.call, "denoise")
