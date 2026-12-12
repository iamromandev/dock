"""Synthetic Hugging Face caches laid out like huggingface_hub writes them: blobs/<sha256> holds the bytes and
snapshots/<rev>/<path> is a relative link to it (../../blobs/<sha>, one more ../ per nested folder); refs/<name>
holds a revision."""

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

from hostkit.manifest import LockEntry, WeightsSpec

R1, R2, R3 = "1" * 40, "2" * 40, "3" * 40


def hub_repo_dir(hub: Path, repo: str) -> Path:
    return hub / ("models--" + repo.replace("/", "--"))


def hub_blob(hub: Path, repo: str, content: bytes) -> Path:
    return hub_repo_dir(hub, repo) / "blobs" / hashlib.sha256(content).hexdigest()


def make_repo(
    hub: Path, repo: str, revisions: dict[str, dict[str, bytes]], refs: dict[str, str] | None = None
) -> Path:
    """Write every revision's files as blobs + relative snapshot links; same bytes share one blob."""
    root = hub_repo_dir(hub, repo)
    (root / "blobs").mkdir(parents=True, exist_ok=True)
    for rev, files in revisions.items():
        for rel, content in files.items():
            blob = hub_blob(hub, repo, content)
            if not blob.exists():
                blob.write_bytes(content)
            link = root / "snapshots" / rev / rel
            link.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.path.relpath(blob, link.parent), link)
    for name, rev in (refs or {}).items():
        ref = root / "refs" / name
        ref.parent.mkdir(parents=True, exist_ok=True)
        ref.write_text(rev)
    return root


def hub_tree(root: Path) -> dict[str, tuple]:
    """Every entry under root (links not followed): relpath -> ("dir",) | ("link", target) | ("file", bytes, mode)."""
    out: dict[str, tuple] = {}
    if not root.exists():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            rel = str(p.relative_to(root))
            if p.is_symlink():
                out[rel] = ("link", os.readlink(p))
            elif p.is_dir():
                out[rel] = ("dir",)
            else:
                out[rel] = ("file", p.read_bytes(), p.stat().st_mode)
    return out


def hub_manifest(pid: str, pins: dict[str, str], files: tuple[str, ...] = ()) -> SimpleNamespace:
    """A stand-in manifest whose weights lock pins repo -> revision (plus `file` entries that must be ignored)."""
    lock = tuple(LockEntry("hf", repo, rev, "w.bin", 1, sha256="0" * 64) for repo, rev in pins.items())
    lock += tuple(LockEntry("file", root, None, "x.bin", 1, sha256="0" * 64) for root in files)
    return SimpleNamespace(id=pid, weights=WeightsSpec((), (), (), lock))
