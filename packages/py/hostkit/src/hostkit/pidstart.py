"""Process identity: a pid with its start time, so a pid the system handed to another process is told apart."""

from __future__ import annotations

import shutil
import subprocess


def fingerprint(pid: int) -> str | None:
    """The start time of the process (`ps -o lstart=`): a reused pid has another one. None when it cannot be read."""
    ps = shutil.which("ps", path="/bin:/usr/bin")
    if ps is None:
        return None
    try:
        done = subprocess.run(
            [ps, "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
            env={"PATH": "/bin:/usr/bin", "LC_ALL": "C"},
            check=False,
        )
    except OSError, subprocess.SubprocessError:
        return None
    text = done.stdout.strip()
    return text if done.returncode == 0 and text else None
