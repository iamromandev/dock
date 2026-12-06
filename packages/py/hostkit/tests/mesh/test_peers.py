"""The peer list: <home>/mesh/peers.json, private, atomic, no duplicate names or fingerprints."""

import os
import stat

import pytest
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.wire import MeshError


def peer(name="beta", fp="SHA256:aaa", **kw):
    return Peer(name=name, fingerprint=fp, address="10.0.0.2", port=7900, proto=1, added=1.0, **kw)


def test_added_peers_survive_a_new_instance(store):
    # bug: peers kept only in memory are lost between two dock commands
    Peers(store).add(peer())
    again = Peers(store)
    assert again.list() == [peer()]
    assert again.get("beta") == peer() and again.by_fingerprint("SHA256:aaa") == peer()
    assert again.get("nobody") is None and again.by_fingerprint("SHA256:zzz") is None


def test_the_file_is_private_and_left_without_temp_files(store):
    # bug: peers.json readable by others, or a half-written .tmp left behind
    Peers(store).add(peer())
    path = store.home / "mesh" / "peers.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
    assert sorted(p.name for p in path.parent.iterdir() if p.name != ".lock") == ["peers.json"]


def test_a_crash_while_writing_keeps_the_old_file(store, monkeypatch):
    # bug: writing in place leaves a truncated peers.json when the write fails
    peers = Peers(store)
    peers.add(peer())
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        peers.add(peer("gamma", "SHA256:bbb"))
    monkeypatch.undo()
    assert [p.name for p in Peers(store).list()] == ["beta"]


@pytest.mark.parametrize("other", [peer("beta", "SHA256:bbb"), peer("gamma", "SHA256:aaa")])
def test_a_duplicate_name_or_fingerprint_is_refused(store, other):
    # bug: two entries for one name make `forget` and routing ambiguous; one fingerprint twice is a re-pair
    peers = Peers(store)
    peers.add(peer())
    with pytest.raises(MeshError):
        peers.add(other)
    assert len(peers.list()) == 1


def test_remove_returns_the_peer_and_none_when_missing(store):
    # bug: forgetting an unknown peer must not raise or delete another
    peers = Peers(store)
    peers.add(peer())
    assert peers.remove("nobody") is None and len(peers.list()) == 1
    assert peers.remove("beta") == peer() and peers.list() == []


def test_a_damaged_file_is_an_error_not_an_empty_list(store):
    # bug: reading garbage as "no peers" lets the next add overwrite every pairing
    Peers(store)
    (store.home / "mesh" / "peers.json").write_text("{not json")
    with pytest.raises(MeshError):
        Peers(store).list()


def test_a_name_that_is_not_plain_is_refused(store):
    # bug: a control character in a name could forge lines in `dock mesh peers`
    with pytest.raises(MeshError):
        Peers(store).add(peer("a\nb"))
    with pytest.raises(MeshError):
        Peers(store).add(peer(""))
    assert Peers(store).list() == []


def test_the_refusal_of_a_name_does_not_echo_control_characters(store):
    # bug: a remote name with an escape sequence reaches the terminal inside the error line
    with pytest.raises(MeshError) as caught:
        Peers(store).add(peer("a\x1b[2Jb"))
    assert "\x1b" not in str(caught.value)
