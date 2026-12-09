"""Encoding the synced frames and muxing the given audio, with the AI-altered tag."""

import subprocess
import time

from media.proc import PROTOCOLS, failed, spawn, stop
from plugkit.cancel import Cancelled, Failure
from work.timeline import FPS

TAG = "lip-synced by dock (MuseTalk) — AI-altered video"
MUXERS = {".mp4": "mp4", ".mov": "mov", ".mkv": "matroska", ".webm": "webm"}
VIDEO = {  # extension -> encoder arguments: H.264 CRF 18, or VP9 for webm
    ".mp4": ["-c:v", "libx264", "-crf", "18", "-preset", "medium"],
    ".mov": ["-c:v", "libx264", "-crf", "18", "-preset", "medium"],
    ".mkv": ["-c:v", "libx264", "-crf", "18", "-preset", "medium"],
    ".webm": ["-c:v", "libvpx-vp9", "-crf", "20", "-b:v", "0", "-deadline", "good", "-cpu-used", "4"],
}
AUDIO = {".webm": ["-c:a", "libopus", "-b:a", "128k"]}  # the others: AAC
EVEN = (
    "crop=trunc(iw/2)*2:trunc(ih/2)*2"  # yuv420p needs even sides: an odd frame loses its last row or column
)
MUX_TIMEOUT = 3600  # seconds
POLL = 0.1


class Encoder:
    """`with Encoder(ext, dst, call) as e`: `e.write(jpeg)` for each frame in order, then `e.finish()`. Writes a
    video-only Matroska file to `dst` at 25 fps (the container does not matter: `mux` puts it in the final one). Leaving
    the block without `finish()` (an error or a cancel) kills ffmpeg."""

    def __init__(self, ext, dst, call):
        self.ext, self.dst, self.call = ext, dst, call

    def __enter__(self):
        cmd = [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-f",
            "image2pipe",
            "-framerate",
            str(FPS),
            "-c:v",
            "mjpeg",
            "-i",
            "pipe:0",
            "-vf",
            f"{EVEN},format=yuv420p",
            *VIDEO[self.ext],
            "-r",
            str(FPS),
            "-f",
            "matroska",
            self.dst,
        ]
        self.proc, self.tail = spawn(cmd, self.call, stdin=subprocess.PIPE)
        self.done = False
        return self

    def __exit__(self, *exc):
        if not self.done:
            stop(self.proc)
        return False

    def write(self, jpeg):
        if self.call.cancelled():
            raise Cancelled()
        assert self.proc.stdin
        try:
            self.proc.stdin.write(jpeg)
        except OSError:
            if self.call.cancelled():
                raise Cancelled() from None
            raise failed(self.tail, self.proc.poll()) from None

    def finish(self):
        assert self.proc.stdin
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        code = self.proc.wait()
        self.done = True
        if self.call.cancelled():
            raise Cancelled()
        if code != 0:
            raise failed(self.tail, code)


def mux_args(video, audio, ext, dst):
    """ffmpeg arguments that put the video-only file and the given audio (its first audio stream, nothing else of it)
    into `dst` in the container of `ext`, with the AI-altered tag on the container and, for mkv and webm, the video
    stream. The names are arguments only, never part of a filter string."""
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-y",
        *PROTOCOLS,
        "-i",
        video,
        *PROTOCOLS,
        "-i",
        audio,
        "-map",
        "0:v:0",
        "-map",
        "1:a:0",
        "-map_metadata",
        "-1",
        "-c:v",
        "copy",
        *AUDIO.get(ext, ["-c:a", "aac", "-b:a", "192k"]),
        "-metadata",
        f"comment={TAG}",
    ]
    if ext in (".mkv", ".webm"):
        cmd += ["-metadata:s:v:0", f"comment={TAG}"]
    if ext in (".mp4", ".mov"):
        cmd += ["-movflags", "+faststart"]
    return [*cmd, "-f", MUXERS[ext], dst]


def mux(video, audio, ext, dst, call):
    """Runs the mux; Failure if ffmpeg fails, Cancelled after a cancel (dst is the caller's to remove)."""
    proc, tail = spawn(mux_args(video, audio, ext, dst), call, stdin=subprocess.DEVNULL)
    deadline = time.monotonic() + MUX_TIMEOUT
    try:
        while True:
            try:
                code = proc.wait(POLL)
                break
            except subprocess.TimeoutExpired:
                if call.cancelled():
                    raise Cancelled() from None
                if time.monotonic() > deadline:
                    raise Failure(
                        f"lipsync: ffmpeg took more than {MUX_TIMEOUT} seconds to write the file"
                    ) from None
    finally:
        stop(proc)
    if call.cancelled():
        raise Cancelled()
    if code != 0:
        raise failed(tail, code)
