"""Helpers for the `dock clean` tests: a real store on a temp home with a fake container runtime, plugins with a
weights lock, a synthetic Hugging Face cache laid out like huggingface_hub writes it, a fake runtime runner and a
byte-level tree snapshot. Nothing here touches the real ~/.cache/huggingface, ~/.dock or docker."""

import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from hostkit.store import Store
from src.commands import clean

C1, C2, C3 = "1" * 40, "2" * 40, "3" * 40
SHARED, ONLY2 = b"shared weights " * 10, b"only in r2 " * 7  # 150 and 77 bytes


def clean_store(tmp_path: Path, runtime: str | None = None) -> Store:
    """A store on tmp_path/home whose config names a fake runtime executable (or `runtime` as given)."""
    if runtime is None:
        fake = tmp_path / "bin" / "docker"
        fake.parent.mkdir(parents=True, exist_ok=True)
        fake.write_text("#!/bin/sh\nexit 3\n")
        fake.chmod(0o755)
        runtime = str(fake)
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.toml").write_text(f'[container]\nruntime = "{runtime}"\n')
    return Store(home)


def clean_plugin(
    store: Store, tmp_path: Path, pid: str, pins: dict[str, str] | None = None, version: str = "1.0.0"
):
    """Install (by index entry) a plugin whose weights lock pins repo -> revision."""
    root = tmp_path / "src" / pid
    root.mkdir(parents=True, exist_ok=True)
    toml = (
        f'id = "{pid}"\nversion = "{version}"\napi_version = "2"\ndescription = "x"\n\n'
        '[run]\ncontainer = { cmd = "true" }\n\n[[commands]]\nname = "go"\n'
    )
    entries = []
    if pins:
        hf = ", ".join(f'{{ repo = "{r}", revision = "{v}" }}' for r, v in pins.items())
        toml += f"\n[weights]\nhf = [{hf}]\n"
        for r, v in pins.items():
            entries.append(
                {
                    "kind": "hf",
                    "repo": r,
                    "revision": v,
                    "path": "w.bin",
                    "size": len(SHARED),
                    "sha256": hashlib.sha256(SHARED).hexdigest(),
                }
            )
        (root / "weights.lock.json").write_text(json.dumps({"version": 1, "entries": entries}))
    (root / "plugin.toml").write_text(toml)
    (root / "Dockerfile").write_text("FROM scratch\n")
    clean_index(
        store, pid, {"version": version, "path": str(root), "description": "x", "commands": {"go": ""}}
    )
    return root


def clean_index(store: Store, pid: str, entry: dict) -> None:
    idx = store.index()
    idx[pid] = entry
    store.index_path.write_text(json.dumps(idx))


def clean_repo_dir(hub: Path, repo: str) -> Path:
    return hub / ("models--" + repo.replace("/", "--"))


def clean_blob(hub: Path, repo: str, content: bytes) -> Path:
    return clean_repo_dir(hub, repo) / "blobs" / hashlib.sha256(content).hexdigest()


def clean_hf_repo(
    hub: Path, repo: str, revisions: dict[str, dict[str, bytes]], refs: dict[str, str] | None = None
):
    """blobs/<sha256> + relative snapshot links (../../blobs/<sha>, one more ../ per nested folder), as HF does."""
    root = clean_repo_dir(hub, repo)
    (root / "blobs").mkdir(parents=True, exist_ok=True)
    for rev, files in revisions.items():
        for rel, content in files.items():
            blob = clean_blob(hub, repo, content)
            if not blob.exists():
                blob.write_bytes(content)
            link = root / "snapshots" / rev / rel
            link.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(os.path.relpath(blob, link.parent), link)
    for name, rev in (refs or {}).items():
        (root / "refs").mkdir(exist_ok=True)
        (root / "refs" / name).write_text(rev)
    return root


def clean_a(hub: Path) -> Path:
    """org/a: C1 (pinned by dev.t.w) and C2 (not pinned) share SHARED; C2 also has ONLY2; refs/main names C2."""
    return clean_hf_repo(
        hub, "org/a", {C1: {"w.bin": SHARED}, C2: {"w.bin": SHARED, "sub/x.bin": ONLY2}}, refs={"main": C2}
    )


def clean_record(hub: Path, home: Path, pinned: dict[str, set[str]], seen: dict[str, set[str]] | None = None):
    """Write a dock home's pins record beside the hub, as that home would (seen defaults to pinned)."""
    from hostkit import hubpins

    hubpins.write(hub, home, seen if seen is not None else pinned)
    if seen is not None:
        rec = hubpins.read(hubpins.record_path(hub, home))
        hubpins._save(hub, hubpins.Record(rec.home, pinned, rec.seen))


def live_entry() -> dict:
    """A servers.json entry for this very process, with its real start time, as server.py records a server."""
    from hostkit.pidstart import fingerprint

    pid = os.getpid()
    return {"pid": pid, "pgid": os.getpgid(0), "port": 1, "started": 0.0, "lstart": fingerprint(pid)}


class FakeRuntime:
    """The `run=` seam: records every argv; `images` answers `image ls`; `image inspect` answers "<id> <size> <home
    label>" from `ids` (default: one id per ref), `sizes` and `home` (the label every image carries; None: no label)
    or `labels` (ref -> label, or a list of labels answered in turn, the last one repeating); `rm` maps a ref to
    (code, output) for `image rm` (default success)."""

    def __init__(
        self,
        images: list[str] | None = None,
        sizes: dict[str, str] | None = None,
        rm: dict[str, tuple[int, str]] | None = None,
        fail: BaseException | None = None,
        home: Path | str | None = None,
        labels: dict[str, str | list[str]] | None = None,
        ids: dict[str, str] | None = None,
    ):
        self.images, self.sizes, self.rm, self.fail = images or [], sizes or {}, rm or {}, fail
        self.home = "" if home is None else str(Path(home).resolve())
        self.labels = dict(labels or {})
        self.ids = dict(ids or {})
        self.calls: list[list[str]] = []

    def _label(self, ref: str) -> str:
        label = self.labels.get(ref, self.home)
        if isinstance(label, list):
            return label.pop(0) if len(label) > 1 else label[0]
        return label

    def __call__(self, argv: list[str], timeout: float) -> tuple[int, str]:
        self.calls.append(list(argv))
        if self.fail is not None:
            raise self.fail
        args = argv[1:]
        if args[:2] == ["image", "ls"]:
            return 0, "".join(f"{i}\n" for i in self.images)
        if args[:2] == ["image", "inspect"]:
            ref = args[-1]
            image_id = self.ids.get(ref, "sha256:" + hashlib.sha256(ref.encode()).hexdigest())
            return 0, f"{image_id} {self.sizes.get(ref, '1000')} {self._label(ref)}\n"
        if args[:2] == ["image", "rm"]:
            return self.rm.get(args[-1], (0, f"Untagged: {args[-1]}\n"))
        return 1, "unexpected call\n"


def no_ask(question: str):
    raise AssertionError(f"asked unexpectedly: {question!r}")


def run_clean(store: Store, hub: Path, args=(), **over) -> tuple[int, list[str]]:
    """cmd_clean with safe seams: tmp hub, fake runtime, no live servers, no gateway, a terminal that must not be
    asked; returns (exit code, printed lines)."""
    lines: list[str] = []
    seams = {
        "hub": hub,
        "run": FakeRuntime(),
        "live_servers": lambda store: {},
        "gateway_shares_weights": lambda store: False,
        "interactive": True,
        "ask": no_ask,
        "out": lines.append,
    } | over
    code = clean.cmd_clean(store, list(args), **seams)
    return code, [ln for chunk in lines for ln in str(chunk).splitlines()]


def clean_tree(*roots: Path) -> dict[str, tuple]:
    """Every entry under the roots (links not followed): path -> ("dir", mode) | ("link", target) | ("file", bytes,
    mode)."""
    out: dict[str, tuple] = {}
    for root in roots:
        if not os.path.lexists(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            for name in dirnames + filenames:
                p = Path(dirpath) / name
                if p.is_symlink():
                    out[str(p)] = ("link", os.readlink(p))
                elif p.is_dir():
                    out[str(p)] = ("dir", p.stat().st_mode)
                else:
                    out[str(p)] = ("file", p.read_bytes(), p.stat().st_mode)
    return out
