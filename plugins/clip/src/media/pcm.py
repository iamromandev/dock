"""The audio of a video as PCM. Copied from plugins/dub's audio/mix.py (plugins cannot import each other)."""

import subprocess
import time

from media.probe import PROTOCOLS, last_line
from plugkit.cancel import Cancelled, Failure

POLL = 0.1
EXTRACT_TIMEOUT = 1800  # seconds, for up to two hours of video


def run_pcm(cmd, call, timeout, what):
    """The stdout of ffmpeg `cmd` (raw PCM). Raises Failure, Cancelled; a stuck ffmpeg is killed after `timeout`
    seconds. `what` is the activity named in the messages."""
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise Failure(f"clip: cannot run ffmpeg: {e.strerror or e}") from None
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
                raise Failure(f"clip: {what} took too long") from None
    if call.cancelled():
        raise Cancelled()
    if proc.returncode != 0:
        raise Failure(f"clip: cannot {what}: {last_line(err.decode(errors='replace')) or 'ffmpeg failed'}")
    return out


def extract_pcm(video, call):
    """16 kHz mono s16le PCM of the video's first audio stream. Raises Failure, Cancelled."""
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-protocol_whitelist", PROTOCOLS, "-i", video,
           "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "pipe:1"]
    return run_pcm(cmd, call, EXTRACT_TIMEOUT, "read the audio")
