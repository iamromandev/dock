"""Copied from plugins/subtitle, itself copied from plugins/convert (plugins cannot import each other).

ffprobe: what a file holds."""

import json
import math
import subprocess
import time
from dataclasses import dataclass

from plugkit.cancel import Cancelled, Failure

PROTOCOLS = "file,pipe"  # the only protocols ffmpeg and ffprobe may open: a crafted playlist cannot reach the network
PROBE_TIMEOUT = 60  # seconds
POLL = 0.1  # seconds between looks at the cancel flag
PLAYLISTS = {"hls", "applehttp", "concat", "sdp", "dash", "rtsp", "ffmetadata", "image2", "ffconcat", "tee"}  # demuxers that read other files or URLs


@dataclass(frozen=True)
class Info:
    duration: float | None
    has_audio: bool
    has_video: bool  # a real video stream, not cover art
    height: int | None
    cover_only: bool  # its only video stream is an attached picture
    channels: int = 0  # of the first audio stream
    subtitle_count: int = 0  # existing subtitle streams
    audio_codec: str = ""  # of the first audio stream
    video_index: int = 0  # stream index of the first real video stream
    width: int | None = None


def rotation_of(stream):
    """The display rotation in degrees (a Display Matrix or the old `rotate` tag), 0 when there is none."""
    for side in stream.get("side_data_list") or []:
        if isinstance(side, dict) and isinstance(side.get("rotation"), (int, float)):
            return int(side["rotation"])
    try:
        return int(str((stream.get("tags") or {}).get("rotate", 0)))
    except ValueError:
        return 0


def display_size(stream):
    """(width, height) of a video stream as shown: swapped for a quarter-turn rotation, the width scaled by the sample
    aspect ratio. (None, None) without a size."""
    width, height = stream.get("width"), stream.get("height")
    if not (isinstance(width, int) and isinstance(height, int)):
        return None, None
    try:
        num, den = (int(x) for x in str(stream.get("sample_aspect_ratio", "1:1")).split(":"))
        if num > 0 and den > 0 and num != den:
            width = round(width * num / den)
    except ValueError:
        pass
    if rotation_of(stream) % 180 == 90:
        width, height = height, width
    return width, height


def last_line(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "".join(c for c in lines[-1] if c.isprintable())[:300] if lines else ""


def probe(path, name, call):
    """Info about the file; Failure when ffprobe cannot read it or it holds no audio or video."""
    cmd = ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json",
           "-protocol_whitelist", PROTOCOLS, "-i", path]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise Failure(f"clip: cannot run ffprobe: {e.strerror or e}") from None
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
                raise Failure("clip: ffprobe took too long") from None
    if call.cancelled():
        raise Cancelled()
    not_media = f"clip: {name} is not an audio or video file"
    if proc.returncode != 0:
        why = last_line(err.decode(errors="replace"))
        raise Failure(f"{not_media} (ffprobe: {why})" if why else not_media)
    try:
        data = json.loads(out)
        streams = [s for s in data.get("streams") or [] if isinstance(s, dict)]
        fmt = data.get("format") or {}
        names = set(str(fmt.get("format_name", "")).split(","))
    except (ValueError, AttributeError):
        raise Failure(not_media) from None
    if names & PLAYLISTS:
        raise Failure(f"clip: {name} is a playlist, not a media file")
    video = [s for s in streams if s.get("codec_type") == "video"]
    real = [s for s in video if not (s.get("disposition") or {}).get("attached_pic")]
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    if not has_audio and not video:
        raise Failure(not_media)
    try:
        duration = float(str(fmt.get("duration")))
    except (TypeError, ValueError):
        duration = None
    if duration is not None and not (math.isfinite(duration) and duration > 0):
        duration = None
    if duration is None:
        raise Failure(not_media + " (no duration)")
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    channels = audio[0].get("channels") if audio else 0
    width, height = display_size(real[0]) if real else (None, None)
    return Info(duration, has_audio, bool(real), height, bool(video) and not real,
                channels if isinstance(channels, int) else 0,
                len([s for s in streams if s.get("codec_type") == "subtitle"]), str(audio[0].get("codec_name", "")) if audio else "",
                real[0].get("index") if real and isinstance(real[0].get("index"), int) else 0,
                width)
