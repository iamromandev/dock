"""Which revisions of the Hugging Face cache dock may delete, and deleting them. Pure filesystem: no store, no CLI.

Only repos dock's records name are touched (repo names are matched case-insensitively: on a case-insensitive disk
`Org/A` and `org/a` are one folder, so their pins are joined), and in them only revisions no one pins and, when
records are given, that some dock home has pinned before. A blob goes only when no snapshot left in its repo links to
it (links are matched by the file they reach, not by their text); blobs no snapshot links to (orphans), `.no_exist/`
and `.locks/` are left alone. A repo whose folder, `snapshots/`, `blobs/` or `refs/` is a link is kept as a whole.
Links are never followed, neither when sizing nor when deleting, and every path is checked to be inside its repo's
folder in the hub (by its resolved parent, not by where a link points) before it is removed."""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

PREFIX = "models--"
MAX_REF = 4096  # bytes read from a refs/<name> file: a revision is 40 hex digits
PARTS = ("snapshots", "blobs", "refs")
_REV = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class RevisionItem:
    repo: str  # "org/name", from the folder name models--org--name
    revision: str
    snapshot: Path  # <hub>/models--…/snapshots/<rev>
    blobs: tuple[Path, ...]  # blobs only this deletion frees
    refs: tuple[Path, ...]  # refs/<name> files naming this revision
    size: int  # bytes freed (blobs + regular files in the snapshot), each inode once


@dataclass(frozen=True)
class HubPlan:
    items: tuple[RevisionItem, ...]
    kept_repos: int  # repos in the hub not used by any installed plugin
    kept_bytes: int
    unrecorded: int = 0  # revisions no record has seen: kept
    unrecorded_bytes: int = 0
    skipped: tuple[str, ...] = ()  # "<repo>: <part> is a link", repos kept as a whole


def _folder(repo: str) -> str:
    return PREFIX + repo.replace("/", "--")


def _merge(pins: dict[str, set[str]]) -> dict[str, tuple[str, set[str]]]:
    """casefolded folder name -> (the first repo name, every revision of the names that map to it)."""
    out: dict[str, tuple[str, set[str]]] = {}
    for repo in sorted(pins):
        key = _folder(repo).casefold()
        name, revs = out.get(key, (repo, set()))
        out[key] = (name, revs | set(pins[repo]))
    return out


def _walk(root: Path) -> Iterator[os.DirEntry]:
    """Every entry under root, depth first; folders are entered only when they are real folders (never links)."""
    try:
        with os.scandir(root) as it:
            entries = list(it)
    except OSError:
        return
    for e in entries:
        yield e
        if e.is_dir(follow_symlinks=False):
            yield from _walk(Path(e.path))


def _regular_size(e: os.DirEntry, seen: set[tuple[int, int]]) -> int:
    """The apparent size of a regular file not counted yet (links and folders are 0)."""
    try:
        if not e.is_file(follow_symlinks=False):
            return 0
        st = e.stat(follow_symlinks=False)
    except OSError:
        return 0
    key = (st.st_dev, st.st_ino)
    if key in seen:
        return 0
    seen.add(key)
    return st.st_size


def _tree_size(root: Path, seen: set[tuple[int, int]]) -> int:
    return sum(_regular_size(e, seen) for e in _walk(root))


def _blob_index(blobs: Path) -> dict[tuple[int, int], Path]:
    """(st_dev, st_ino) -> path of every regular file in the repo's blobs folder."""
    out = {}
    try:
        with os.scandir(blobs) as it:
            for e in it:
                try:
                    if e.is_file(follow_symlinks=False):
                        st = e.stat(follow_symlinks=False)
                        out[(st.st_dev, st.st_ino)] = Path(e.path)
                except OSError:
                    continue
    except OSError:
        pass
    return out


def _links(snapshot: Path, index: dict[tuple[int, int], Path]) -> set[Path]:
    """The repo blobs the links under one snapshot reach (by the file reached, whatever the link text says)."""
    if snapshot.is_symlink():
        return set()
    out = set()
    for e in _walk(snapshot):
        if e.is_symlink():
            try:
                st = os.stat(e.path)
            except OSError:
                continue
            blob = index.get((st.st_dev, st.st_ino))
            if blob is not None:
                out.add(blob)
    return out


def _snapshots(repo_dir: Path) -> list[Path]:
    """The revision folders (or links named like one) under snapshots/; anything else there is ignored."""
    try:
        with os.scandir(repo_dir / "snapshots") as it:
            return sorted(
                Path(e.path)
                for e in it
                if _REV.fullmatch(e.name) and (e.is_symlink() or e.is_dir(follow_symlinks=False))
            )
    except OSError:
        return []


def _read_ref(path: Path) -> str | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        return os.read(fd, MAX_REF).decode("utf-8", "replace").strip()
    except OSError:
        return None
    finally:
        os.close(fd)


def _refs(repo_dir: Path) -> dict[str, list[Path]]:
    """revision -> the refs/<name> files (regular files only, nested names too) that name it."""
    out: dict[str, list[Path]] = {}
    for e in _walk(repo_dir / "refs"):
        if e.is_file(follow_symlinks=False):
            rev = _read_ref(Path(e.path))
            if rev:
                out.setdefault(rev, []).append(Path(e.path))
    return out


def _linked_part(repo_dir: Path) -> str | None:
    """Which of the repo folder, snapshots/, blobs/ or refs/ is a link, if any."""
    if repo_dir.is_symlink():
        return "its folder"
    return next((p for p in PARTS if (repo_dir / p).is_symlink()), None)


def _blob_bytes(blobs: Iterable[Path], seen: set[tuple[int, int]]) -> int:
    size = 0
    for blob in blobs:
        try:
            st = blob.lstat()
        except OSError:
            continue
        if blob.is_file() and not blob.is_symlink() and (st.st_dev, st.st_ino) not in seen:
            seen.add((st.st_dev, st.st_ino))
            size += st.st_size
    return size


def _plan_repo(
    repo: str, repo_dir: Path, pinned: set[str], recorded: set[str] | None, seen: set[tuple[int, int]]
) -> tuple[list[RevisionItem], int, int] | str:
    """(items, revisions no record has seen, their bytes), or which kept snapshot is a link: what a linked kept
    revision uses cannot be told, so the whole repo is kept."""
    snaps = _snapshots(repo_dir)
    candidates = [s for s in snaps if s.name not in pinned and (recorded is None or s.name in recorded)]
    others = [s for s in snaps if s not in candidates]
    linked = next((s for s in others if s.is_symlink()), None)
    if linked is not None:
        return f"snapshots/{linked.name}"
    index = _blob_index(repo_dir / "blobs")
    links = {s: _links(s, index) for s in snaps}
    kept: set[Path] = set().union(*(links[s] for s in others))
    # a blob several candidates share goes with the last of them: apply deletes in order, so it is only unlinked
    # once no snapshot links to it any more
    owner: dict[Path, Path] = {}
    for s in candidates:
        for blob in links[s] - kept:
            owner[blob] = s
    refs = _refs(repo_dir)
    items = []
    for s in candidates:
        mine = tuple(sorted(b for b, o in owner.items() if o == s))
        size = (0 if s.is_symlink() else _tree_size(s, seen)) + _blob_bytes(mine, seen)
        items.append(RevisionItem(repo, s.name, s, mine, tuple(sorted(refs.get(s.name, ()))), size))
    pinned_links: set[Path] = set().union(*(links[s] for s in others if s.name in pinned))
    unrecorded = [s for s in others if s.name not in pinned]
    unrecorded_bytes = sum(
        (0 if s.is_symlink() else _tree_size(s, seen)) + _blob_bytes(links[s] - pinned_links, seen)
        for s in unrecorded
    )
    return items, len(unrecorded), unrecorded_bytes


def plan(hub: Path, pins: dict[str, set[str]], recorded: dict[str, set[str]] | None = None) -> HubPlan:
    """pins: repo -> protected revisions, for every repo dock may clean (repo names matched case-insensitively).
    recorded: repo -> revisions some dock home has pinned; when given, only those may go (the rest are kept and
    counted as unrecorded). Reads only; never follows a link out of hub when sizing. A missing hub → empty plan."""
    hub = Path(hub)
    by_folder = _merge(pins)
    rec = _merge(recorded) if recorded is not None else None
    items: list[RevisionItem] = []
    kept_repos = kept_bytes = unrecorded = unrecorded_bytes = 0
    skipped: list[str] = []
    seen: set[tuple[int, int]] = set()
    try:
        with os.scandir(hub) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError:
        return HubPlan((), 0, 0)
    for e in entries:
        if not e.name.startswith(PREFIX):
            continue
        key = e.name.casefold()
        if key in by_folder:
            repo, revs = by_folder[key]
            why = _linked_part(Path(e.path))
            if why is not None:
                skipped.append(f"{repo}: {why} is a link")
                continue
            if not e.is_dir(follow_symlinks=False):
                continue
            mine = None if rec is None else rec.get(key, (repo, set()))[1]
            got = _plan_repo(repo, Path(e.path), set(revs), mine, seen)
            if isinstance(got, str):
                skipped.append(f"{repo}: {got} is a link")
                continue
            found, n, size = got
            items += found
            unrecorded, unrecorded_bytes = unrecorded + n, unrecorded_bytes + size
        elif e.is_dir(follow_symlinks=False):
            kept_repos += 1
            kept_bytes += _tree_size(Path(e.path), seen)
    return HubPlan(tuple(items), kept_repos, kept_bytes, unrecorded, unrecorded_bytes, tuple(skipped))


class Applier:
    """Deletes items of one plan, one by one. What each repo's remaining snapshots link to is worked out once per
    repo and run (a snapshot that appears meanwhile is walked when it is first seen); `deleted` lists every regular
    file removed (blobs and files a snapshot held), for the verified-weights memo. `candidates`: the snapshots of the
    plan's items; any other snapshot that is a link makes its repo refused (what it uses cannot be told)."""

    def __init__(self, hub: Path, candidates: Iterable[Path] = ()):
        self.hub = Path(hub)
        self.root = self.hub.resolve()
        self.candidates: set[Path] = set(candidates)
        self.deleted: list[Path] = []
        self._index: dict[Path, dict[tuple[int, int], Path]] = {}
        self._linked: dict[Path, dict[str, set[Path]]] = {}

    def _confined(self, path: Path) -> Path:
        """`path` itself, once its resolved parent is inside the hub's repo folders; OSError otherwise."""
        path = Path(path)
        parent = path.parent.resolve()
        if path.name in ("", ".", "..") or parent == self.root or not parent.is_relative_to(self.root):
            raise OSError(f"refusing to delete {path}: outside the hub {self.hub}")
        return path

    def _check(self, item: RevisionItem) -> Path:
        """The item's repo folder, once every path is in its own part of that folder and none of it is a link."""
        repo_dir = item.snapshot.parent.parent
        why = _linked_part(repo_dir)
        if why is not None:
            raise OSError(f"refusing to delete {item.repo}@{item.revision}: {why} is a link")
        for p in (item.snapshot, *item.refs, *item.blobs):
            self._confined(p)
        mine = self.root / repo_dir.name
        if (
            not repo_dir.name.startswith(PREFIX)
            or repo_dir.parent.resolve() != self.root
            or item.snapshot.parent.resolve() != mine / "snapshots"
            or any(b.parent.resolve() != mine / "blobs" for b in item.blobs)
            or any(not r.parent.resolve().is_relative_to(mine / "refs") for r in item.refs)
        ):
            raise OSError(f"refusing to delete {item.repo}@{item.revision}: a path is not in its repo folder")
        self._no_kept_link(repo_dir, item)
        return repo_dir

    def _no_kept_link(self, repo_dir: Path, item: RevisionItem) -> None:
        """OSError when a snapshot that is not one of the plan's items is a link."""
        for s in _snapshots(repo_dir):
            if s.is_symlink() and s not in self.candidates and s != item.snapshot:
                raise OSError(f"refusing to delete {item.repo}@{item.revision}: snapshots/{s.name} is a link")

    def _remaining(self, repo_dir: Path, item: RevisionItem) -> set[Path]:
        """The blobs the snapshots now under repo_dir link to."""
        self._no_kept_link(repo_dir, item)  # one may have appeared since the check
        index = self._index.setdefault(repo_dir, _blob_index(repo_dir / "blobs"))
        linked = self._linked.setdefault(repo_dir, {})
        now = {s.name: s for s in _snapshots(repo_dir)}
        for name in [n for n in linked if n not in now]:
            del linked[name]
        for name, s in now.items():
            if name not in linked:
                linked[name] = _links(s, index)
        return set().union(*linked.values())

    def apply(self, item: RevisionItem) -> int:
        """Delete one item: the snapshot tree (links unlinked, never followed), its refs (each read again first),
        then its blobs no snapshot still links to. Returns bytes freed; raises OSError on the first failure
        (already-deleted parts stay deleted)."""
        repo_dir = self._check(item)
        seen: set[tuple[int, int]] = set()
        freed = 0
        snap = self._confined(item.snapshot)
        if snap.is_symlink():
            snap.unlink()
        elif snap.exists():
            files = [Path(e.path) for e in _walk(snap) if e.is_file(follow_symlinks=False)]
            freed += _tree_size(snap, seen)
            shutil.rmtree(
                snap
            )  # on POSIX it unlinks links inside, never follows them; refuses a link at the top
            self.deleted += files
        for ref in item.refs:
            if _read_ref(ref) == item.revision:
                self._confined(ref).unlink()
        still = self._remaining(repo_dir, item)
        for blob in item.blobs:
            blob = self._confined(blob)
            if blob in still:
                continue  # a snapshot written since the plan, or not deleted yet, still links to it
            try:
                st = blob.lstat()
            except FileNotFoundError:
                continue
            if blob.is_file() and not blob.is_symlink() and (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                freed += st.st_size
            blob.unlink()
            self.deleted.append(blob)
        return freed


def apply(hub: Path, item: RevisionItem) -> int:
    """Delete one item (see Applier.apply)."""
    return Applier(hub).apply(item)


def pins_of(manifests: Iterable) -> dict[str, set[str]]:
    """repo -> revisions from each manifest's weights.lock entries with kind == "hf" (and its declared hf repos)."""
    pins: dict[str, set[str]] = {}
    for m in manifests:
        spec = getattr(m, "weights", None)
        if spec is None:
            continue
        for h in spec.hf:
            pins.setdefault(h.repo, set()).add(h.revision)
        for e in spec.lock:
            if e.kind == "hf" and e.revision:
                pins.setdefault(e.repo_or_root, set()).add(e.revision)
    return pins
