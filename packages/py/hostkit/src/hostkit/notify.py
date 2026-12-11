"""A desktop notification, best effort: `desktop(title, body)` says whether one was shown.

macOS uses osascript, Linux notify-send; anything else, a missing program, a failure or a hang (cut after 5 seconds)
is just False. The text goes as separate argv items, never through a shell or into AppleScript source.
"""

from __future__ import annotations

import shutil
import subprocess
import sys

from hostkit import uimsg

MAX_TEXT = 200
TIMEOUT = 5

_MAC_SCRIPT = [
    "-e", "on run argv",
    "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
    "-e", "end run",
]  # fmt: skip


def _clean(text: str) -> str:
    return uimsg.sanitize(str(text))[:MAX_TEXT]


def desktop(title: str, body: str, *, platform=sys.platform, which=shutil.which, run=subprocess.run) -> bool:
    title, body = _clean(title), _clean(body)
    if platform == "darwin" and (found := which("osascript")):
        argv = [found, *_MAC_SCRIPT, "--", title, body]
    elif platform.startswith("linux") and (found := which("notify-send")):
        argv = [found, "--", title, body]
    else:
        return False
    try:
        done = run(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=TIMEOUT,
            check=False,
        )
    except OSError, subprocess.SubprocessError:
        return False
    return done.returncode == 0
