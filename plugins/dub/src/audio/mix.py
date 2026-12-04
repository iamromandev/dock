"""The audio of a video and the mix of the dubbed clips over it, with ffmpeg. The ffmpeg runner and the probe are in
media/ (copied from plugins/subtitle).

The mix has a fixed number of ffmpeg inputs however many lines there are. Each clip is sped up with one small ffmpeg
call (atempo) and decoded to 24 kHz mono float PCM; Python places each at its start sample in one buffer as long as the
video (summing where clips overlap, the sum clipped to +-1) and writes it as one WAV. The final ffmpeg command has two
inputs, the video and that WAV: a filter graph, written to a file and passed with -filter_complex_script (so it never
holds segment text), turns the original down by DUCK_DB, mixes without scaling and limits against clipping.
Memory: the buffer is 4 bytes per sample, 24000 samples per second: about 173 MB for the longest video (30 minutes).
The audio is AAC, except in a webm, which cannot hold AAC: there it is Opus."""

import functools
import re
import struct
import subprocess
import sys
import time
from array import array
from typing import NamedTuple

from media.probe import PROTOCOLS, last_line
from plugkit.cancel import Cancelled, Failure

DUCK_DB = 15
AUDIO_CODEC = {"mp4": "aac", "mov": "aac", "mkv": "aac", "webm": "libopus"}
MUXER = {"mp4": "mp4", "mov": "mov", "mkv": "matroska", "webm": "webm"}
POLL = 0.1
EXTRACT_TIMEOUT = 600  # seconds
CLIP_TIMEOUT = 120  # seconds for the speed-up of one clip
RATE = 24000  # Hz of the dub track: the narrate server's rate


class Clip(NamedTuple):
    speed: float  # atempo factor
    start: float  # seconds into the video


def run_pcm(cmd, call, timeout, what):
    """The stdout of ffmpeg `cmd` (raw PCM). Raises Failure, Cancelled; a stuck ffmpeg is killed after `timeout`
    seconds. `what` is the activity named in the messages."""
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise Failure(f"dub: cannot run ffmpeg: {e.strerror or e}") from None
    call.track(proc)
    deadline = time.monotonic() + timeout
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
                raise Failure(f"dub: {what} took too long") from None
    if call.cancelled():
        raise Cancelled()
    if proc.returncode != 0:
        raise Failure(f"dub: cannot {what}: {last_line(err.decode(errors='replace')) or 'ffmpeg failed'}")
    return out


def extract_pcm(video, call):
    """16 kHz mono s16le PCM of the video's first audio stream. Raises Failure, Cancelled."""
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-protocol_whitelist", PROTOCOLS, "-i", video,
           "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"]
    return run_pcm(cmd, call, EXTRACT_TIMEOUT, "read the audio")


def sped_up(path, speed, call):
    """The samples (array of float) of the WAV `path` at 24 kHz mono, played `speed` times faster."""
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-protocol_whitelist", PROTOCOLS, "-i", path,
           "-af", f"atempo={speed:.4f}", "-ac", "1", "-ar", str(RATE), "-f", "f32le" if sys.byteorder == "little" else "f32be",
           "pipe:1"]
    data = run_pcm(cmd, call, CLIP_TIMEOUT, "speed up a line")
    out = array("f")
    out.frombytes(data[:len(data) // 4 * 4])
    return out


class Track:
    """The dub track: float samples for `duration` seconds, silent until clips are added."""

    def __init__(self, duration):
        self.buf = array("f", bytes(4 * int(duration * RATE)))
        self.high = 0  # nothing at or after this index has been written yet

    def add(self, samples, start):
        """Places `samples` at second `start`: summed (clipped to +-1) where earlier clips are, copied elsewhere,
        and cut at the end of the track. Returns True when it was cut."""
        at = int(start * RATE)
        room = max(len(self.buf) - at, 0)
        cut = len(samples) > room
        samples = samples[:room]
        end = at + len(samples)
        for i in range(at, min(self.high, end)):
            self.buf[i] = max(-1.0, min(1.0, self.buf[i] + samples[i - at]))
        fresh = max(at, self.high)
        if end > fresh:
            self.buf[fresh:end] = samples[fresh - at:]
            self.high = end
        return cut

    def write(self, dst):
        """The track as a 32-bit float mono WAV file at `dst`."""
        data = self.buf
        if sys.byteorder == "big":
            data = array("f", data)
            data.byteswap()
        size = len(data) * 4
        with open(dst, "wb") as fh:
            fh.write(struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + size, b"WAVE", b"fmt ", 16, 3, 1, RATE, RATE * 4, 4,
                                 32, b"data", size))
            fh.write(data)


def dub_track(clips, duration, dst, call, progress=None):
    """Writes the WAV `dst` of `clips` [(wav path, Clip)] sped up and placed at their starts over `duration` seconds.
    `progress(done, total)` is called after each clip. Returns how many clips were cut off at the end. Raises
    Failure, Cancelled."""
    track = Track(duration)
    cut = 0
    for k, (path, clip) in enumerate(clips, 1):
        cut += track.add(sped_up(path, clip.speed, call), clip.start)
        if progress:
            progress(k, len(clips))
    track.write(dst)
    return cut


def script(duration):
    """The filter graph text. Input 0 is the video, input 1 the dub track; the result is the label [out]. The
    original is padded with silence to `duration` seconds so the mix is as long as the video."""
    return (f"[0:a:0]volume=-{DUCK_DB}dB,apad=whole_dur={duration:.3f}[bg];\n"
            "[bg][1:a]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95:level=0[out]\n")


@functools.cache
def graph_option():
    """The ffmpeg option that reads a filter graph from a file: `-/filter_complex` from ffmpeg 7, where
    `-filter_complex_script` was removed (ffmpeg 9 refuses it), and `-filter_complex_script` before."""
    try:
        out = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    m = re.match(r"ffmpeg version n?(\d+)", out)
    return "-/filter_complex" if m is None or int(m.group(1)) >= 7 else "-filter_complex_script"


def argv(video, dub_path, script_path, out, container):
    """The ffmpeg command: the video stream copied, the mixed audio encoded, the container kept."""
    return ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-protocol_whitelist", PROTOCOLS, "-i", video,
            "-i", dub_path, graph_option(), script_path, "-map", "0:v:0", "-map", "[out]", "-c:v", "copy",
            "-c:a", AUDIO_CODEC[container], "-b:a", "160k", "-f", MUXER[container],
            "-progress", "pipe:1", "-nostats", "-y", out]
