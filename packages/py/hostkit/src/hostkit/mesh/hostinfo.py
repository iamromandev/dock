"""What this machine can say about itself for the mesh `info` op: GPU, memory, cpus, os, dock version.

Every detector runs behind TIMEOUT_SECONDS and gives None when it fails, hangs or its tool is missing: a value that
cannot be found is never guessed. The static facts are cached for CACHE_SECONDS; available memory is read live.
`run(argv) -> str` and `read(path) -> str` are injectable for tests.
"""

from __future__ import annotations

import copy
import os
import platform
import re
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

import hostkit

TIMEOUT_SECONDS = 2.0
CACHE_SECONDS = 60.0
FAILED_CACHE_SECONDS = (
    30.0  # a result with unknown values is kept this long, so a broken tool is not retried per request
)
AVAILABLE_CACHE_SECONDS = 1.5
KILL_WAIT_SECONDS = 1.0

_cache: tuple[float, dict] | None = None
_available: tuple[float, int | None] | None = None
_lock = threading.Lock()  # one detection at a time: concurrent callers wait for it and share its result


def _run(argv: list[str]) -> str:
    """The output of argv; a tool that outlives TIMEOUT_SECONDS is killed with its whole process group."""
    with subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True
    ) as proc:
        try:
            out, err = proc.communicate(timeout=TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                proc.kill()
            try:
                proc.communicate(timeout=KILL_WAIT_SECONDS)
            except subprocess.TimeoutExpired:
                pass
            raise
        if proc.returncode:
            raise subprocess.CalledProcessError(proc.returncode, argv, out, err)
        return out


def _read(path: str) -> str:
    return Path(path).read_text()


def _mb(n: int, unit: int) -> int:
    return n * unit // (1024 * 1024)


def _meminfo(read: Callable[[str], str], key: str) -> int | None:
    m = re.search(rf"^{key}:\s+(\d+)\s*kB", read("/proc/meminfo"), re.MULTILINE)
    return int(m.group(1)) // 1024 if m else None


def _total_mb(run, read, system: str) -> int | None:
    try:
        if system == "Darwin":
            return _mb(int(run(["sysctl", "-n", "hw.memsize"]).strip()), 1)
        if system == "Linux":
            return _meminfo(read, "MemTotal")
    except Exception:
        pass
    return None


def _gpu(run, total: int | None, system: str, machine: str) -> dict:
    none = {"kind": None, "name": None, "memory_mb": None}
    if system == "Darwin" and machine == "arm64":
        try:
            name = run(["sysctl", "-n", "machdep.cpu.brand_string"]).strip()
        except Exception:
            name = None
        return {"kind": "mps", "name": name or None, "memory_mb": total}
    try:
        out = run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"])
    except FileNotFoundError:
        return {"kind": "none", "name": None, "memory_mb": None}
    except Exception:
        return none
    try:
        name, memory = out.splitlines()[0].rsplit(",", 1)
        return {"kind": "cuda", "name": name.strip(), "memory_mb": int(memory.strip())}
    except IndexError, ValueError:
        return none


def detect_facts(
    *,
    run: Callable[[list[str]], str] = _run,
    read: Callable[[str], str] = _read,
    system: str | None = None,
    machine: str | None = None,
) -> dict:
    """The static facts, uncached."""
    system = system or platform.system()
    machine = machine or platform.machine()
    total = _total_mb(run, read, system)
    return {
        "gpu": _gpu(run, total, system, machine),
        "memory_total_mb": total,
        "cpus": os.cpu_count(),
        "os": system.lower() or None,
        "arch": machine or None,
        "dock": hostkit.__version__,
    }


def _complete(f: dict) -> bool:
    return f["gpu"]["kind"] is not None and f["memory_total_mb"] is not None


def _fresh(entry: tuple[float, dict] | None, now: float) -> bool:
    if entry is None:
        return False
    return now - entry[0] < (CACHE_SECONDS if _complete(entry[1]) else FAILED_CACHE_SECONDS)


def facts(*, clock: Callable[[], float] = time.monotonic, **kw) -> dict:
    """A copy of the static facts, detected at most once per CACHE_SECONDS (FAILED_CACHE_SECONDS when some are
    unknown), by one caller at a time. A cold call can take as long as its detectors' timeouts together; later ones
    answer from the cache."""
    global _cache
    with _lock:
        entry = _cache
        if entry is None or not _fresh(entry, clock()):
            entry = _cache = (clock(), detect_facts(**kw))
        return copy.deepcopy(entry[1])


def clear_cache() -> None:
    global _cache, _available
    _cache = _available = None


def available_mb(
    *, run: Callable[[list[str]], str] = _run, read: Callable[[str], str] = _read, system: str | None = None
) -> int | None:
    """Memory that can be used now, in MB, or None."""
    system = system or platform.system()
    try:
        if system == "Linux":
            return _meminfo(read, "MemAvailable")
        if system == "Darwin":
            out = run(["vm_stat"])
            size = re.search(r"page size of (\d+) bytes", out)
            pages = sum(
                int(m.group(1))
                for m in re.finditer(r"^Pages (?:free|inactive|speculative):\s+(\d+)\.", out, re.MULTILINE)
            )
            return _mb(pages, int(size.group(1))) if size else None
    except Exception:
        pass
    return None


def current_available_mb(*, clock: Callable[[], float] = time.monotonic, **kw) -> int | None:
    """available_mb, read at most once per AVAILABLE_CACHE_SECONDS."""
    global _available
    with _lock:
        now = clock()
        if _available is None or now - _available[0] >= AVAILABLE_CACHE_SECONDS:
            _available = (now, available_mb(**kw))
        return _available[1]
