"""Shared data for the weights tests: a tiny plugin with [weights] and its lock."""

import hashlib

REPO = "acme/model"
REV = "a" * 40
BIG = b"big-weights" * 10  # LFS-style: sha256
SMALL = b'{"a": 1}\n'  # non-LFS: git blob sha1
DEEP = b"deep-weights"  # a nested path
UNET = b"unet-bytes"  # a [weights].files entry

PLUGIN_TOML = """\
id = "dev.dock.sample"
version = "1.0.0"
api_version = "2"
description = "x"

[run]
container = { cmd = "python3", args = ["/plugin/main.py"] }

[capabilities]
env = ["DOCK_X_CACHE"]

[[commands]]
name = "go"
"""

WEIGHTS_TOML = f"""
[weights]
hf = [{{ repo = "{REPO}", revision = "{REV}", include = ["*.safetensors", "*.json", "onnx/*"] }}]
roots = {{ cache = {{ env = "DOCK_X_CACHE", default = "~/.cache/dock/x" }} }}
files = [{{ root = "cache", path = "m/unet.bin", sha256 = "{hashlib.sha256(UNET).hexdigest()}", size = {len(UNET)} }}]
"""


def git_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def lock_data() -> dict:
    def sha(b: bytes) -> str:
        return hashlib.sha256(b).hexdigest()

    entries = [
        {"kind": "file", "root": "cache", "path": "m/unet.bin", "size": len(UNET), "sha256": sha(UNET)},
        {
            "kind": "hf",
            "repo": REPO,
            "revision": REV,
            "path": "config.json",
            "size": len(SMALL),
            "git_sha1": git_sha1(SMALL),
        },
        {
            "kind": "hf",
            "repo": REPO,
            "revision": REV,
            "path": "model.safetensors",
            "size": len(BIG),
            "sha256": sha(BIG),
        },
        {
            "kind": "hf",
            "repo": REPO,
            "revision": REV,
            "path": "onnx/sub/deep.bin",
            "size": len(DEEP),
            "sha256": sha(DEEP),
        },
    ]
    return {"version": 1, "entries": entries}


CONTENT = {"config.json": SMALL, "model.safetensors": BIG, "onnx/sub/deep.bin": DEEP, "m/unet.bin": UNET}


def xet_link(target, hub):
    """Make `target` (a repo blob, or any file) a symlink into the shared `<hub>/blobs/xx/<name>`, as a new HF cache
    does for large files; returns the shared file."""
    from pathlib import Path

    target = Path(target)
    shared = Path(hub) / "blobs" / target.name[:2] / target.name
    shared.parent.mkdir(parents=True, exist_ok=True)
    target.replace(shared)
    target.symlink_to(shared)
    return shared
