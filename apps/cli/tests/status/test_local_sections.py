"""dock status: the machine, servers and hosted apps sections, and that status writes nothing."""

import os
from pathlib import Path

import pytest
from statuskit import Docker, app_line, make_run, new_store, record, section, snap, tree, write_mesh
from hostkit import server
from hostkit.queue import Queue


def test_machine_shows_unknown_for_missing_gpu_and_memory():
    # catches: a None memory or GPU kind formatted as "None" or a crash
    facts = {"gpu": {"kind": None, "name": None, "memory_mb": None}, "memory_total_mb": None}
    lines = snap(new_store(), facts=lambda: facts, available=lambda: None)
    assert section(lines, "machine") == ["machine: unknown / unknown GB free, GPU unknown"]


def test_machine_header_with_values():
    # catches: wrong units or free/total swapped
    assert section(snap(new_store()), "machine") == ["machine: 11.7 / 32 GB free, GPU mps (Apple M3)"]


@pytest.mark.parametrize("populated", [False, True])
def test_local_status_writes_nothing_not_even_a_file_mode(populated):
    # catches: a collector that creates mesh/, locks, prunes files or chmods a 0755 mesh/ to 0700 (NFR2)
    store = new_store()
    if populated:
        Queue(store.home).add(["job"], "/", None, None)
        make_run(store, "20261211T101500Z-3f9a1c2b", "failed", 2)
        write_mesh(store, [("box", "fp1")], [record("fp1", "box", 1, "render")])
        os.chmod(Path(store.home) / "mesh", 0o755)
    before = tree(store.home)
    lines = snap(store)
    assert tree(store.home) == before
    if populated:
        assert section(lines, "mesh peers")[0] == "mesh peers: 1 paired, not checked"
        assert section(lines, "sent jobs")[0] == "sent jobs: 1 unfinished"
    assert [line.split(":")[0] for line in lines if not line.startswith(" ")] == [
        "machine",
        "servers",
        "hosted apps",
        "queue",
        "schedule",
        "flow runs",
        "mesh peers",
        "sent jobs",
    ]


def test_servers_row_shows_port_uptime_and_health():
    # catches: a server row without health, or health asked for the wrong port
    store = new_store()
    pid = os.getpid()
    rec = {
        "pid": pid,
        "pgid": os.getpgid(pid),
        "port": 4321,
        "started": 1_000_000.0 - 75,
        "lstart": server._fingerprint(pid),
    }
    (store.home / "servers.json").write_text(__import__("json").dumps({"dev.dock.x": rec}))
    asked = []
    lines = snap(store, healthy=lambda port, path: asked.append(port) or False)
    assert section(lines, "servers") == ["servers: 1 running", "  dev.dock.x 4321 up 1m15s not answering"]
    assert asked == [4321]


def test_hosted_apps_count_and_running_rows():
    # catches: stopped apps listed as rows or counted as running
    out = "\n".join([app_line("api", 8080, "Up 3 minutes"), app_line("old", 9000, "Exited (1) 2 hours ago")])
    lines = snap(new_store(), runner=Docker(out))
    assert section(lines, "hosted apps") == ["hosted apps: 1 running, 1 stopped", "  api  port 8080"]


def test_a_failing_source_is_an_error_line_and_the_rest_print():
    # catches: one broken collector aborting the whole screen (R9)
    lines = snap(new_store(), runner=Docker("docker \x1b[31mis\x07 down", 1))
    assert section(lines, "hosted apps")[0].startswith("hosted apps: error: ")
    assert (
        "\x1b" not in "".join(lines)
        and "\x07" not in "".join(lines)
        and "\ufffd[31m" in section(lines, "hosted apps")[0]
    )
    assert section(lines, "queue") == ["queue: none"]
