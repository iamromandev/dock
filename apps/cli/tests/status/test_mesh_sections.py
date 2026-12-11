"""dock status: the mesh peers and sent jobs sections, the network deadline and the read-only guards."""

import json
import socket
import time
from pathlib import Path

import pytest
from statuskit import gate, new_store, record, section, snap, tree, write_mesh, write_server
from hostkit.mesh import identity
from hostkit.mesh.jobclient import Row
from hostkit.mesh.peers import Peer, Peers
from src.commands import status


def _row(peer: str, n: int, reach: str, label: str = "render") -> Row:
    return Row(
        f"{peer}-{n}",
        peer,
        n,
        label,
        "running",
        999_900.0,
        999_900.0,
        None,
        None,
        None,
        999_900.0,
        reach=reach,
    )


def _never(*_a, **_k):
    raise AssertionError("the network was used")


@pytest.mark.parametrize("n", [2, 20])
def test_peers_and_servers_that_never_answer_cannot_hold_status_past_the_deadline(n):
    # catches: waiting for a hung probe or health check, probes queued behind busy workers (peers past the 16th,
    # sent jobs falling back), or an unmarked stale job (AC6, NFR1)
    store = new_store()
    peers = [(f"slow{i}", f"fp{i}") for i in range(1, n)] + [("fast", "fp0")]
    write_mesh(store, peers, [record("fp1", "slow1", 1, "fromfile")])
    write_server(store)
    with gate() as stuck:

        def probe(peer):
            return True if peer.name == "fast" else (stuck.wait(30) and False)

        def list_jobs(_store, *, deadline):
            return [_row("slow1", 1, "unreachable", "fromnet")]

        t0 = time.monotonic()
        lines = snap(
            store, local=False, probe=probe, list_jobs=list_jobs, healthy=lambda port, path: stuck.wait(30)
        )
        assert time.monotonic() - t0 < 2.6
    got = section(lines, "mesh peers")
    assert got[0] == f"mesh peers: {n} paired, 1 online"
    assert all(r.endswith("not answering") for r in got[1:] if "fast" not in r)  # only five rows are shown
    assert section(lines, "servers")[1].endswith("not answering")
    sent = section(lines, "sent jobs")
    assert sent[1].endswith("fromnet (last known)")


@pytest.mark.parametrize("failure", ["stuck", "raises"])
def test_list_jobs_that_fails_or_does_not_finish_falls_back_or_says_why(monkeypatch, failure):
    # catches: sent jobs blocking on a slow list_jobs, showing no jobs, or hiding a real error as last known state
    monkeypatch.setattr(status, "NET_SECONDS", 0.05)
    store = new_store()
    write_mesh(
        store, [("box", "fp1")], [record("fp1", "box", 4, "render"), record("fp1", "box", 5, "old", "done")]
    )
    with gate() as stuck:

        def list_jobs(s, *, deadline):
            if failure == "raises":
                raise RuntimeError("sent.json is \x1b[31mdamaged")
            return stuck.wait(30)

        lines = snap(store, local=False, probe=lambda p: True, list_jobs=list_jobs)
    if failure == "stuck":
        assert section(lines, "sent jobs") == [
            "sent jobs: 1 unfinished",
            "  box-4 running 1m  render (last known)",
        ]
    else:
        assert section(lines, "sent jobs") == ["sent jobs: error: sent.json is \ufffd[31mdamaged"]


_ENTRY = {"name": "x", "fingerprint": "SHA256:x", "address": "10.0.0.1", "port": 7900, "proto": 1}
_NO_PIN = [{**_ENTRY, "fingerprint": None}, {**_ENTRY, "fingerprint": ""}]
_NO_PIN.append({k: v for k, v in _ENTRY.items() if k != "fingerprint"})


@pytest.mark.parametrize(
    "content",
    [
        "{nope",
        *(json.dumps({"peers": [e]}) for e in _NO_PIN),
        json.dumps({"peers": [{**_ENTRY, "port": True}]}),
    ],
)
@pytest.mark.parametrize("local", [True, False])
def test_a_damaged_peers_file_errors_only_its_section_and_sent_jobs_still_show(local, content):
    # catches: one damaged peers.json hiding the sent jobs too (AC8); an entry without a pin shown as a peer
    store = new_store()
    write_mesh(store, [], [record("fp1", "box", 4, "render")])
    (Path(store.home) / "mesh" / "peers.json").write_text(content)
    lines = snap(store, local=local, probe=_never, list_jobs=lambda s, *, deadline: [_row("box", 4, "ok")])
    assert section(lines, "mesh peers")[0].startswith("mesh peers: error: ")
    assert section(lines, "sent jobs")[0] == "sent jobs: 1 unfinished"


def test_the_real_probe_and_list_jobs_run_when_nothing_is_faked():
    # catches: wiring that only works with fakes (a wrong tlsctx.probe or jobclient.list_jobs call)
    store = new_store()
    me = identity.load_or_create(store)
    assert me is not None
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    Peers(store).add(Peer(name="gone", fingerprint="ab" * 32, address="127.0.0.1", port=port, proto=1))
    t0 = time.monotonic()
    lines = snap(store, local=False, probe=None, list_jobs=None)
    assert time.monotonic() - t0 < 2.5
    assert section(lines, "mesh peers") == ["mesh peers: 1 paired, 0 online", "  gone  not answering"]
    assert section(lines, "sent jobs") == ["sent jobs: none"]


def test_local_never_touches_the_network_and_shows_last_known_state():
    # catches: --local still probing peers or asking for jobs (AC7)
    store = new_store()
    write_mesh(store, [("box", "fp1")], [record("fp1", "box", 4, "render")])
    lines = snap(store, local=True, probe=_never, list_jobs=_never)
    assert section(lines, "mesh peers") == ["mesh peers: 1 paired, not checked", "  box  not checked"]
    assert "(last known)" in section(lines, "sent jobs")[1]


def test_no_mesh_folder_stays_untouched_even_with_the_network_on():
    # catches: Peers/Sent constructors creating <home>/mesh (NFR2)
    store = new_store()
    before = tree(store.home)
    lines = snap(store, local=False, probe=_never, list_jobs=_never)
    assert tree(store.home) == before
    assert section(lines, "mesh peers") == ["mesh peers: none"] and section(lines, "sent jobs") == [
        "sent jobs: none"
    ]


@pytest.mark.parametrize("local", [True, False])
def test_untrusted_peer_and_label_text_is_shown_sanitized(local):
    # catches: an escape sequence from a peer name or job label reaching the terminal (AC11)
    store = new_store()
    write_mesh(store, [("ev\x1b[31mil", "fp1")], [record("fp1", "ev\x1b[31mil", 1, "la\x1b]0;x\x07bel")])
    lines = snap(
        store,
        local=local,
        probe=lambda p: True,
        list_jobs=lambda s, *, deadline: [_row("ev\x1b[31mil", 1, "ok")],
    )
    text = "\n".join(lines)
    assert "ev\ufffd[31mil" in section(lines, "mesh peers")[1]
    assert "\x1b" not in text and "\x07" not in text
