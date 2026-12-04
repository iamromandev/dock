"""The dub command: checks the video, has Whisper transcribe it, the local model translate the lines and the narrate
server speak them, then mixes the voice over the original audio (turned down) into a .part file and publishes it.
Structure after plugins/subtitle (checks, .part file, publish) and plugins/podcast (llm.chat, worker, narrate)."""

import io
import os
import shutil
import tempfile
import wave

from audio import fit, mix
from clients import narrate, whisper
from commands import options
from files.output import make_part, output_path, publish, remove, sweep_parts
from media.encode import encode
from media.probe import probe
from plugkit import cancel, llm, net, rpc, ui
from plugkit.cancel import Cancelled, Failure
from plugkit.files import resolve_source
from text.segments import clean
from text.translate import translate

EXTENSIONS = ("mp4", "mov", "mkv", "webm")
MAX_SECONDS = 1800  # 30 minutes of video
ENCODE_MAX_SECONDS = 3600  # one mix is far faster; this only stops a hung ffmpeg
NUM_CTX = 8192  # the model's context for one translation call
DEFAULT_WHISPER_URL = "http://host.docker.internal:7862"
DEFAULT_NARRATE_URL = "http://host.docker.internal:7861"
# progress: the bar's share of each stage; voicing moves it one step per line, the speed-up of the clips one more,
# the final mix runs to 99
TRANSCRIBED, TRANSLATED, VOICED, SPED_UP = 10, 20, 70, 80


def clock(seconds):
    return f"{int(seconds) // 60:02d}:{int(seconds) % 60:02d}"


def source_language(detected, given, to):
    """The language the video is spoken in: `given` (--from) or what Whisper detected. Raises Failure when it
    is unknown (then --from is needed) or the same as `to`."""
    lang = given or detected
    if not lang:
        raise Failure("dub: the spoken language could not be detected; pass --from, such as --from en")
    if lang == to:
        raise Failure(f"dub: the video is already {to}; choose another --to")
    return lang


def plural(n, one, many):
    return f"{n} {one if n == 1 else many}"


def check_language(base, to, call):
    """Fails at once, before any work, when the narrate server does not offer `to`."""
    offered = narrate.languages(base, call)
    if offered is not None and to not in offered:
        raise Failure(f"dub: the narrate server cannot speak {to} (it offers: {', '.join(offered) or 'nothing'})")


def server_url(var, default):
    url = (os.environ.get(var) or default).rstrip("/")
    net.check_url(url, var)
    return url


def wav_seconds(data):
    with wave.open(io.BytesIO(data)) as w:
        return w.getnframes() / w.getframerate()


def step(percent, last):
    """Sends the bar when `percent` crossed a multiple of 10 not yet shown; returns the last one shown."""
    tens = percent // 10 * 10
    if tens > last:
        ui.bar(tens)
        return tens
    return last


def produce(ctx, vsrc, video, to, src, voice, urls, tmp, part, duration, again):
    """Runs in a thread: transcribe, translate, voice, mix and publish. Returns the result dict."""
    call = ctx.call
    ui.say("info", "transcribing")
    ui.bar(0)
    pcm = mix.extract_pcm(vsrc, call)
    detected, raw = whisper.transcribe(urls[0], pcm, call, src)
    del pcm
    lang = source_language(detected, src, to)
    segs = clean(raw, duration)
    if not segs:
        raise Failure(f"dub: no speech found in {video}")
    ui.bar(TRANSCRIBED)
    ui.say("info", f"translating {len(segs)} lines")

    def chat(system, text):
        return llm.chat(ctx, system, text, num_ctx=NUM_CTX)["content"]

    lines = translate(chat, segs, lang, to)
    ui.bar(TRANSLATED)
    ui.say("info", "voicing")
    clips, last, over = [], TRANSLATED, 0
    for n, (seg, text) in enumerate(zip(segs, lines, strict=True)):
        if call.cancelled():
            raise Cancelled()
        data = narrate.speak(urls[1], text, voice, to, call, f"segment {seg.i}")
        path = os.path.join(tmp, f"segment-{seg.i}.wav")
        with open(path, "wb") as fh:
            fh.write(data)
        following = segs[n + 1].start if n + 1 < len(segs) else duration
        plan = fit.plan(seg.end - seg.start, wav_seconds(data), max(following - seg.end, 0.0))
        over += plan.overlap > 0 and n + 1 < len(segs)  # past the last line's place is a cut, counted in the mix
        clips.append((path, mix.Clip(plan.speed, seg.start)))
        last = step(TRANSLATED + (VOICED - TRANSLATED) * (n + 1) // len(segs), last)
    if over:
        ui.say("warn", f"{plural(over, 'line is', 'lines are')} longer than {'its place' if over == 1 else 'their place'} "
                       "and run over the next line")
    ui.say("info", "mixing")
    state = [last]

    def sped(done, total):
        state[0] = step(VOICED + (SPED_UP - VOICED) * done // total, state[0])

    track = os.path.join(tmp, "dub.wav")
    cut = mix.dub_track(clips, duration, track, call, sped)
    if cut:
        ui.say("warn", f"{plural(cut, 'line', 'lines')} cut off at the end of the video")
    graph = os.path.join(tmp, "graph.txt")
    with open(graph, "w") as fh:
        fh.write(mix.script(duration))
    container = os.path.splitext(video)[1][1:].lower()
    encode(mix.argv(vsrc, track, graph, part, container), duration, part, call, ENCODE_MAX_SECONDS, span=(SPED_UP, 99))
    final = publish(part, again.final, call, again)
    ui.bar(100, done=True)
    ui.say("info", f"wrote {os.path.basename(final)}")
    return {"file": os.path.basename(final)}


class Output:
    """The output path, re-chosen when a default name is taken while the run goes on."""

    def __init__(self, ctx, stem, to, ext, name, src):
        self.args = (ctx.cwd, stem, to, ext, name, src)
        self.final = output_path(*self.args)

    def __call__(self):
        self.final = output_path(*self.args)
        return self.final


def run(inputs, ctx):
    video = rpc.require_str(inputs, "video")
    to, src, voice = options.check(inputs)
    name = rpc.optional_str(inputs, "output") or None
    ext = os.path.splitext(video)[1][1:].lower()
    if ext not in EXTENSIONS:
        raise options.usage(f"the video must be one of: {' '.join('.' + e for e in EXTENSIONS)}")
    sweep_parts(ctx.cwd)
    vsrc = resolve_source(video, ctx.in_dir, ctx.work, "dub")
    info = probe(vsrc, video, ctx.call)
    duration = info.duration or 0.0
    if duration > MAX_SECONDS:
        raise Failure(f"{video} is {clock(duration)}; dub handles up to {clock(MAX_SECONDS)}")
    if not info.has_video:
        raise Failure(f"dub: {video} has no video stream")
    if not info.has_audio:
        raise Failure(f"dub: {video} has no audio stream")
    urls = (server_url(whisper.URL_VAR, DEFAULT_WHISPER_URL), server_url(narrate.URL_VAR, DEFAULT_NARRATE_URL))
    check_language(urls[1], to, ctx.call)
    stem = os.path.splitext(os.path.basename(video))[0] or "video"
    again = Output(ctx, stem, to, ext, name, vsrc)
    part = make_part(ctx.cwd, again.final)
    try:
        tmp = tempfile.mkdtemp(prefix="dock-dub-")
    except OSError as e:
        remove(part)
        raise Failure(f"dub: cannot make a temporary folder: {e.strerror or e}") from None
    try:
        args = (ctx, vsrc, video, to, src, voice, urls, tmp, part, duration, again)
        return cancel.run_worker(produce, args, ctx.call, "dub")
    except BaseException:
        remove(part)
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
