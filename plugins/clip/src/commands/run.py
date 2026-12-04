"""The clip command: checks the video, has Whisper transcribe it and the local model pick moments, fits them to 20 to
60 seconds, cuts each into a vertical 1080x1920 clip (captions burned in unless --no-captions) and writes the notes
file. Structure after plugins/dub's run.py (checks, worker, Whisper client, llm.chat, publish)."""

import os
import shutil
import tempfile

from clients import whisper
from files.output import make_part, publish, remove, reserve_set, sweep_parts
from media.cut import argv as cut_argv
from media.cut import has_subtitles_filter
from media.encode import encode
from media.pcm import extract_pcm
from media.probe import probe
from notes import render
from pick.ask import pick
from pick.repair import MAX_SECONDS as CLIP_MAX
from pick.repair import MIN_SECONDS as CLIP_MIN
from pick.repair import fix
from plugkit import cancel, llm, net, rpc, ui
from plugkit.cancel import Failure
from plugkit.files import resolve_source
from subs.srt import for_moment, write
from text.segments import clean

EXTENSIONS = ("mp4", "mov", "mkv", "webm")
MAX_SECONDS = 7200  # 2 hours of video
MIN_SECONDS = CLIP_MIN  # a video shorter than the shortest clip
DEFAULT_COUNT, MAX_COUNT = 3, 10
NUM_CTX = 8192  # the model's context for one call
DEFAULT_WHISPER_URL = "http://host.docker.internal:7862"
USAGE = -32602  # the host answers a usage error with this code, not a plain failure
TRANSCRIBED = 30


def usage(message):
    return Failure(message, USAGE)


def clock(seconds):
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def count_of(inputs):
    value = inputs.get("count")
    if value is None:
        return DEFAULT_COUNT
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_COUNT:
        raise usage(f"--count must be a whole number from 1 to {MAX_COUNT}")
    return value


def server_url():
    url = (os.environ.get(whisper.URL_VAR) or DEFAULT_WHISPER_URL).rstrip("/")
    net.check_url(url, whisper.URL_VAR)
    return url


PAD_SECONDS = 0.2  # of video kept before and after a moment's speech
CUT_TIMEOUT = 900  # seconds for one clip
BAR_FROM, BAR_TO = 40, 97  # the clips share this stretch of the bar


def taken(name):
    """The `again` of a publish: a name that appeared meanwhile is an error, never a new name."""
    def again():
        raise Failure(f"clip: {name} already exists")
    return again


def save_notes(ctx, base, video, written, segs):
    """Writes <base>-clips.md for the clips written so far [(Moment, file)]; returns its name. Not stopped by a cancel."""
    final = os.path.join(ctx.cwd, f"{base}-clips.md")
    part = make_part(ctx.cwd, final)
    try:
        with open(part, "w", encoding="utf-8") as fh:
            fh.write(render(os.path.basename(video), written, segs))
        publish(part, final, ctx.call, taken(os.path.basename(final)), check=False)
    except BaseException:
        remove(part)
        raise
    return os.path.basename(final)


def cut_clips(ctx, vsrc, info, moments, segs, base, no_captions, tmp, written, duration):
    total = len(moments)
    if not info.width or not info.height:
        raise Failure("clip: cannot read the size of the video")
    for n, m in enumerate(moments, 1):
        start = max(0.0, segs[m.first].start - PAD_SECONDS)
        end = min(duration, segs[m.last].end + PAD_SECONDS)
        srt = None
        if not no_captions:
            cues = for_moment(segs, m.first, m.last, start, end - start)
            if cues:  # no cues: no subtitles filter
                write(cues, tmp)
                srt = "clip.srt"
        name = f"{base}-clip-{n}.mp4"
        final = os.path.join(ctx.cwd, name)
        part = make_part(ctx.cwd, final)
        try:
            argv = cut_argv(vsrc, start, end - start, srt, info.width, info.height, part, info.video_index)
            span = (BAR_FROM + (n - 1) * (BAR_TO - BAR_FROM) // total, BAR_FROM + n * (BAR_TO - BAR_FROM) // total)
            encode(argv, end - start, part, ctx.call, CUT_TIMEOUT, cwd=tmp, span=span)
            publish(part, final, ctx.call, taken(name))
        except BaseException:
            remove(part)
            raise
        written.append((m, name))
        ui.say("info", f"cut clip {n} of {total}")


def produce(ctx, vsrc, info, video, stem, count, url, no_captions):
    """Runs in a thread: transcribe, pick, repair, cut the clips and write the notes. Returns the result dict."""
    call = ctx.call
    duration = info.duration or 0.0
    ui.say("info", "transcribing")
    ui.bar(0)
    pcm = extract_pcm(vsrc, call)
    _, raw = whisper.transcribe(url, pcm, call)
    del pcm
    segs = clean(raw, duration)
    if not segs:
        raise Failure(f"clip: no speech found in {video}")
    ui.bar(TRANSCRIBED)
    ui.say("info", f"picking moments from {len(segs)} lines")

    def chat(system, text):
        return llm.chat(ctx, system, text, num_ctx=NUM_CTX)["content"]

    moments = fix(pick(chat, segs, count), segs, duration, count)
    if not moments:
        raise Failure(f"clip: no clip-worthy moments found in {video}")
    if len(moments) < count:
        ui.say("warn", f"found {len(moments)} of {count} clips")
    base = reserve_set(ctx.cwd, stem, len(moments))
    written: list = []
    tmp = tempfile.mkdtemp(prefix="dock-clip-")
    try:
        cut_clips(ctx, vsrc, info, moments, segs, base, no_captions, tmp, written, duration)
    except BaseException:
        if written:  # the clips already finished stay, with notes that list only them
            try:
                notes = save_notes(ctx, base, video, written, segs)
                ui.say("warn", f"stopped; wrote {', '.join(f for _, f in written)} and {notes}")
            except Exception as e:  # the original error is the one to report
                ui.say("warn", f"stopped; could not write the notes: {e}")
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    ui.say("info", "writing the notes")
    notes = save_notes(ctx, base, video, written, segs)
    ui.bar(100, done=True)
    ui.say("info", f"wrote {len(written)} clips and {notes}")
    return {"file": notes, "files": [f for _, f in written]}


def run(inputs, ctx):
    video = rpc.require_str(inputs, "video")
    count = count_of(inputs)
    if inputs.get("no_captions") not in (None, True, False):
        raise usage("--no-captions takes no value")
    ext = os.path.splitext(video)[1][1:].lower()
    if ext not in EXTENSIONS:
        raise usage(f"the video must be one of: {' '.join('.' + e for e in EXTENSIONS)}")
    sweep_parts(ctx.cwd)
    vsrc = resolve_source(video, ctx.in_dir, ctx.work, "clip")
    info = probe(vsrc, video, ctx.call)
    duration = info.duration or 0.0
    if duration > MAX_SECONDS:
        raise Failure(f"{video} is {clock(duration)}; clip handles up to {clock(MAX_SECONDS)}")
    if not info.has_video:
        raise Failure(f"clip: {video} has no video stream")
    if not info.has_audio:
        raise Failure(f"clip: {video} has no audio stream")
    if duration < MIN_SECONDS:
        raise Failure(f"clip: {video} is too short for clips ({clock(duration)}; a clip is at least {CLIP_MIN:.0f} seconds, at most {CLIP_MAX:.0f})")
    no_captions = bool(inputs.get("no_captions"))
    if not no_captions and not has_subtitles_filter():
        raise Failure("clip: this ffmpeg has no libass (needed for captions); use --no-captions")
    url = server_url()
    stem = os.path.splitext(os.path.basename(video))[0] or "video"
    return cancel.run_worker(produce, (ctx, vsrc, info, video, stem, count, url, no_captions), ctx.call, "clip")
