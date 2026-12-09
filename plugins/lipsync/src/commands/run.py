"""The lipsync command: checks the files, decodes the video to 25 fps frames, has the server redraw the mouth chunk by
chunk and writes <name>.lipsync.<ext> with the given audio and an AI-altered tag. Structure after plugins/denoise's
run.py (checks, worker, client, part + link)."""

import io
import os
import shutil
import tempfile
import wave

from clients import client
from files import names, output
from media import audio
from media.encode import Encoder, mux
from media.frames import Decoder
from media.probe import probe
from plugkit import cancel, net, rpc, ui
from plugkit.cancel import Cancelled, Failure
from plugkit.files import resolve_source
from work import timeline
from work.timeline import FPS

DEFAULT_URL = "http://host.docker.internal:7869"
MAX_SECONDS = 600  # 10 minutes of video
MAX_LONG_SIDE, MAX_SHORT_SIDE = 3840, 2160  # 4K, in either orientation
MIN_FACE_SHARE = 0.5  # of the frames that must have a face
SHORT_OK = FPS // 5  # frames a decode may fall short of the probed length (rounding, frame rate conversion)
USAGE = -32602  # the host answers a usage error with this code, not a plain failure


def clock(seconds):
    s = int(seconds)
    return f"{s // 60}:{s % 60:02d}"


def check_video(info, name):
    """The video's own length is not limited: the output is as long as the audio, which is."""
    if not info.has_video:
        raise Failure(f"lipsync: {name} has no video stream")
    if max(info.width, info.height) > MAX_LONG_SIDE or min(info.width, info.height) > MAX_SHORT_SIDE:
        raise Failure(
            f"lipsync: {name} is {info.width}x{info.height}, larger than the 4K (3840x2160) lipsync handles"
        )


def wav_bytes(pcm):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(audio.RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def produce(ctx, vsrc, asrc, vname, ext, plan, pcm, pixels, base, final, again):
    """Runs in a thread: decode, sync chunk by chunk, encode, mux. Returns the result dict."""
    call = ctx.call
    tmp = tempfile.mkdtemp(prefix="dock-lipsync-")
    part = None
    try:
        ui.bar(0)
        silent = os.path.join(tmp, "video.mkv")
        total_real = sum(c.real for c in plan.chunks)
        found_count = 0
        last = None  # the last frame read: later chunks past the end of the video repeat it
        with Decoder(vsrc, total_real, call) as dec, Encoder(ext, silent, call) as enc:
            for n, chunk in enumerate(plan.chunks, 1):
                if call.cancelled():
                    raise Cancelled()
                frames = dec.read(chunk.real)
                if len(frames) < chunk.real - SHORT_OK:  # the video ended, or broke, before its stated length
                    raise Failure(
                        f"lipsync: {vname} ended early, {chunk.real - len(frames)} frames short of its length: the file may be damaged"
                    )
                if frames:
                    last = frames[-1]
                if last is None:
                    raise Failure(f"lipsync: no video frames could be read from {vname}")
                frames += [last] * (chunk.count - len(frames))  # a video that ends early holds its last frame
                for a, b in timeline.batches(
                    frames, pixels
                ):  # big frames make requests shorter than the chunk
                    if call.cancelled():
                        raise Cancelled()
                    span, pad = timeline.audio_span(pcm, chunk.start + a, b - a, plan.frames)
                    found, synced = client.sync(base, FPS, wav_bytes(span), frames[a:b], call, pad)
                    found_count += sum(found)
                    for ok, new, old in zip(found, synced, frames[a:b], strict=True):
                        enc.write(new if ok else old)  # a frame without a face stays exactly as it was
                ui.bar(5 + 85 * n // len(plan.chunks))
                ui.say("info", f"chunk {n} of {len(plan.chunks)} done ({chunk.count / FPS:.1f} s)")
            enc.finish()
        if found_count < MIN_FACE_SHARE * plan.frames:
            raise Failure(f"lipsync: no speaker face found in most frames ({found_count} of {plan.frames})")
        if found_count < plan.frames:
            ui.say(
                "warn",
                f"no face found in {plan.frames - found_count} of {plan.frames} frames; they are unchanged",
            )
        part = output.make_part(ctx.cwd, final)
        mux(silent, asrc, ext, part, call)
        ui.bar(98)
        path = output.publish(part, final, call, again)
    finally:
        if part:
            output.remove(part)  # a no-op after publish, which has removed it
        shutil.rmtree(tmp, ignore_errors=True)
    ui.bar(100, done=True)
    ui.say("info", f"wrote {os.path.basename(path)}")
    return {"file": path}


def run(inputs, ctx):
    source = rpc.require_str(inputs, "video")
    speech = rpc.require_str(inputs, "audio")
    override = inputs.get("output") or None
    if not isinstance(override, str | None):
        raise Failure("output must be a string", USAGE)
    vname = os.path.basename(source.rstrip("/")) or "video"
    aname = os.path.basename(speech.rstrip("/")) or "audio"
    ext = names.video_extension(vname)
    names.audio_extension(aname)
    base = (os.environ.get(client.URL_VAR) or DEFAULT_URL).rstrip("/")
    net.check_url(base, client.URL_VAR)
    vsrc = resolve_source(source, ctx.in_dir, ctx.work, "lipsync")
    asrc = resolve_source(speech, ctx.in_dir, ctx.work, "lipsync")
    vinfo = probe(vsrc, vname, ctx.call)
    check_video(vinfo, vname)
    ainfo = probe(asrc, aname, ctx.call)
    if not ainfo.has_audio:
        raise Failure(f"lipsync: {aname} has no audio stream")
    if ainfo.duration > MAX_SECONDS:
        raise Failure(
            f"lipsync: {aname} is {clock(ainfo.duration)}, longer than the {clock(MAX_SECONDS)} lipsync handles"
        )
    stem = os.path.splitext(vname)[0]

    def again():
        return names.output(stem, ext, ctx.cwd, override)

    final = again()
    if vinfo.variable:
        ui.say("warn", f"{vname} has a variable frame rate; it is converted to {FPS} fps")
    pcm = audio.pcm(asrc, ctx.call, MAX_SECONDS)
    if not pcm:
        raise Failure(f"lipsync: {aname} has no audio to match")
    plan = timeline.plan(vinfo.video_seconds, len(pcm) / (2 * audio.RATE))
    if plan.warning:
        ui.say("warn", plan.warning)
    args = (ctx, vsrc, asrc, vname, ext, plan, pcm, vinfo.width * vinfo.height, base, final, again)
    return cancel.run_worker(produce, args, ctx.call, "lipsync")
