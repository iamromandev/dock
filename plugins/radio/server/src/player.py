"""One ffplay child process that plays a stream. Callers serialise access with their own lock."""

import atexit
import os
import shutil
import signal
import subprocess

START_WAIT = 2  # seconds to see whether ffplay survives opening the stream
STOP_WAIT = 3  # seconds between SIGTERM and SIGKILL
PROTOCOLS = "http,https,tcp,tls,crypto"  # what ffplay may open: no file:, concat:, subfile: and the like

GRACE = 0.1  # seconds more to see whether a process that was still running at the deadline is really alive

_proc = None
_url = None


class NoPlayer(RuntimeError):
    """ffplay is not installed."""


class StreamFailed(RuntimeError):
    """ffplay left right after it was started."""


def _alive():
    return _proc is not None and _proc.poll() is None


def stop():
    """Stop the player. Returns whether something was playing."""
    global _proc, _url
    proc, _proc, _url = _proc, None, None
    if proc is None or proc.poll() is not None:
        return False
    for sig, wait in ((signal.SIGTERM, STOP_WAIT), (signal.SIGKILL, None)):
        try:
            os.killpg(proc.pid, sig)  # its own session: the group is only ffplay
        except ProcessLookupError:
            break
        try:
            proc.wait(wait)
            break
        except subprocess.TimeoutExpired:
            continue
    return True


def start(url):
    """Play `url`, replacing any running player. Raises NoPlayer if ffplay is missing, StreamFailed if it exits early."""
    global _proc, _url
    stop()
    ffplay = shutil.which("ffplay")
    if ffplay is None:
        raise NoPlayer("ffplay not found; install ffmpeg")
    proc = subprocess.Popen(
        [ffplay, "-nodisp", "-autoexit", "-nostdin", "-loglevel", "error", "-protocol_whitelist", PROTOCOLS, url],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        proc.wait(START_WAIT)
    except subprocess.TimeoutExpired:
        try:
            proc.wait(GRACE)  # a process that dies right at the deadline must not count as playing
        except subprocess.TimeoutExpired:
            pass
    if proc.poll() is not None:
        raise StreamFailed("stream could not be opened")
    _proc, _url = proc, url


def state():
    """The URL being played, or None once the player has exited."""
    return _url if _alive() else None


atexit.register(stop)
