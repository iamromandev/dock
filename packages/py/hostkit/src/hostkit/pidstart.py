"""Process identity: a pid with its start time, so a pid the system handed to another process is told apart."""

from __future__ import annotations

import os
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


def same(pid: int, lstart: str | None) -> bool | None:
    """Whether `pid` is still the process that started at `lstart`. False when it is gone or another process has the
    pid. None when a process is there but cannot be compared (`ps` failed, or no start time was saved): it must be
    neither signalled nor forgotten."""
    if pid < 1:  # a damaged record: 0 and below name process groups
        return False
    now = fingerprint(pid)
    if now is not None and lstart is not None:
        return now == lstart
    try:
        os.kill(pid, 0)
    except ProcessLookupError, OverflowError:
        return False
    except OSError:  # there, but not ours
        pass
    return None
