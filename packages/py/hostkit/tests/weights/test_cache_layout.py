"""Where files land, what counts as present, and that huggingface_hub reads what write_verified wrote."""

import os
from pathlib import Path

import pytest
from weightdata import CONTENT, REPO, REV, xet_link
from hostkit import weights
from hostkit.store import Store


def fill(manifest, hub, skip=()):
    spec = manifest.weights
    for e in spec.lock:
        if e.path not in skip:
            weights.write_verified(e, [CONTENT[e.path]], spec, hub)


def test_nested_hf_path_is_a_correct_relative_symlink(manifest, hub):
    fill(manifest, hub)
    entry = next(e for e in manifest.weights.lock if e.path == "onnx/sub/deep.bin")
    link = weights.final_path(manifest.weights, entry, hub)
    assert link.is_symlink() and not os.path.isabs(os.readlink(link))
    assert link.read_bytes() == CONTENT["onnx/sub/deep.bin"]
    assert link.resolve() == weights.blob_path(entry, hub).resolve()


def test_file_root_uses_env_then_default(manifest, hub, home, monkeypatch, tmp_path):
    entry = next(e for e in manifest.weights.lock if e.kind == "file")
    assert weights.final_path(manifest.weights, entry, hub) == home / ".cache/dock/x/m/unet.bin"
    monkeypatch.setenv("DOCK_X_CACHE", str(home / "elsewhere"))
    assert weights.final_path(manifest.weights, entry, hub) == home / "elsewhere/m/unet.bin"
    monkeypatch.setenv("DOCK_X_CACHE", str(tmp_path / "outside-home"))
    with pytest.raises(weights.WeightError, match="home"):
        weights.final_path(manifest.weights, entry, hub)


def test_missing_lists_absent_and_wrong_size(manifest, hub, home):
    assert weights.missing(manifest.weights, hub) == [0, 1, 2, 3]
    fill(manifest, hub)
    assert weights.missing(manifest.weights, hub) == []
    weights.final_path(manifest.weights, manifest.weights.lock[0], hub).write_bytes(b"short")
    assert weights.missing(manifest.weights, hub) == [0]


def test_local_have_needs_verified_hash_and_allowed_root(manifest, hub, home, tmp_path):
    fill(manifest, hub)
    verified = weights.Verified(Store(tmp_path / "dockhome"))
    assert weights.local_have(manifest.weights, hub, verified) == [0, 1, 2, 3]
    # a snapshot link pointing outside the repo's blobs dir is not had, even with the right bytes
    entry = manifest.weights.lock[2]
    link = weights.final_path(manifest.weights, entry, hub)
    outside = tmp_path / "outside.bin"
    outside.write_bytes(CONTENT["model.safetensors"])
    link.unlink()
    link.symlink_to(outside)
    assert weights.local_have(manifest.weights, hub, verified) == [0, 1, 3]


def test_xet_links_into_hub_blobs_are_had_for_hf_entries_only(manifest, hub, home, tmp_path):
    # bug: large files of a new HF cache (repo blob -> <hub>/blobs/xx/<hash>) never count as present, or the extra
    # root also admits a `file` entry or a link that leaves the hub
    fill(manifest, hub)
    spec, verified = manifest.weights, weights.Verified(Store(tmp_path / "dockhome"))
    xet_link(weights.blob_path(spec.lock[2], hub), hub)
    assert weights.local_have(spec, hub, verified) == [0, 1, 2, 3]
    assert weights.cached_have(spec, hub, verified) == [0, 1, 2, 3]
    escaped = tmp_path / "outside.bin"
    escaped.write_bytes(CONTENT["model.safetensors"])
    blob = weights.blob_path(spec.lock[2], hub)
    blob.unlink()
    blob.symlink_to(escaped)  # a blob link leaving the hub
    assert weights.local_have(spec, hub, verified) == [0, 1, 3]
    assert weights.cached_have(spec, hub, verified) == [0, 1, 3]
    unet = weights.final_path(spec, spec.lock[0], hub)  # a `file` entry linked into hub/blobs
    shared = xet_link(unet, hub)
    assert unet.resolve() == shared.resolve()
    assert weights.local_have(spec, hub, verified) == [1, 3]
    assert weights.cached_have(spec, hub, verified) == [1, 3]


def test_verified_memo_rehashes_only_when_file_changes(manifest, hub, home, tmp_path, monkeypatch):
    fill(manifest, hub)
    store = Store(tmp_path / "dockhome")
    entry = manifest.weights.lock[0]
    path = weights.final_path(manifest.weights, entry, hub)
    assert weights.Verified(store).check(path, entry)
    memo = store.home / "mesh" / "weights-verified.json"
    assert oct(memo.stat().st_mode & 0o777) == "0o600"
    real, calls = weights.file_hash, []
    monkeypatch.setattr(weights, "file_hash", lambda p, e: calls.append(p) or real(p, e))
    assert weights.Verified(store).check(path, entry)
    assert calls == []  # unchanged file: answered from the memo
    path.write_bytes(b"x" * entry.size)  # same size, new bytes and mtime
    os.utime(path, ns=(1, 2))
    assert not weights.Verified(store).check(path, entry)
    assert len(calls) == 1


def test_size_mismatch_is_not_hashed(manifest, hub, home, tmp_path, monkeypatch):
    fill(manifest, hub)
    entry = manifest.weights.lock[0]
    path = weights.final_path(manifest.weights, entry, hub)
    path.write_bytes(b"short")
    monkeypatch.setattr(weights, "file_hash", lambda p, e: pytest.fail("hashed"))
    assert weights.Verified(Store(tmp_path / "dockhome")).hash_of(path, entry) is None


@pytest.mark.parametrize(
    "memo",
    ["not json", "[]", '{"/a": "x"}', '{"/a": [1, 2]}', '{"/a": [1, 2, 3]}', '{"/a": [true, 2, "h"]}'],
)
def test_bad_memo_file_starts_empty(tmp_path, memo):
    store = Store(tmp_path / "dockhome")
    path = store.home / "mesh" / "weights-verified.json"
    path.parent.mkdir(parents=True)
    path.write_text(memo)
    assert weights.Verified(store).memo == {}


def test_prune_drops_memo_entries_not_declared_or_gone_and_saves(manifest, hub, home, tmp_path):
    # bug: the memo growing for ever with files nobody declares or that were deleted
    fill(manifest, hub)
    store = Store(tmp_path / "dockhome")
    verified = weights.Verified(store)
    assert weights.local_have(manifest.weights, hub, verified) == [0, 1, 2, 3]
    paths = [str(weights.final_path(manifest.weights, e, hub).resolve()) for e in manifest.weights.lock]
    verified.memo["/nowhere/else"] = [1, 2, "h"]
    keep = {paths[0], paths[1], paths[2]}  # paths[3] is no longer declared
    Path(paths[1]).unlink()  # kept, but gone
    verified.prune(keep)
    assert set(verified.memo) == {paths[0], paths[2]}
    assert set(weights.Verified(store).memo) == {paths[0], paths[2]}


@pytest.mark.parametrize("text", ["F", "g", "ff", "", 5, None, "f" * 5000, "0x"])
def test_from_bitmap_takes_only_lowercase_hex_of_the_exact_length(text):
    # bug: an uppercase, signed, prefixed or wrongly sized bitmap read as an offer
    with pytest.raises(ValueError):
        weights.from_bitmap(text, 4)
    assert weights.from_bitmap("a", 4) == {0, 2}


@pytest.mark.parametrize("value", ["relative/dir", "elsewhere", "HOME", "HOME/.."])
def test_root_env_must_be_absolute_strictly_inside_home(manifest, hub, home, monkeypatch, value):
    entry = next(e for e in manifest.weights.lock if e.kind == "file")
    monkeypatch.setenv("DOCK_X_CACHE", value.replace("HOME", str(home)))
    with pytest.raises(weights.WeightError, match="weights root"):
        weights.final_path(manifest.weights, entry, hub)


def test_huggingface_hub_reads_the_written_cache(manifest, hub):
    from huggingface_hub import snapshot_download

    fill(manifest, hub)
    refs = hub / "models--acme--model" / "refs" / "main"
    assert refs.read_text() == REV
    refs.write_text("other")
    fill(manifest, hub, skip=("m/unet.bin",))  # writing again must not overwrite refs/main
    assert refs.read_text() == "other"
    snap = Path(snapshot_download(REPO, revision=REV, local_files_only=True, cache_dir=hub))
    assert (snap / "onnx/sub/deep.bin").read_bytes() == CONTENT["onnx/sub/deep.bin"]
    assert (snap / "config.json").read_bytes() == CONTENT["config.json"]
