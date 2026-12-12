"""Plugin model weights on disk: hashes, where each locked file lives, which are present, and the
verified atomic writer. No mesh imports. `python -m hostkit.weights lock <plugin dir>` writes weights.lock.json."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import secrets
import sys
import threading
import time
import tomllib
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path

from hostkit.manifest import (
    LOCK_NAME,
    LockEntry,
    ManifestError,
    WeightsSpec,
    _env_names,
    _parse_lock,
    _weights_table,
)

# The cache servers started by dock read (they never get HF_HOME). DOCK_HF_HUB is for tests only, read once at
# import: it moves dock's view of the hub (and the dock-pins records beside it) to a temp folder, so no test, in
# process or in a dock subprocess, writes under the real ~/.cache/huggingface. Unset, the path is unchanged.
HUB = Path(os.environ.get("DOCK_HF_HUB") or Path.home() / ".cache/huggingface/hub")
CHUNK = 1 << 20
MAX_SHARED_FILES = (
    12000  # a lock with more entries cannot be offered: its wlist bitmap would not fit one reply
)
_HEX = re.compile(r"[0-9a-f]+")


class WeightError(Exception):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def git_blob_sha1(path: Path) -> str:
    h = hashlib.sha1(b"blob %d\0" % os.stat(path).st_size, usedforsecurity=False)
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def file_hash(path: Path, entry: LockEntry) -> str:
    return sha256_file(path) if entry.sha256 else git_blob_sha1(path)


def expected_hash(entry: LockEntry) -> str:
    return entry.sha256 or entry.git_sha1 or ""


def _repo_dir(entry: LockEntry, hub: Path) -> Path:
    return hub / ("models--" + entry.repo_or_root.replace("/", "--"))


def blob_path(entry: LockEntry, hub: Path) -> Path:
    return _repo_dir(entry, hub) / "blobs" / expected_hash(entry)


def root_dir(spec: WeightsSpec, name: str) -> Path:
    """A declared root's folder: its env variable when set, else its default; it must stay under the home."""
    root = next((r for r in spec.roots if r.name == name), None)
    if root is None:
        raise WeightError(f"unknown weights root {name!r}")
    value = os.environ.get(root.env) if root.env else None
    value = value or root.default
    if not (os.path.isabs(value) or value.startswith("~")):
        raise WeightError(f"weights root {name!r} must be an absolute path or start with '~': {value}")
    folder = Path(value).expanduser().resolve()
    home = Path.home().resolve()
    if folder == home or not folder.is_relative_to(home):
        raise WeightError(f"weights root {name!r} must be a folder inside your home folder: {folder}")
    return folder


def final_path(spec: WeightsSpec, entry: LockEntry, hub: Path = HUB) -> Path:
    if entry.kind == "hf":
        return _repo_dir(entry, hub) / "snapshots" / (entry.revision or "") / entry.path
    return root_dir(spec, entry.repo_or_root) / entry.path


def allowed_root(spec: WeightsSpec, entry: LockEntry, hub: Path = HUB) -> Path:
    """The folder the final path must resolve into: the repo's blobs folder, or the declared root."""
    if entry.kind == "hf":
        return (_repo_dir(entry, hub) / "blobs").resolve()
    return root_dir(spec, entry.repo_or_root)


def allowed_roots(spec: WeightsSpec, entry: LockEntry, hub: Path = HUB) -> tuple[Path, ...]:
    """Every folder the final path may resolve into. An hf entry may also resolve into `<hub>/blobs`: a new HF cache
    keeps large files there, shared by all repos, and links the repo's blob to them. A `file` entry never may."""
    root = allowed_root(spec, entry, hub)
    return (root, (hub / "blobs").resolve()) if entry.kind == "hf" else (root,)


def containing_root(spec: WeightsSpec, entry: LockEntry, hub: Path, resolved: Path) -> Path | None:
    """The allowed root `resolved` is inside, or None."""
    return next((r for r in allowed_roots(spec, entry, hub) if resolved.is_relative_to(r)), None)


def missing(spec: WeightsSpec, hub: Path = HUB) -> list[int]:
    """Lock indexes with no file of the right size at the final path (cheap: nothing is hashed)."""
    out = []
    for i, entry in enumerate(spec.lock):
        try:
            ok = final_path(spec, entry, hub).stat().st_size == entry.size
        except OSError:
            ok = False
        if not ok:
            out.append(i)
    return out


def _remove(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _sweep_stale_parts(folder: Path) -> None:
    """Remove part files an earlier crashed write left behind (older than an hour)."""
    cutoff = time.time() - 3600
    for old in folder.glob(".*.part"):
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            pass


def write_verified(
    entry: LockEntry,
    src_chunks: Iterable[bytes],
    spec: WeightsSpec,
    hub: Path = HUB,
    on_bytes: Callable[[int], None] | None = None,
) -> None:
    """Write the bytes to a part file, check size and hash against the lock, then move them into place.
    Nothing exists at the final path unless the bytes matched."""
    final = blob_path(entry, hub) if entry.kind == "hf" else final_path(spec, entry)
    final.parent.mkdir(parents=True, exist_ok=True)
    if entry.kind == "file" and not final.parent.resolve().is_relative_to(root_dir(spec, entry.repo_or_root)):
        raise WeightError(f"{entry.path}: resolves outside its weights root")
    _sweep_stale_parts(final.parent)
    part = final.parent / f".{final.name}.{os.getpid()}.{secrets.token_hex(4)}.part"
    sha256 = hashlib.sha256() if entry.sha256 else None
    sha1 = None if entry.sha256 else hashlib.sha1(b"blob %d\0" % entry.size, usedforsecurity=False)
    h = sha256 or sha1
    total = 0
    try:
        with open(part, "wb") as f:
            for chunk in src_chunks:
                total += len(chunk)
                if total > entry.size:
                    raise WeightError(f"{entry.path}: size mismatch, more than the {entry.size} bytes locked")
                h.update(chunk)
                f.write(chunk)
                if on_bytes:
                    on_bytes(len(chunk))
            f.flush()
            os.fsync(f.fileno())
        if total != entry.size:
            raise WeightError(f"{entry.path}: size mismatch, got {total} of {entry.size} bytes")
        if h.hexdigest() != expected_hash(entry):
            raise WeightError(f"{entry.path}: hash mismatch")
        os.replace(part, final)
    except BaseException:
        _remove(part)
        close = getattr(src_chunks, "close", None)
        if close:
            close()
        raise
    if entry.kind == "hf":
        _link_snapshot(entry, final, hub)


def _link_snapshot(entry: LockEntry, blob: Path, hub: Path) -> None:
    link = final_path(WeightsSpec((), (), ()), entry, hub)
    link.parent.mkdir(parents=True, exist_ok=True)
    tmp = link.parent / f".{link.name}.{os.getpid()}.{secrets.token_hex(4)}.link"
    try:
        os.symlink(os.path.relpath(blob, link.parent), tmp)
        os.replace(tmp, link)
    except BaseException:
        _remove(tmp)
        raise
    ref = _repo_dir(entry, hub) / "refs" / "main"
    if not ref.exists():
        ref.parent.mkdir(parents=True, exist_ok=True)
        tmp = ref.with_name(f".main.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        try:
            tmp.write_text(entry.revision or "")
            os.link(tmp, ref)  # fails if another writer got there first: refs/main is only ever set once
        except FileExistsError:
            pass
        finally:
            _remove(tmp)


def _valid_memo(memo) -> bool:
    return isinstance(memo, dict) and all(
        isinstance(k, str)
        and isinstance(v, list)
        and len(v) == 3
        and all(type(n) is int for n in v[:2])
        and isinstance(v[2], str)
        for k, v in memo.items()
    )


class Verified:
    """Which files were hashed and matched: path -> [size, mtime_ns, hash], in <home>/mesh/weights-verified.json."""

    def __init__(self, store):
        self.path = Path(store.home) / "mesh" / "weights-verified.json"
        self._lock = threading.Lock()
        try:
            memo = json.loads(self.path.read_text())
        except OSError, ValueError:
            memo = {}
        self.memo = memo if _valid_memo(memo) else {}

    def hash_of(self, path: Path, entry: LockEntry) -> str | None:
        """The file's hash, from the memo when its size and mtime are unchanged, else computed and memoized."""
        path = Path(path).resolve()
        try:
            st = path.stat()
        except OSError:
            return None
        if st.st_size != entry.size:
            return None
        known = self.memo.get(str(path))
        if known and known[0] == st.st_size and known[1] == st.st_mtime_ns:
            return known[2]
        digest = file_hash(path, entry)
        with self._lock:
            self.memo[str(path)] = [st.st_size, st.st_mtime_ns, digest]
            self._save()
        return digest

    def check(self, path: Path, entry: LockEntry) -> bool:
        return self.hash_of(path, entry) == expected_hash(entry)

    def peek(self, path: Path, entry: LockEntry) -> bool:
        """Like check, from the memo only: nothing is hashed (a file not memoized, or changed since, is False)."""
        path = Path(path).resolve()
        try:
            st = path.stat()
        except OSError:
            return False
        known = self.memo.get(str(path))
        return bool(
            known
            and known[0] == st.st_size == entry.size
            and known[1] == st.st_mtime_ns
            and known[2] == expected_hash(entry)
        )

    def prune(self, keep: set[str]) -> None:
        """Forget entries whose path is not in `keep` (the declared files' resolved paths) or no longer exists."""
        with self._lock:
            stale = [p for p in self.memo if p not in keep or not os.path.exists(p)]
            if not stale:
                return
            for p in stale:
                del self.memo[p]
            self._save()

    def forget(self, paths: Iterable[Path]) -> None:
        """Forget the entries of these files once they are deleted (a named file still there keeps its entry)."""
        with self._lock:
            gone = [
                key
                for key in dict.fromkeys(str(Path(p).resolve(strict=False)) for p in paths)
                if key in self.memo and not os.path.lexists(key)
            ]
            if not gone:
                return
            for key in gone:
                del self.memo[key]
            self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{secrets.token_hex(8)}.tmp")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(self.memo, f)
            os.replace(tmp, self.path)
        except BaseException:
            _remove(tmp)
            raise


def local_have(
    spec: WeightsSpec,
    hub: Path,
    verified: Verified,
    *,
    stop: Callable[[], bool] | None = None,
    seen: set[str] | None = None,
) -> list[int]:
    """Lock indexes whose file resolves inside its allowed root and whose hash was verified. Unverified: not had.
    `stop()` is checked before each file (True ends the walk early); `seen` collects the resolved path of every
    entry that resolves inside its root."""
    out = []
    for i, entry in enumerate(spec.lock):
        if stop is not None and stop():
            break
        try:
            resolved = final_path(spec, entry, hub).resolve(strict=True)
            if containing_root(spec, entry, hub, resolved) is not None:
                if seen is not None:
                    seen.add(str(resolved))
                if verified.check(resolved, entry):
                    out.append(i)
        except OSError, WeightError:
            continue
    return out


def cached_have(spec: WeightsSpec, hub: Path, verified: Verified) -> list[int]:
    """local_have from the memo only: what a request may be answered from without hashing anything."""
    out = []
    for i, entry in enumerate(spec.lock):
        try:
            resolved = final_path(spec, entry, hub).resolve(strict=True)
            if containing_root(spec, entry, hub, resolved) is not None and verified.peek(resolved, entry):
                out.append(i)
        except OSError, WeightError:
            continue
    return out


def to_bitmap(indexes: Iterable[int], n: int) -> str:
    """Hex bitmap for n entries, padded to whole hex digits at the low end: index 0 is the top bit."""
    digits = max((n + 3) // 4, 1)
    bits = 0
    for i in indexes:
        bits |= 1 << (digits * 4 - 1 - i)
    return f"{bits:0{digits}x}"


def from_bitmap(text: str, n: int) -> set[int]:
    """The indexes set in a bitmap made by to_bitmap for n entries; ValueError unless it is exactly the lowercase hex
    to_bitmap writes for n (no sign, prefix, underscore, uppercase or other length)."""
    if not isinstance(text, str) or len(text) != max((n + 3) // 4, 1) or len(text) > 4096:
        raise ValueError("bitmap has the wrong length")
    if not _HEX.fullmatch(text):
        raise ValueError("bitmap is not lowercase hex")
    bits = int(text, 16)
    return {i for i in range(n) if bits >> (len(text) * 4 - 1 - i) & 1}


_NEXT = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
MAX_PAGES = 100


def fetch_tree(repo: str, revision: str) -> list[dict]:
    """Every item of the repo's file tree, following the paginated `Link: <url>; rel="next"` header."""
    url: str | None = f"https://huggingface.co/api/models/{repo}/tree/{revision}?recursive=true"
    items: list[dict] = []
    for _ in range(MAX_PAGES):
        req = urllib.request.Request(url, headers={"User-Agent": "dock-weights/1.0"})
        with urllib.request.urlopen(req, timeout=60) as r:
            items += json.load(r)
            m = _NEXT.search(r.headers.get("Link") or "")
        if not m:
            return items
        url = m.group(1)
        if not url.startswith("https://huggingface.co/"):
            raise WeightError(f"{repo}: unexpected next page url {url}")
    raise WeightError(f"{repo}: the file tree has more than {MAX_PAGES} pages")


def write_lock(plugin_dir: Path, fetch_tree: Callable[[str, str], list[dict]] = fetch_tree) -> Path:
    """Expand [weights] into weights.lock.json: every file of each hf repo matching `include`, plus `files`."""
    root = Path(plugin_dir).resolve()
    path = root / "plugin.toml"
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    if "weights" not in data:
        raise ManifestError(f"{path}: no [weights] table")
    spec = _weights_table(path, data["weights"], _env_names(path, data.get("capabilities", {})))
    entries = []
    for h in spec.hf:
        matched = 0
        for item in fetch_tree(h.repo, h.revision):
            name = item.get("path", "")
            if item.get("type") != "file":
                continue
            if h.include and not any(fnmatch.fnmatchcase(name, p) for p in h.include):
                continue
            entry = {"kind": "hf", "repo": h.repo, "revision": h.revision, "path": name}
            if isinstance(item.get("lfs"), dict):
                entry |= {"size": item["lfs"]["size"], "sha256": item["lfs"]["oid"]}
            else:
                entry |= {"size": item["size"], "git_sha1": item["oid"]}
            entries.append(entry)
            matched += 1
        if not matched:
            print(
                f"warning: no files in {h.repo}@{h.revision} match include {list(h.include)}", file=sys.stderr
            )
    for f in spec.files:
        entries.append({"kind": "file", "root": f.root, "path": f.path, "size": f.size, "sha256": f.sha256})
    entries.sort(key=lambda e: (e["kind"], e.get("repo") or e["root"], e["path"]))
    if len(entries) > MAX_SHARED_FILES:
        print(
            f"warning: {len(entries)} entries: more than {MAX_SHARED_FILES}, so peers cannot offer this lock "
            "(narrow `include`)",
            file=sys.stderr,
        )
    text = json.dumps({"version": 1, "entries": entries}, indent=1) + "\n"
    _parse_lock(f"{path}: [weights] {LOCK_NAME}", text.encode(), spec)  # the same checks dock runs on load
    out = root / LOCK_NAME
    tmp = root / f".{LOCK_NAME}.{secrets.token_hex(4)}.tmp"
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, out)
    except BaseException:
        _remove(tmp)
        raise
    return out


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "lock":
        print("usage: python -m hostkit.weights lock <plugin dir>", file=sys.stderr)
        return 2
    try:
        print(write_lock(Path(argv[1])))
    except (ManifestError, WeightError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
