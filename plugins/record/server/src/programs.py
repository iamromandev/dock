"""The programs the helper runs. A helper started by the cross app or an agent may have a short PATH, so ffmpeg is also
looked for where Homebrew puts it, each time anew: it may be installed while the helper runs."""

import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass

from errors import Refusal

PLACES = ("/opt/homebrew/bin", "/usr/local/bin")
NO_FFMPEG = "dock record needs ffmpeg on this Mac. Install it with: brew install ffmpeg"


def microphone(index: int) -> list[str]:
    """The ffmpeg options that read the microphone with this index in ffmpeg's own list."""
    return ["-f", "avfoundation", "-i", f":{index}"]


@dataclass(frozen=True)
class Programs:
    path: str  # a PATH
    source: Callable[[int], list[str]] = microphone  # another one lets tests and trials record a generated tone
    profiler: str = "/usr/sbin/system_profiler"
    caffeinate: str = "/usr/bin/caffeinate"
    shell: str = "/bin/sh"  # runs the guard, see recorder.py

    def find(self, name: str) -> str:
        """The full path of ffmpeg or ffprobe."""
        folders = [f for f in (*self.path.split(os.pathsep), *PLACES) if os.path.isabs(f)]
        found = shutil.which(name, path=os.pathsep.join(folders)) if folders else None
        if not found:
            raise Refusal(501, NO_FFMPEG)
        return found
