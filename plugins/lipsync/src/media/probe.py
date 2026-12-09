"""ffprobe: what a file holds. Adapted from plugins/denoise (plugins cannot import each other)."""

import json
import math
import subprocess
import time
from dataclasses import dataclass
from fractions import Fraction

from plugkit.cancel import Cancelled, Failure

PROTOCOLS = (
    "file,pipe"  # the only protocols ffmpeg and ffprobe may open: a crafted playlist cannot reach the network
)
PROBE_TIMEOUT = 60  # seconds
POLL = 0.1  # seconds between looks at the cancel flag
PLAYLISTS = {
    "hls",
    "applehttp",
    "concat",
    "sdp",
    "dash",
    "rtsp",
    "ffmetadata",
    "image2",
    "ffconcat",
    "tee",
}  # demuxers that read other files or URLs
VFR_TOLERANCE = 0.01  # relative gap between the average and the base frame rate that counts as variable


@dataclass(frozen=True)
class Info:
    duration: float  # seconds, of the container
    has_audio: bool
    has_video: bool  # a real video stream, not cover art
    video_seconds: float = 0.0  # of the video stream
    fps: float = 0.0  # average frame rate of the video stream
    width: int = 0  # as displayed: after the rotation in the metadata
    height: int = 0
    variable: bool = False  # the frame rate is not constant


def last_line(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "".join(c for c in lines[-1] if c.isprintable())[:300] if lines else ""


def number(value, default=0.0):
    try:
        n = float(value)
    except TypeError, ValueError:
        return default
    return n if math.isfinite(n) else default


def rate(value):
    """A frame rate like "30000/1001" as a float; 0 for "0/0" or anything odd."""
    try:
        return float(Fraction(str(value)))
    except ValueError, ZeroDivisionError:
        return 0.0


def rotation(stream):
    """Degrees the player turns the video, from the display matrix side data or the old rotate tag."""
    for side in stream.get("side_data_list") or []:
        if isinstance(side, dict) and "rotation" in side:
            return int(number(side["rotation"]))
    return int(number((stream.get("tags") or {}).get("rotate")))


def probe(path, name, call):
    """Info about the file; Failure when ffprobe cannot read it."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_streams",
        "-show_format",
        "-of",
        "json",
        "-protocol_whitelist",
        PROTOCOLS,
        "-i",
        path,
    ]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise Failure(f"lipsync: cannot run ffprobe: {e.strerror or e}") from None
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
                raise Failure("lipsync: ffprobe took too long") from None
    if call.cancelled():
        raise Cancelled()
    not_media = f"lipsync: {name} is not an audio or video file"
    if proc.returncode != 0:
        why = last_line(err.decode(errors="replace"))
        raise Failure(f"{not_media} (ffprobe: {why})" if why else not_media)
    try:
        data = json.loads(out)
        streams = [s for s in data.get("streams") or [] if isinstance(s, dict)]
        fmt = data.get("format") or {}
        names = set(str(fmt.get("format_name", "")).split(","))
        duration = float(str(fmt.get("duration")))
    except ValueError, AttributeError:
        raise Failure(not_media) from None
    if names & PLAYLISTS:
        raise Failure(f"lipsync: {name} is a playlist, not a media file")
    if not math.isfinite(duration) or duration <= 0:
        raise Failure(not_media + " (no duration)")
    has_audio = any(s.get("codec_type") == "audio" for s in streams)
    video = [
        s
        for s in streams
        if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
    ]
    if not video:
        return Info(duration, has_audio, False)
    v = video[0]
    width, height = int(number(v.get("width"))), int(number(v.get("height")))
    if rotation(v) % 180 == 90:
        width, height = height, width
    average, base = rate(v.get("avg_frame_rate")), rate(v.get("r_frame_rate"))
    variable = average > 0 and base > 0 and abs(average - base) / base > VFR_TOLERANCE
    seconds = number(v.get("duration")) or duration
    return Info(duration, has_audio, True, seconds, average or base, width, height, variable)
