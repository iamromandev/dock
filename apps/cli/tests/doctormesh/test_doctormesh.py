"""dock doctor's mesh checks: identity, gateway, peers, and that none of them writes anything."""

import contextlib
import datetime
import io
import os
import shlex
import socket
import time
from pathlib import Path

import pytest
from hostkit.mesh import identity
from meshkit import Blocker, find, mesh, mesh_store, peer, report, running, seams, tree
from src.commands import doctor


@pytest.fixture
def blockers():
    made = []
    yield made
    for b in made:
        b.release()


def _expiry(store):
    return identity.cert_expiry(identity.read_only(store))


def _at(store, days):
    """A `now` seam that is `days` before the certificate runs out."""
    when = _expiry(store) - datetime.timedelta(days=days)
    return lambda: when


def test_no_mesh_folder_prints_one_ok_line(tmp_path):
    # catches: mesh checks run (and fail) on a machine that never used the mesh (AC10)
    store = mesh_store(tmp_path)
    for f in (Path(store.home) / "mesh").glob("*"):
        f.unlink()
    os.rmdir(Path(store.home) / "mesh")
    got = mesh(report(store))
    assert [(c.level, c.subject, c.detail) for c in got] == [("ok", "mesh", "not set up")]
    assert not (Path(store.home) / "mesh").exists()


@pytest.mark.parametrize(
    ("days", "level", "text"),
    [(10, "warn", "10"), (-1, "fail", "expired"), (400, "ok", "valid until"), (30, "ok", "valid until")],
)
def test_certificate_expiry_levels(tmp_path, days, level, text):
    # catches: a wrong threshold or direction for the expiry (AC10)
    store = mesh_store(tmp_path)
    got = find(mesh(report(store, now=_at(store, days))), "identity")[0]
    assert got.level == level and text in got.detail
    if level == "ok":
        assert _expiry(store).strftime("%Y-%m-%d") in got.detail
    if level != "ok":
        assert got.fix


def test_mismatched_key_and_cert_fail_and_peers_are_not_probed(tmp_path):
    # catches: a mismatched pair passes, or peers are probed with an unusable identity (AC10)
    store = mesh_store(tmp_path, peers=[("beta",)])
    other = mesh_store(tmp_path / "x", name="gamma")
    (Path(store.home) / "mesh" / "cert.pem").write_bytes(
        (Path(other.home) / "mesh" / "cert.pem").read_bytes()
    )
    called = []
    got = mesh(report(store, probe=lambda *a: called.append(a) or True))
    ident = find(got, "identity")[0]
    assert ident.level == "fail" and "does not belong to its key" in ident.detail
    assert "delete" in ident.fix and "pair again" in ident.fix
    beta = find(got, "beta")[0]
    assert beta.level == "warn" and "not checked: no usable identity" in beta.detail
    assert called == []


@pytest.mark.parametrize(
    ("share", "gateway", "levels"),
    [
        ({"jobs": True}, None, ["warn"]),
        ({"weights": True}, None, ["warn"]),
        ({"jobs": True}, running(7001), ["ok"]),
        ({"jobs": False}, None, []),
        (None, None, []),
    ],
)
def test_gateway_is_needed_only_while_jobs_or_weights_are_shared(tmp_path, share, gateway, levels):
    # catches: a missing gateway warned about when nothing is shared, or not warned about when jobs are (AC11)
    store = mesh_store(tmp_path, share=share)
    got = find(mesh(report(store, peek=gateway or (lambda s: None))), "gateway")
    assert [c.level for c in got] == levels
    if levels == ["warn"]:
        assert "dock mesh serve" in got[0].fix and "--background" in got[0].fix
    if levels == ["ok"]:
        assert "7001" in got[0].detail


def test_peers_none_paired_and_damaged_file(tmp_path):
    # catches: no peers reads as a problem, or a damaged peers.json takes the report down
    store = mesh_store(tmp_path)
    assert find(mesh(report(store)), "peers")[0].detail == "none paired"
    (Path(store.home) / "mesh" / "peers.json").write_text("{nope")
    got = find(mesh(report(store)), "peers")[0]
    assert got.level == "fail" and "damaged" in got.detail


def test_two_peers_one_answers_one_never_and_mesh_finishes_in_time(tmp_path, blockers):
    # catches: peers probed one after another, or a silent peer holding the report past 2.5 s (AC11, AC15)
    store = mesh_store(tmp_path, peers=[("up", "10.0.0.1", 7000), ("down", "10.0.0.2", 7001)])
    b = Blocker()
    blockers.append(b)
    t0 = time.monotonic()
    got = mesh(report(store, probe=lambda me, addr, port, fp, t: True if addr == "10.0.0.1" else b()))
    assert time.monotonic() - t0 < 2.8
    assert find(got, "up")[0].level == "ok"
    down = find(got, "down")[0]
    assert down.level == "warn" and down.detail == "no answer within 2 s (10.0.0.2:7001)"
    assert "start 'dock mesh serve' on down" in down.fix and "dock mesh forget down" in down.fix


def test_a_peer_name_is_shell_quoted_in_the_fix(tmp_path):
    # catches: a name with a space or quote splitting the pasted `dock mesh forget` command
    store = mesh_store(tmp_path, peers=[peer("my box's")])
    got = find(mesh(report(store, probe=lambda *a: False)), "my box's")[0]
    assert "dock mesh forget " + shlex.quote("my box's") in got.fix


@pytest.mark.parametrize("gone", ["key.pem", "cert.pem"])
def test_only_one_of_key_and_cert_fails_with_the_pair_again_fix(tmp_path, gone):
    # catches: a half-made identity passing or crashing the report
    store = mesh_store(tmp_path)
    (Path(store.home) / "mesh" / gone).unlink()
    got = find(mesh(report(store)), "identity")[0]
    assert got.level == "fail" and "delete" in got.fix and "pair again" in got.fix


def test_damaged_share_file_warns_about_the_gateway(tmp_path):
    # catches: a damaged share.json taking the report down or passing silently
    store = mesh_store(tmp_path)
    (Path(store.home) / "mesh" / "share.json").write_text("{nope")
    got = find(mesh(report(store)), "gateway")[0]
    assert got.level == "warn" and "share.json" in got.fix


@pytest.mark.parametrize("pin", [None, ""])
def test_a_peer_without_a_fingerprint_is_never_probed(tmp_path, pin):
    # catches: expected=None reaching tlsctx.probe, which then pins nothing and trusts any TLS server
    store = mesh_store(tmp_path, peers=[{**peer("beta"), "fingerprint": pin}])
    called = []
    got = mesh(report(store, probe=lambda *a: called.append(a) or True))
    assert called == [] and find(got, "peers")[0].level == "fail"
    (Path(store.home) / "mesh" / "peers.json").write_text(
        '{"peers": [{"name": "beta", "address": "127.0.0.1", "port": 7000, "proto": 1}]}'
    )
    got = mesh(report(store, probe=lambda *a: called.append(a) or True))
    assert called == [] and find(got, "peers")[0].level == "fail"


def test_a_peer_probe_gets_the_identity_and_the_pinned_fingerprint(tmp_path):
    # catches: the probe called with the wrong pin or timeout
    store = mesh_store(tmp_path, peers=[("beta", "10.0.0.9", 7123, "SHA256:pinned")])
    seen = []
    report(store, probe=lambda *a: seen.append(a) or True)
    me, addr, port, fp, timeout = seen[0]
    assert me.fingerprint == identity.read_only(store).fingerprint
    assert (addr, port, fp, timeout) == ("10.0.0.9", 7123, "SHA256:pinned", doctor.PEER_SECONDS)


def test_hostile_peer_name_is_sanitized(tmp_path):
    # catches: an escape sequence in a peer name reaching the terminal (AC14)
    store = mesh_store(tmp_path, peers=[peer("evil\x1b[31mred\x07", "10.0.0.3")])
    out = "\n".join(doctor.render(report(store, probe=lambda *a: False)))
    assert "\x1b" not in out and "\x07" not in out and "evil" in out


def test_real_probe_of_a_closed_port_warns_within_2_5_seconds(tmp_path):
    # catches: the real tlsctx.probe wired wrongly (arguments, identity) or an unbounded wait (AC11)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    store = mesh_store(tmp_path, peers=[("ghost", "127.0.0.1", port)])
    t0 = time.monotonic()
    got = find(mesh(report(store)), "ghost")[0]
    assert time.monotonic() - t0 < 2.5
    assert got.level == "warn" and got.detail == f"not answering (127.0.0.1:{port})"


def test_hung_daemon_llm_and_silent_peers_return_within_10_seconds(tmp_path, blockers, monkeypatch):
    # catches: a peer probe awaited without the shared deadline (AC15)
    for name in ("DAEMON_SECONDS", "LLM_SECONDS", "PEER_SECONDS"):
        monkeypatch.setattr(doctor, name, 0.3)
    monkeypatch.setattr(doctor, "SLACK", 0.1)
    monkeypatch.setattr(doctor, "OVERALL_SECONDS", 1.0)
    b = Blocker()
    blockers.append(b)
    store = mesh_store(tmp_path, peers=[("a",), ("b",)])
    t0 = time.monotonic()
    got = mesh(report(store, run=b, http_get=b, probe=lambda *a: b()))
    assert time.monotonic() - t0 < 10
    assert [find(got, n)[0].level for n in "ab"] == ["warn", "warn"]


def test_doctor_changes_nothing_in_a_populated_mesh_folder(tmp_path):
    # catches: a check that chmods the folder, takes a lock, or unlinks dead gateway state (AC12)
    store = mesh_store(tmp_path, peers=[("beta", "127.0.0.1", 9)], share={"jobs": True})
    folder = Path(store.home) / "mesh"
    (folder / "key.pem").chmod(0o640)
    (folder / "serve.json").write_text(
        '{"pid": 4194999, "lstart": "gone", "port": 7000, "servers": [], "started": 1.0}'
    )
    before = tree(store.home)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = doctor.cmd_doctor(store, [], **seams(probe=lambda *a: True))
    assert tree(store.home) == before and (folder / "serve.json").exists()
    assert "gateway" in out.getvalue() and code in (0, 1)
