"""ffprobe: what a file holds. Adapted from plugins/clip (plugins cannot import each other)."""

import json
import math
import subprocess
import time
from dataclasses import dataclass, field

from plugkit.cancel import Cancelled, Failure

PROTOCOLS = "file,pipe"  # the only protocols ffmpeg and ffprobe may open: a crafted playlist cannot reach the network
PROBE_TIMEOUT = 60  # seconds
POLL = 0.1  # seconds between looks at the cancel flag
PLAYLISTS = {"hls", "applehttp", "concat", "sdp", "dash", "rtsp", "ffmetadata", "image2", "ffconcat", "tee"}  # demuxers that read other files or URLs


@dataclass(frozen=True)
class Info:
    duration: float
    has_audio: bool
    has_video: bool  # a real video stream, not cover art
    channels: int  # of the first audio stream
    audio_count: int = 0
    subtitles: tuple = field(default=())  # (stream index, codec name) of each subtitle stream
    data_count: int = 0  # data streams (timecode and the like)
    audio_offset: float = 0.0  # seconds the first audio stream starts after the file's first timestamp
    audio_tags: tuple = field(default=())  # (key, value) tags of the first audio stream


def last_line(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "".join(c for c in lines[-1] if c.isprintable())[:300] if lines else ""


def seconds(value):
    """A start time as seconds; a missing or odd value counts as 0."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def probe(path, name, call):
    """Info about the file; Failure when ffprobe cannot read it."""
    cmd = ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json",
           "-protocol_whitelist", PROTOCOLS, "-i", path]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise Failure(f"denoise: cannot run ffprobe: {e.strerror or e}") from None
    call.track(proc)
    deadline = time.monotonic() + PROBE_TIMEOUT
    while True:
        try:
            out, err = proc.communicate(timeout=POLL)
            break
        except subprocess.TimeoutExpired:
            if call.cancelled() or time.monotonic() > deadline:
                proc.kill()
                proc.communicate()
                if call.cancelled():
                    raise Cancelled() from None
                raise Failure("denoise: ffprobe took too long") from None
    if call.cancelled():
        raise Cancelled()
    not_media = f"denoise: {name} is not an audio or video file"
    if proc.returncode != 0:
        why = last_line(err.decode(errors="replace"))
        raise Failure(f"{not_media} (ffprobe: {why})" if why else not_media)
    try:
        data = json.loads(out)
        streams = [s for s in data.get("streams") or [] if isinstance(s, dict)]
        fmt = data.get("format") or {}
        names = set(str(fmt.get("format_name", "")).split(","))
        duration = float(str(fmt.get("duration")))
    except (ValueError, AttributeError):
        raise Failure(not_media) from None
    if names & PLAYLISTS:
        raise Failure(f"denoise: {name} is a playlist, not a media file")
    if not math.isfinite(duration) or duration <= 0:
        raise Failure(not_media + " (no duration)")
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    video = [s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    channels = audio[0].get("channels") if audio else 0
    subs = tuple((s.get("index"), str(s.get("codec_name"))) for s in streams if s.get("codec_type") == "subtitle")
    data = sum(1 for s in streams if s.get("codec_type") == "data")
    offset = max(0.0, seconds(audio[0].get("start_time")) - seconds(fmt.get("start_time"))) if audio else 0.0
    raw = (audio[0].get("tags") if audio else None) or {}
    tags = tuple((str(k), str(v)) for k, v in raw.items()) if isinstance(raw, dict) else ()
    return Info(duration, bool(audio), bool(video), channels if isinstance(channels, int) else 0, len(audio), subs, data,
                offset, tags)
