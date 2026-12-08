"""Runs ffmpeg with a progress bar, a time limit and a clean stop on cancel or failure. Adapted from plugins/clip
(plugins cannot import each other); returns ffmpeg's last log lines."""

import collections
import os
import queue
import subprocess
import threading
import time

from media.probe import last_line
from plugkit import ui
from plugkit.cancel import Cancelled, Failure

BAR_EVERY = 0.5  # seconds between progress bars
STDERR_LINES = 40
TERMINATE_GRACE = 1.0  # seconds between terminate and kill
CODECS = {  # extension -> (ffmpeg muxer, encoder args)
    ".wav": ("wav", ["-c:a", "pcm_s24le"]),
    ".flac": ("flac", ["-c:a", "flac"]),
    ".mp3": ("mp3", ["-c:a", "libmp3lame", "-b:a", "192k"]),
    ".m4a": ("ipod", ["-c:a", "aac", "-b:a", "192k"]),
}


AAC_DELAY = 1024 / 48000  # seconds of encoder priming of AAC at 48 kHz

LIMITER = "alimiter=limit=0.84:level=disabled"  # about -1.5 dBFS: DeepFilterNet output can overshoot full scale


def stop(proc):
    """Terminate, then kill after TERMINATE_GRACE seconds."""
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(TERMINATE_GRACE)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    except OSError:
        pass


def remove(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def pump(stream, put):
    for line in stream:
        put(line)
    put(None)


def encoder_args(ext, have_encoder):
    """(muxer, encoder args) for the output extension. `have_encoder(name)` says whether ffmpeg has an encoder; ogg takes
    libopus, else libvorbis."""
    if ext == ".ogg":
        for lib in ("libopus", "libvorbis"):
            if have_encoder(lib):
                return "ogg", ["-c:a", lib, "-b:a", "192k"]
        raise Failure("denoise: this ffmpeg has no Opus or Vorbis encoder for .ogg")
    return CODECS[ext]


def argv(src, filter_, ext, dst, have_encoder):
    """ffmpeg arguments that write `src` (a WAV) as `dst` in the container of `ext`, 48 kHz, through `filter_` if any.
    File names are arguments only, never part of a filter string."""
    muxer, codec = encoder_args(ext, have_encoder)
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "info", "-nostats", "-progress", "pipe:1", "-y", "-i", src]
    if filter_:
        cmd += ["-af", filter_]
    return [*cmd, "-vn", "-map_metadata", "-1", "-ar", "48000", *codec, "-f", muxer, dst]


VIDEO_MUXERS = {".mp4": "mp4", ".mov": "mov", ".mkv": "matroska", ".webm": "webm"}
SUBTITLES = {".mp4": {"mov_text"}, ".mov": {"mov_text"}, ".webm": {"webvtt"}}  # .mkv takes any


def keep_subtitles(ext, subtitles):
    """Splits (index, codec) pairs into (the ones the container of `ext` can hold as a copy, the ones it cannot)."""
    allowed = SUBTITLES.get(ext)
    kept = [s for s in subtitles if allowed is None or s[1] in allowed]
    return kept, [s for s in subtitles if s not in kept]


def video_argv(video, clean, filter_, ext, dst, have_encoder, subtitles=(), audio_offset=0.0, audio_tags=()):
    """ffmpeg arguments that write `dst`: every video stream of `video` copied, the subtitle streams listed (by index),
    and `clean` (a WAV) through `filter_` as the only audio. Metadata and chapters come from `video`. File names are
    arguments only, never part of a filter string. `audio_offset` (seconds, never negative) is where the first audio
    stream of `video` started after the file's first timestamp: the clean WAV starts at 0, so it is delayed by that much
    to stay in sync. It is never negative because ffmpeg measures every stream against the earliest one. mkv attachments
    (fonts) are copied; data streams are not mapped. The first audio stream's tags `audio_tags` (pairs, such as language
    and title) are set on the new audio, which is flagged default. They are given as -metadata, not -map_metadata: an
    explicit stream-level -map_metadata would stop ffmpeg copying the tags of the other streams (attachment names)."""
    if ext == ".webm":
        if not have_encoder("libopus"):
            raise Failure("denoise: this ffmpeg has no Opus encoder for .webm")
        codec = ["-c:a", "libopus", "-b:a", "128k"]
    else:
        codec = ["-c:a", "aac", "-b:a", "192k"]
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "info", "-nostats", "-progress", "pipe:1", "-y",
           "-i", video]
    if audio_offset >= 0.001:
        # a delayed track is written with the encoder's priming (one AAC frame) taken off its start time again, so
        # it is added back to land where the source's audio was
        late = audio_offset + (0 if ext == ".webm" else AAC_DELAY)
        cmd += ["-itsoffset", f"{late:.3f}"]
    cmd += ["-i", clean]
    maps = ["-map", "0:v?", "-map", "1:a"]
    for index, _ in subtitles:
        maps += ["-map", f"0:{index}"]
    if ext == ".mkv":
        maps += ["-map", "0:t?"]
    cmd += [*maps, "-map_metadata", "0", "-disposition:a:0", "default", "-map_chapters", "0", "-c:v", "copy"]
    for key, value in audio_tags:
        cmd += ["-metadata:s:a:0", f"{key}={value}"]
    if subtitles:
        cmd += ["-c:s", "copy"]
    if filter_:
        cmd += ["-filter:a", filter_]
    cmd += ["-ar", "48000", *codec]
    if ext in (".mp4", ".mov"):
        cmd += ["-movflags", "+faststart"]
    return [*cmd, "-f", VIDEO_MUXERS[ext], dst]


def have_encoder(name):
    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return any(len(parts := line.split()) > 1 and parts[1] == name for line in out.splitlines())


def encode(cmd, expected, dst, call, max_seconds, span=(0, 100)):
    """Runs ffmpeg `cmd` writing `dst`. Returns ffmpeg's last log lines on success; a cancel raises Cancelled, a failure or
    the time limit raises Failure. Unless it succeeds `dst` is removed. The bar goes over `span`=(from, to) percent."""
    low, high = span
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace")
    except OSError as e:
        raise Failure(f"denoise: cannot run ffmpeg: {e.strerror or e}") from None
    call.track(proc)
    progress: queue.Queue = queue.Queue()
    errors: collections.deque = collections.deque(maxlen=STDERR_LINES)
    stdout, stderr = proc.stdout, proc.stderr
    assert stdout and stderr
    pumper = threading.Thread(target=pump, args=(stdout, progress.put), daemon=True)
    reader = threading.Thread(target=lambda: [errors.append(line) for line in stderr], daemon=True)
    pumper.start()
    reader.start()
    started = time.monotonic()
    last_bar = 0.0
    ok = False
    try:
        ui.bar(low)
        while True:
            if call.cancelled():
                raise Cancelled()
            if time.monotonic() - started > max_seconds:
                raise Failure(f"denoise: stopped after {max_seconds} seconds")
            try:
                line = progress.get(timeout=0.1)
            except queue.Empty:
                continue
            if line is None:
                break
            key, _, value = line.strip().partition("=")
            now = time.monotonic()
            if key == "out_time_us" and value.isdigit() and expected > 0 and now - last_bar >= BAR_EVERY:
                last_bar = now
                ui.bar(low + min(99, int(int(value) / 1e6 * 100 / expected)) * (high - low) // 100)
        code = proc.wait()
        if call.cancelled():
            raise Cancelled()
        reader.join(1)
        if code != 0:
            raise Failure(f"denoise: ffmpeg failed: {last_line(''.join(errors)) or f'exit code {code}'}")
        ok = True
    finally:
        if not ok:
            stop(proc)
            remove(dst)
    ui.bar(high)
    return "".join(errors)
