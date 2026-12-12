"""Bounded subprocess calls for read-mostly probes (doctor) and container runtime commands (clean)."""

from __future__ import annotations

import os
import signal
import subprocess


def run_bounded(argv: list[str], timeout: float) -> tuple[int, str]:
    """(exit code, output); a command that outlives `timeout` is killed with its whole process group (TimeoutError)."""
    with subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,
    ) as proc:
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            try:
                proc.communicate(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
            raise TimeoutError(f"no answer in {timeout:g} s") from None
        return proc.returncode, out or ""
