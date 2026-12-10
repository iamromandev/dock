"""Hardware facts of this machine for the mesh `info` op: detectors are injected, a failing one gives None."""

import subprocess
import threading
import time

import hostkit
import pytest
from hostkit.mesh import hostinfo

GIB = 1024**3
VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               1000.
Pages active:                             5000.
Pages inactive:                           2000.
Pages speculative:                        500.
"""


def fake_run(table):
    """A runner answering by the tool name: a str is its output, an exception is raised."""

    def run(argv):
        out = table[argv[0]]
        if isinstance(out, Exception):
            raise out
        return out

    return run


def test_apple_silicon_is_mps_with_the_cpu_name_and_all_memory_as_gpu_memory():
    # bug: an arm64 Mac reported as `none`, or its unified memory not used as GPU memory

    def run(argv):
        return "34359738368\n" if argv[-1] == "hw.memsize" else "Apple M2 Max\n"

    f = hostinfo.detect_facts(run=run, system="Darwin", machine="arm64")
    assert f["gpu"] == {"kind": "mps", "name": "Apple M2 Max", "memory_mb": 32768}
    assert f["memory_total_mb"] == 32768 and f["os"] == "darwin" and f["arch"] == "arm64"
    assert f["dock"] == hostkit.__version__ and f["cpus"] > 0


@pytest.mark.parametrize(
    ("smi", "gpu"),
    [
        (
            "NVIDIA GeForce RTX 4090, 24564\nOther, 1\n",
            {"kind": "cuda", "name": "NVIDIA GeForce RTX 4090", "memory_mb": 24564},
        ),
        (FileNotFoundError(), {"kind": "none", "name": None, "memory_mb": None}),
        (subprocess.CalledProcessError(9, "nvidia-smi"), {"kind": None, "name": None, "memory_mb": None}),
        (subprocess.TimeoutExpired("nvidia-smi", 2), {"kind": None, "name": None, "memory_mb": None}),
        ("garbage with no comma", {"kind": None, "name": None, "memory_mb": None}),
    ],
)
def test_nvidia_smi_output_gives_cuda_a_missing_tool_none_and_a_failure_null(smi, gpu):
    # bug: a broken nvidia-smi reported as `none` (a guess) or raising, or the first line's fields misparsed
    meminfo = "MemTotal: 1024 kB\n"
    f = hostinfo.detect_facts(
        run=fake_run({"nvidia-smi": smi}), read=lambda _p: meminfo, system="Linux", machine="x86_64"
    )
    assert f["gpu"] == gpu


def test_a_hanging_detector_gives_null_within_the_timeout(tmp_path, monkeypatch):
    # bug: a hung tool blocking the info reply
    tool = tmp_path / "nvidia-smi"
    tool.write_text("#!/bin/sh\nsleep 5\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setattr(hostinfo, "TIMEOUT_SECONDS", 0.3)
    started = time.monotonic()
    f = hostinfo.detect_facts(read=lambda _p: "MemTotal: 1024 kB\n", system="Linux", machine="x86_64")
    assert f["gpu"]["kind"] is None and time.monotonic() - started < 2


def test_facts_are_cached_for_a_minute():
    # bug: detectors run on every info request, or cached forever
    calls, now = [], [100.0]

    def run(argv):
        calls.append(argv)
        raise FileNotFoundError

    kw = {
        "run": run,
        "read": lambda _p: "MemTotal: 1024 kB\n",
        "system": "Linux",
        "machine": "x86_64",
        "clock": lambda: now[0],
    }
    hostinfo.clear_cache()
    first = hostinfo.facts(**kw)
    now[0] += 59
    assert hostinfo.facts(**kw) == first and len(calls) == 1
    now[0] += 2
    hostinfo.facts(**kw)
    assert len(calls) == 2
    hostinfo.clear_cache()


def test_available_memory_is_read_live_from_meminfo_or_vm_stat():
    # bug: kB/pages/page-size mixed up, or free pages only counted
    meminfo = "MemTotal: 65536000 kB\nMemAvailable: 51200000 kB\n"
    assert hostinfo.available_mb(read=lambda _p: meminfo, system="Linux") == 50000
    run = fake_run({"vm_stat": VM_STAT})
    assert hostinfo.available_mb(run=run, system="Darwin") == (1000 + 2000 + 500) * 16384 // 1024**2
    assert hostinfo.available_mb(read=lambda _p: "nothing", system="Linux") is None
    assert hostinfo.available_mb(run=fake_run({"vm_stat": FileNotFoundError()}), system="Darwin") is None


def _kw(run, now):
    return {
        "run": run,
        "read": lambda _p: "MemTotal: 1024 kB\n",
        "system": "Linux",
        "machine": "x86_64",
        "clock": lambda: now[0],
    }


def test_concurrent_facts_share_one_detection_and_a_failed_one_is_cached_for_a_short_time():
    # bug: a hung detector gets a new thread and process per request, or a failure is re-detected on every call
    calls, now, release = [], [100.0], threading.Event()

    def run(argv):
        calls.append(argv)
        assert release.wait(5)
        raise subprocess.TimeoutExpired("nvidia-smi", 2)

    hostinfo.clear_cache()
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(hostinfo.facts(**_kw(run, now)))) for _ in range(12)
    ]
    for t in threads:
        t.start()
    time.sleep(0.3)
    release.set()
    for t in threads:
        t.join(5)
    assert len(calls) == 1 and len(results) == 12 and results[0]["gpu"]["kind"] is None
    results[0]["gpu"]["kind"] = "mutated"  # a copy: the cache is not shared with callers
    now[0] += 29
    assert hostinfo.facts(**_kw(run, now))["gpu"]["kind"] is None and len(calls) == 1
    now[0] += 2
    hostinfo.facts(**_kw(run, now))
    assert len(calls) == 2
    hostinfo.clear_cache()


def test_a_timed_out_tool_is_killed_with_its_children_and_the_wait_is_bounded(tmp_path, monkeypatch):
    # bug: the child of a hung script keeps the pipe open and the final wait blocks until it ends
    tool = tmp_path / "slowtool"
    tool.write_text("#!/bin/sh\nsleep 5\necho done\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setattr(hostinfo, "TIMEOUT_SECONDS", 0.3)
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        hostinfo._run(["slowtool"])
    assert time.monotonic() - started < 2


def test_available_memory_is_cached_for_a_moment():
    # bug: vm_stat run on every info request
    calls, now = [], [10.0]

    def run(argv):
        calls.append(argv)
        return VM_STAT

    hostinfo.clear_cache()
    first = hostinfo.current_available_mb(run=run, system="Darwin", clock=lambda: now[0])
    now[0] += 0.5
    assert (
        hostinfo.current_available_mb(run=run, system="Darwin", clock=lambda: now[0]) == first
        and len(calls) == 1
    )
    now[0] += 2
    hostinfo.current_available_mb(run=run, system="Darwin", clock=lambda: now[0])
    assert len(calls) == 2
    hostinfo.clear_cache()
