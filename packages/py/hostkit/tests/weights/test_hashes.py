"""Hashes, and the verified writer's failure paths."""

import hashlib
import os
import time

import pytest
from weightdata import BIG, SMALL, UNET
from hostkit import weights


def test_hash_vectors(tmp_path):
    p = tmp_path / "f"
    p.write_bytes(b"hello\n")
    assert weights.git_blob_sha1(p) == "ce013625030ba8dba906f756967f9e9ca394464a"
    p.write_bytes(b"")
    assert weights.sha256_file(p) == hashlib.sha256(b"").hexdigest()


def test_small_file_checked_by_git_sha1_large_by_sha256(manifest, hub):
    by_path = {e.path: e for e in manifest.weights.lock}
    assert by_path["config.json"].git_sha1 and not by_path["config.json"].sha256
    weights.write_verified(by_path["config.json"], [SMALL], manifest.weights, hub)
    weights.write_verified(by_path["model.safetensors"], [BIG[:5], BIG[5:]], manifest.weights, hub)
    blobs = hub / "models--acme--model" / "blobs"
    assert (blobs / by_path["config.json"].git_sha1).read_bytes() == SMALL
    assert (blobs / hashlib.sha256(BIG).hexdigest()).read_bytes() == BIG


def nothing_left(hub):
    return [p for p in hub.rglob("*") if p.is_file() or p.is_symlink()] == []


def _cut():
    yield BIG[:10]
    raise KeyboardInterrupt


def _drop():
    yield BIG[:10]
    raise ConnectionError("reset")


@pytest.mark.parametrize(
    ("src", "exc", "match"),
    [
        ([bytes([BIG[0] ^ 1]) + BIG[1:]], weights.WeightError, "hash mismatch"),
        ([BIG[:-1]], weights.WeightError, "size mismatch, got"),
        ([BIG, b"x"], weights.WeightError, "size mismatch, more than"),
        (_cut(), KeyboardInterrupt, None),
        (_drop(), ConnectionError, "reset"),
    ],
    ids=["flipped", "short", "overrun", "interrupt", "connection"],
)
def test_failed_write_leaves_no_part_or_final_file(manifest, hub, src, exc, match):
    entry = next(e for e in manifest.weights.lock if e.path == "model.safetensors")
    with pytest.raises(exc, match=match):
        weights.write_verified(entry, src, manifest.weights, hub)
    assert nothing_left(hub)


def test_small_file_with_wrong_git_sha1_is_rejected(manifest, hub):
    entry = next(e for e in manifest.weights.lock if e.path == "config.json")
    with pytest.raises(weights.WeightError, match="hash mismatch"):
        weights.write_verified(entry, [b"x" * len(SMALL)], manifest.weights, hub)
    assert nothing_left(hub)


def test_failed_write_closes_the_source_iterator(manifest, hub):
    entry = next(e for e in manifest.weights.lock if e.path == "model.safetensors")
    closed = []

    def src():
        try:
            yield BIG[:-1]
            yield b"more than the lock says"
        finally:
            closed.append(True)

    with pytest.raises(weights.WeightError):
        weights.write_verified(entry, src(), manifest.weights, hub)
    assert closed == [True]


def test_write_fsyncs_before_the_rename(manifest, hub, monkeypatch):
    entry = next(e for e in manifest.weights.lock if e.path == "model.safetensors")
    calls = []
    monkeypatch.setattr(weights.os, "fsync", lambda fd: calls.append(fd))
    weights.write_verified(entry, [BIG], manifest.weights, hub)
    assert len(calls) == 1


def test_stale_part_files_are_swept_fresh_ones_kept(manifest, hub):
    entry = next(e for e in manifest.weights.lock if e.path == "model.safetensors")
    blobs = weights.blob_path(entry, hub).parent
    blobs.mkdir(parents=True)
    old, fresh = blobs / ".x.1.aa.part", blobs / ".y.2.bb.part"
    old.write_bytes(b"1")
    fresh.write_bytes(b"2")
    two_hours_ago = time.time() - 7200
    os.utime(old, (two_hours_ago, two_hours_ago))
    weights.write_verified(entry, [BIG], manifest.weights, hub)
    assert not old.exists() and fresh.exists()


def test_file_root_cannot_escape_through_a_symlinked_folder(manifest, home, hub, tmp_path):
    entry = next(e for e in manifest.weights.lock if e.kind == "file")
    outside = tmp_path / "outside"
    outside.mkdir()
    base = home / ".cache/dock/x"
    base.mkdir(parents=True)
    (base / "m").symlink_to(outside)
    with pytest.raises(weights.WeightError, match="outside"):
        weights.write_verified(entry, [UNET], manifest.weights, hub)
    assert list(outside.iterdir()) == []
