"""The ffmpeg command line for a conversion: pure, no I/O."""

from dataclasses import dataclass

from media.probe import PROTOCOLS
from plugkit.cancel import Failure

USAGE = -32602  # the host answers a usage error with this code, not a plain failure

AUDIO, VIDEO, GIF = "audio", "video", "gif"
TARGETS = {**dict.fromkeys(["mp3", "m4a", "aac", "wav", "flac", "ogg", "opus"], AUDIO),
           **dict.fromkeys(["mp4", "mkv", "webm", "mov"], VIDEO), "gif": GIF}
MUXERS = {"m4a": "ipod", "aac": "adts", "mkv": "matroska"}  # the others are named like their extension
LEVELS = ("low", "medium", "high")
LOSSLESS = ("wav", "flac")
GIF_WARN_SECONDS = 60
GIF_FPS = 15

# audio: encoder, flag and the low/medium/high values
AUDIO_QUALITY = {
    "mp3": ("libmp3lame", "-b:a", ("128k", "192k", "256k")),
    "m4a": ("aac", "-b:a", ("96k", "160k", "256k")),
    "aac": ("aac", "-b:a", ("96k", "160k", "256k")),
    "ogg": ("libvorbis", "-q:a", ("3", "5", "7")),
    "opus": ("libopus", "-b:a", ("64k", "96k", "160k")),
}
LOSSLESS_CODEC = {"wav": "pcm_s16le", "flac": "flac"}
X264_CRF = ("28", "23", "19")
VP9_CRF = ("38", "32", "28")


@dataclass(frozen=True)
class Request:
    to: str
    start: float | None = None
    end: float | None = None
    size: int | None = None  # at most this height
    quality: str | None = None


def num(x):
    return f"{x:.3f}".rstrip("0").rstrip(".")


def check(req):
    """Usage errors that need no probe."""
    if req.size is not None and TARGETS[req.to] == AUDIO:
        raise Failure(f"convert: --size does not apply to the audio target {req.to}", USAGE)
    if req.end is not None and req.end <= (req.start or 0.0):
        raise Failure("convert: --end must be after --start", USAGE)


def notes(req, expected):
    """Things to tell the user that are not errors."""
    out = []
    if req.to in LOSSLESS and req.quality is not None:
        out.append(f"convert: {req.to} is lossless, so --quality is ignored")
    if req.to == "gif" and req.quality is not None:
        out.append("convert: a gif has no quality setting, so --quality is ignored")
    if req.to == "gif" and expected > GIF_WARN_SECONDS:
        out.append(f"convert: the gif will be {expected:.0f} s long (over {GIF_WARN_SECONDS} s); use --start and --end to cut it")
    return out


def scale(size):
    """Even sides always: yuv420p encoders refuse odd ones. With a size: at most that height, never up."""
    if size:
        return f"scale=-2:'trunc(min(ih,{size})/2)*2'"
    return "scale=trunc(iw/2)*2:trunc(ih/2)*2"


def audio_args(to, level, channels=0):
    if to in LOSSLESS:
        return ["-c:a", LOSSLESS_CODEC[to]]
    codec, flag, values = AUDIO_QUALITY[to]
    args = ["-c:a", codec, flag, values[level]]
    if to == "mp3" or (to in ("m4a", "aac") and channels > 2):
        args += ["-ac", "2"]
    return args


def video_args(to, level, size):
    args = ["-vf", scale(size)]
    if to == "webm":
        return [*args, "-c:v", "libvpx-vp9", "-crf", VP9_CRF[level], "-b:v", "0", "-row-mt", "1", "-deadline", "good",
                "-cpu-used", "2"]
    args += ["-c:v", "libx264", "-crf", X264_CRF[level], "-preset", "medium", "-pix_fmt", "yuv420p"]
    if to in ("mp4", "mov"):
        args += ["-movflags", "+faststart"]
    return args


def build(req, info, src, dst):
    """(argv, expected_seconds) converting `src` to `dst` as `req` says. Raises Failure for what cannot be done."""
    check(req)
    kind = TARGETS[req.to]
    if kind != AUDIO and not info.has_video:
        raise Failure(f"convert: {src.rsplit('/', 1)[-1]} has no video to convert to {req.to}")
    if kind == AUDIO and not info.has_audio:
        raise Failure(f"convert: {src.rsplit('/', 1)[-1]} has no audio to convert to {req.to}")
    level = LEVELS.index(req.quality or "medium")
    duration = info.duration or 0.0
    start = req.start or 0.0
    if start >= duration:
        raise Failure(f"convert: --start {num(start)} is past the end of the file ({num(duration)} s)")
    end = min(req.end, duration) if req.end is not None else duration
    expected = end - start
    if expected < 0.001:  # -t would round to 0
        raise Failure("convert: the range between --start and --end is too short", USAGE)
    argv = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-protocol_whitelist", PROTOCOLS]
    if start:
        argv += ["-ss", num(start)]
    argv += ["-i", src]
    if req.end is not None and req.end < duration:
        argv += ["-t", num(expected)]
    if kind == AUDIO:
        argv += ["-vn", "-map", "0:a:0", *audio_args(req.to, level, info.channels)]
    elif kind == GIF:
        graph = f"[0:v:0]fps={GIF_FPS},{scale(req.size)},"
        graph += "split[a][b];[a]palettegen[p];[b][p]paletteuse[out]"
        argv += ["-filter_complex", graph, "-map", "[out]", "-an"]
    else:
        argv += ["-map", "0:v:0", *video_args(req.to, level, req.size)]
        if info.has_audio:
            argv += ["-map", "0:a:0?", "-c:a", "libopus" if req.to == "webm" else "aac"]
            if req.to != "webm":
                argv += ["-b:a", "160k"]
    argv += ["-f", MUXERS.get(req.to, req.to), "-progress", "pipe:1", "-nostats", "-y", dst]
    return argv, expected
