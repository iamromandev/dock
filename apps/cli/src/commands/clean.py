"""dock clean: what dock uses on disk, by kind and size, deleted once confirmed.

Each kind builds a plan (items with a label, a size and a delete action, plus notes, or a reason it is skipped);
the plans are listed, the user is asked, the safety checks run again, and then the items are deleted one by one with
a result per kind. Nothing outside what dock wrote is touched: the Hugging Face cache is shared by every dock home on
the machine, so it only loses revisions some dock home recorded pinning (hostkit.hubpins) that no dock home pins now
(hostkit.hubclean), and only while no plugin server or weights-sharing gateway of any recorded home could be reading
it."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import stat
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from hostkit import hubclean, hubpins, isolation, server, uimsg, weights
from hostkit.flowruns import Runs
from hostkit.manifest import ManifestError
from hostkit.mesh import runner
from hostkit.mesh.share import ShareSettings
from hostkit.mesh.wire import MeshError
from hostkit.queue import Queue, UnreadableJob

from src.terminal.stdio import ask_stdin
from src.util.proc import run_bounded

KINDS = ("weights", "runs", "logs", "leftovers")
AGED = ("runs", "logs")  # the kinds --older-than applies to
AGE = re.compile(r"([0-9]{1,4})([mhd])")  # ASCII digits only (\d also takes other scripts' digits)
SHOWN_PER_KIND = 10
IMAGE_SECONDS = 30.0
INSPECT_FORMAT = f'{{{{.ID}}}} {{{{.Size}}}} {{{{index .Config.Labels "{isolation.HOME_LABEL}"}}}}'
USAGE = "usage: dock clean [weights|runs|logs|leftovers ...] [--dry-run] [--yes|-y] [--older-than N{m,h,d}]\n"
GATEWAY_LOG = "mesh-gateway.log"  # and its rotated copies: the gateway may be writing it
NO_TERMINAL = "dock: clean: needs a terminal to ask on; rerun with --yes to delete"
IN_SHELL = "dock: clean: lists only in the shell; rerun with --yes to delete"
IMAGE_PREFIXES = ("dock/", "localhost/dock/")  # podman names local images localhost/<name>


@dataclass
class Item:
    label: str
    size: int
    delete: Callable[[], int]  # returns bytes freed; raises on failure
    size_known: bool = True
    job: int | None = None  # a queue job item: its id


@dataclass
class Kind:
    name: str
    items: list[Item] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # e.g. "3 repos not used by dock plugins, 2.1 GB, kept"
    skipped: str | None = (
        None  # reason → header "weights: skipped: <reason>", counts as a failure for the exit code
    )
    failed_notes: int = 0  # notes that are failures too (e.g. "images: skipped: …")
    header: Callable[[Kind], str] | None = None  # the counts part of the header


def _clean(text: object) -> str:
    return uimsg.sanitize(str(text))


def _err(text: str) -> None:
    print(_clean(text), file=sys.stderr)


def _reason(e: BaseException) -> str:
    return (str(e).splitlines() or [""])[0] or type(e).__name__


def human(n: int) -> str:
    """Decimal units: `0 B`, `12 kB`, `310 MB`, `14.2 GB`."""
    if n < 1000:
        return f"{n} B"
    value = float(n)
    for unit in ("kB", "MB", "GB", "TB", "PB"):
        value /= 1000
        if value < 999.5 or unit == "PB":
            return f"{value:.1f} {unit}" if unit in ("GB", "TB", "PB") else f"{value:.0f} {unit}"
    return f"{n} B"  # unreachable


def _count(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def _age(text: str) -> float | None:
    """Seconds of an `--older-than` value (`N` of 1-4 digits and m, h or d), or None when it is not one."""
    m = AGE.fullmatch(text)
    return int(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2)] if m else None


def _parse(args: list[str]) -> tuple[list[str], bool, bool, float | None] | None:
    kinds: list[str] = []
    dry = yes = False
    older: float | None = None
    it = iter(args)
    for a in it:
        if a == "--older-than":
            if older is not None:
                return None
            older = _age(next(it, ""))
            if older is None:
                return None
        elif a == "--dry-run":
            if dry:
                return None
            dry = True
        elif a in ("--yes", "-y"):
            if yes:
                return None
            yes = True
        elif a in KINDS:
            if a not in kinds:
                kinds.append(a)
        else:
            return None
    if older is not None and kinds and not set(kinds) & set(AGED):
        return None  # --older-than applies to runs and logs only: with neither named it would do nothing
    return [k for k in KINDS if k in kinds] or list(KINDS), dry, yes, older


# weights ------------------------------------------------------------------------------------------------------------
class _Unreadable(Exception):
    """A state file (servers.json, serve.json, share.json) could not be read: what it says may be running."""


def _gateway_running(store) -> bool:
    """runner.peek, strictly: a missing serve.json is no gateway; an unreadable or damaged one is _Unreadable.
    One whose process cannot be checked right now counts as running."""
    path = Path(store.home) / "mesh" / "serve.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        pid, lstart = int(data["pid"]), data["lstart"]
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise _Unreadable(f"serve.json: {_reason(e)}") from e
    return runner.alive(store, pid, lstart) is not False


def _gateway_shares_weights(store) -> bool:
    if not _gateway_running(store):
        return False
    try:
        return ShareSettings(store).weights()
    except MeshError as e:  # a damaged setting may be on: a running gateway could be serving weights
        raise _Unreadable(f"share.json: {_reason(e)}") from e


def _home_exists(home: str) -> bool:
    """Whether a recorded home's folder is there; _Unsure when that cannot be told (EACCES, EIO, ESTALE...)."""
    try:
        os.stat(home)
    except FileNotFoundError, NotADirectoryError:
        return False
    except OSError as e:
        raise _Unsure(f"cannot tell whether {home} exists: {e.strerror or e}") from e
    return True


class _Unsure(Exception):
    """Whether a recorded home exists cannot be told: weights are skipped."""


def _live_servers(store) -> dict:
    """The live servers of a dock home, read strictly and read-only: a damaged servers.json is _Unreadable, not
    "no servers"."""
    data, why = server._load(store)
    if why is not None:
        raise _Unreadable(why)
    return {k: v for k, v in data.items() if server._alive(v)}


def _unsafe_in(
    home, where: str | None, live_servers: Callable, gateway_shares_weights: Callable
) -> str | None:
    """Why weights cannot be cleaned while this home runs what it runs (where: None for the current home)."""
    tail = f" in {where}" if where else ""
    try:
        live = live_servers(home)
    except _Unreadable as e:
        return f"cannot read {f'{where}/' if where else ''}servers.json: {_reason(e)}"
    if live:
        return f"plugin servers are running{tail} ({', '.join(sorted(map(str, live)))})"
    try:
        sharing = gateway_shares_weights(home)
    except _Unreadable as e:  # "serve.json: …" or "share.json: …"
        return f"cannot read {f'{where}/mesh/' if where else ''}{_reason(e)}"
    if sharing:
        return f"the mesh gateway{tail} is sharing weights"
    return None


def _weights_unsafe(store, ctx: _Ctx, records: list[hubpins.Record]) -> str | None:
    """The safety check over the current home and every other recorded home that still exists (read-only)."""
    own = str(Path(store.home).resolve())
    homes: list[tuple[object, str | None]] = [(store, None)]
    try:
        homes += [
            (SimpleNamespace(home=Path(r.home)), r.home)
            for r in records
            if r.home != own and _home_exists(r.home)
        ]
    except _Unsure as e:
        return str(e)
    for home, where in homes:
        why = _unsafe_in(home, where, ctx.live_servers, ctx.gateway_shares_weights)
        if why is not None:
            return why
    return None


def _pins(store) -> dict[str, set[str]] | str:
    """repo -> pinned revisions of every installed plugin, or why they cannot all be read."""
    try:
        index = store.index()
    except Exception as e:
        return f"cannot read the plugin index: {_reason(e)}"
    manifests = []
    for pid in sorted(index):
        try:
            manifests.append(store.get(pid, any_api=True))
        except Exception as e:
            return f"cannot read {pid}'s weights lock: {_reason(e)}"
    return hubclean.pins_of(manifests)


def _weights_header(k: Kind) -> str:
    repos = len({i.label.split(" @ ", 1)[0] for i in k.items})
    return f"{_count(len(k.items), 'revision')} of {_count(repos, 'repo')}"


def _weights_items(ctx: _Ctx, items: tuple[hubclean.RevisionItem, ...]) -> list[Item]:
    def deleter(it: hubclean.RevisionItem) -> Callable[[], int]:
        def delete() -> int:
            freed = ctx.applier.apply(it)
            ctx.deleted_revisions.setdefault(it.repo, set()).add(it.revision)
            return freed

        return delete

    return [Item(f"{it.repo} @ {it.revision[:8]}", it.size, deleter(it)) for it in items]


def _protection(
    store, records: list[hubpins.Record], live: dict[str, set[str]]
) -> tuple[dict[str, set[str]], dict[str, set[str]], list[str]]:
    """(repo -> revisions no one may delete, repo -> revisions some home has pinned, notes). Every repo a record
    names is in scope; every record's pins protect, also of a home whose folder is missing now (an unmounted disk
    comes back): the note names the record file to delete if that home is really gone. _Unsure propagates."""
    own = str(Path(store.home).resolve())
    protected = {repo: set(revs) for repo, revs in live.items()}
    recorded: dict[str, set[str]] = {}
    notes = []
    for r in records:
        for repo, revs in r.seen.items():
            recorded.setdefault(repo, set()).update(revs)
            protected.setdefault(repo, set())
        for repo, revs in r.pinned.items():
            protected.setdefault(repo, set()).update(revs)
        if r.home != own and not _home_exists(r.home):
            n = sum(len(v) for v in r.pinned.values())
            notes.append(
                f"record of missing home {r.home} still protects {_count(n, 'revision')}; "
                f"delete {r.path} if that home is gone"
            )
    return protected, recorded, notes


def _weights_plan(store, ctx: _Ctx, record: bool) -> tuple[hubclean.HubPlan, list[str]] | str:
    """The plan from this home's live pins and every home's record, or why weights are skipped. `record`: write this
    home's record first (at the start of clean; the re-check after the answer only reads)."""
    live = _pins(store)
    if isinstance(live, str):
        return live
    if record:
        try:
            hubpins.write(ctx.hub, store.home, live)
        except OSError as e:
            return f"cannot record this home's pinned weights: {_reason(e)}"
    try:
        records = hubpins.read_all(ctx.hub)
    except hubpins.PinsError as e:
        return _reason(e)
    why = _weights_unsafe(store, ctx, records)
    if why is not None:
        return why
    try:
        protected, recorded, notes = _protection(store, records, live)
    except _Unsure as e:
        return str(e)
    hp = hubclean.plan(ctx.hub, protected, recorded)
    ctx.applier.candidates |= {it.snapshot for it in hp.items}
    return hp, notes


def _weights(store, ctx: _Ctx) -> Kind:
    kind = Kind("weights", header=_weights_header)
    got = _weights_plan(store, ctx, record=True)
    if isinstance(got, str):
        kind.skipped = got
        return kind
    hp, notes = got
    ctx.hub_items = {(it.repo, it.revision) for it in hp.items}
    kind.items = _weights_items(ctx, hp.items)
    if hp.kept_repos:
        kind.notes.append(
            f"{_count(hp.kept_repos, 'repo')} not used by dock plugins, {human(hp.kept_bytes)}, kept"
        )
    if hp.unrecorded:
        kind.notes.append(
            f"{_count(hp.unrecorded, 'revision')} dock has no record of, {human(hp.unrecorded_bytes)}, kept"
        )
    kind.notes += [f"{s}, kept" for s in hp.skipped] + notes
    return kind


def _recheck_weights(store, ctx: _Ctx, kind: Kind) -> None:
    """Run the safety check and read the pins and records again: a server started or a new pin since the listing
    wins. Items can only drop out, never come in."""
    got = _weights_plan(store, ctx, record=False)
    if isinstance(got, str):
        kind.skipped, kind.items = got, []
        return
    still = tuple(it for it in got[0].items if (it.repo, it.revision) in ctx.hub_items)
    kind.items = _weights_items(ctx, still)


# leftovers ----------------------------------------------------------------------------------------------------------
def _leftovers_header(k: Kind) -> str:
    images = sum(not i.label.startswith("data/") for i in k.items)
    return f"{_count(images, 'image')}, {_count(len(k.items) - images, 'data folder')}"


def _installed(store) -> dict[str, str | None]:
    """installed id -> its version (from the index)."""
    index = store.index()
    return {pid: (e.get("version") if isinstance(e, dict) else None) for pid, e in index.items()}


def _first_line(text: str) -> str:
    return (text.strip().splitlines() or [""])[0][:200]


def _inspect_image(rt: str, ref: str, run: Callable) -> tuple[str | None, int | None, str | None]:
    """(image ID or None, size or None, the dock home label or None) of one image, in one inspect. The label is only
    ever compared: whatever bytes it holds (newlines, escapes) are never printed. A missing label prints as nothing
    (docker) or `<no value>` (Go templates' default), both None here; a failed inspect gives (None, None, None)."""
    try:
        code, text = run([rt, "image", "inspect", "--format", INSPECT_FORMAT, ref], IMAGE_SECONDS)
    except Exception:
        return None, None, None
    if code != 0:
        return None, None, None
    image_id, _, rest = text.removesuffix("\n").partition(" ")
    size_text, _, home = rest.partition(" ")
    try:
        size = int(size_text)
    except ValueError:
        size = None
    if size is not None and size < 0:
        size = None
    return (image_id or None), size, (home if home not in ("", "<no value>") else None)


def _plugin_of(repo: str) -> str | None:
    """The plugin id of a dock image repository (`dock/<id>`, or podman's `localhost/dock/<id>`), else None."""
    for prefix in IMAGE_PREFIXES:
        if repo.startswith(prefix):
            return repo.removeprefix(prefix)
    return None


def _others_installed(store, hub: Path) -> dict[str, dict[str, str | None]] | str:
    """home -> (installed id, case-folded -> version) of every other recorded dock home that exists, read-only from
    its index.json; or why that cannot be read (then no image is offered: one may be another home's)."""
    try:
        records = hubpins.read_all(hub)
    except hubpins.PinsError as e:
        return _reason(e)
    own = str(Path(store.home).resolve())
    out: dict[str, dict[str, str | None]] = {}
    for r in records:
        try:
            if r.home == own or not _home_exists(r.home):
                continue
        except _Unsure as e:
            return str(e)
        try:
            index = json.loads((Path(r.home) / "index.json").read_text(encoding="utf-8"))
            if not isinstance(index, dict):
                raise ValueError("not an object")
        except FileNotFoundError:
            index = {}
        except (OSError, ValueError) as e:
            return f"cannot read {r.home}'s plugin index: {_reason(e)}"
        out[r.home] = {
            str(pid).casefold(): (e.get("version") if isinstance(e, dict) else None)
            for pid, e in index.items()
        }
    return out


def _image_items(
    store,
    installed: dict[str, str | None],
    run: Callable,
    others: dict[str, dict[str, str | None]],
    used: list[str],
) -> tuple[list[Item], str | None, tuple[int, int]]:
    """Images this dock home built for plugins that are gone or for versions no longer installed, or why they are not
    listed, and (count, bytes) of the dock images kept because another dock home (or a dock from before the home
    label) built them: images are shared by every dock home on the machine. Tags of one image ID share its bytes: the
    size goes to the last of its tags removed, and to none when a tag that stays holds it."""
    try:
        rt = isolation.resolve_runtime(isolation.config(store), store)
    except ManifestError as e:
        return [], _reason(e), (0, 0)
    label = isolation.runtime_label(rt)
    try:
        code, text = run([rt, "image", "ls", "--format", "{{.Repository}}:{{.Tag}}"], IMAGE_SECONDS)
    except Exception as e:
        return [], f"{label}: {_reason(e)}", (0, 0)
    if code != 0:
        return [], f"{label}: {_first_line(text) or f'image ls exited {code}'}", (0, 0)
    home = str(Path(store.home).resolve())
    by_id = {pid.casefold(): v for pid, v in installed.items()}
    candidates: list[tuple[str, str | None, int | None]] = []
    held: set[str] = set()  # IDs a tag that stays still names
    kept, kept_ids, kept_bytes = 0, set(), 0
    for ref in dict.fromkeys(ln.strip() for ln in text.splitlines()):
        repo, _, tag = ref.rpartition(":")
        pid = _plugin_of(repo)
        if pid is None or "<none>" in (repo, tag) or not tag:
            continue
        image_id, size, built_by = _inspect_image(rt, ref, run)
        key = image_id or ref
        if built_by != home:
            kept += 1
            if key not in kept_ids:
                kept_ids.add(key)
                kept_bytes += size or 0
            held.add(key)
            continue
        if pid.casefold() in by_id and by_id[pid.casefold()] == tag:
            held.add(key)
            continue
        user = next(
            (h for h, ids in others.items() if pid.casefold() in ids and ids[pid.casefold()] == tag), None
        )
        if user is not None:  # installed in another dock home: that home runs it
            used.append(f"{ref} kept: used by {user}")
            held.add(key)
            continue
        candidates.append((ref, key, size))
    last = {key: ref for ref, key, _ in candidates}
    items = []
    for ref, key, size in candidates:
        frees = key not in held and last[key] == ref  # removing this tag removes the image
        mine = (size or 0) if frees else 0
        known = size is not None or not frees  # untagging alone frees nothing, whatever the size
        items.append(Item(ref, mine, _image_remover(rt, ref, mine, home, run), size_known=known))
    return items, None, (kept, kept_bytes)


def _image_remover(rt: str, ref: str, size: int, home: str, run: Callable) -> Callable[[], int]:
    def delete() -> int:
        if _inspect_image(rt, ref, run)[2] != home:  # retagged by another dock home since the listing
            raise OSError("no longer this dock home's image")
        code, text = run([rt, "image", "rm", ref], IMAGE_SECONDS)  # never -f: an image a container uses stays
        if code != 0:
            raise OSError(_first_line(text) or f"image rm exited {code}")
        return size

    return delete


def _tree_bytes(root: Path) -> int:
    """Apparent size of the regular files under root, each inode once; links are neither counted nor followed."""
    seen: set[tuple[int, int]] = set()
    total = 0
    for here, dirs, files in os.walk(root):  # os.walk does not descend into linked folders
        for name in dirs + files:
            try:
                st = os.lstat(os.path.join(here, name))
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                total += st.st_size
    return total


def _own_folder(path: Path, name: str) -> tuple[int, int] | str | None:
    """(st_dev, st_ino) of one of the dock home's folders (logs/, data/), None when it is missing, or why it is not
    cleaned through (`<name>/ is a link`, `<name>/ is not a folder`)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as e:
        return f"cannot read {name}/: {e.strerror or e}"
    if stat.S_ISLNK(st.st_mode):
        return f"{name}/ is a link"
    if not stat.S_ISDIR(st.st_mode):
        return f"{name}/ is not a folder"
    return st.st_dev, st.st_ino


def _open_folder(path: Path, ident: tuple[int, int]) -> int:
    """A descriptor of the folder as it was listed (not followed if it is a link now); OSError when it changed."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as e:
        raise OSError(f"refusing to delete in {path}: {e.strerror or e}") from e
    st = os.fstat(fd)
    if (st.st_dev, st.st_ino) != ident:
        os.close(fd)
        raise OSError(f"refusing to delete in {path}: it changed since the listing")
    return fd


def _data_remover(store, data_root: Path, ident: tuple[int, int], name: str, size: int) -> Callable[[], int]:
    def delete() -> int:
        if name in ("", ".", "..") or "/" in name:
            raise OSError(f"refusing to delete {name}")
        if name.casefold() in {pid.casefold() for pid in _installed(store)}:
            raise OSError("its plugin is now installed")  # installed since the listing: its data is in use
        fd = _open_folder(data_root, ident)  # every step below is relative to data/ as listed
        try:
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if not stat.S_ISDIR(st.st_mode):
                os.unlink(name, dir_fd=fd)  # a link goes as a link: what it points to is not ours
                return 0
            shutil.rmtree(name, dir_fd=fd)  # unlinks links inside, never follows them
            return size
        finally:
            os.close(fd)

    return delete


def _data_items(store, installed: dict[str, str | None]) -> list[Item] | str:
    """Data folders of plugins that are not installed, or why data/ is not cleaned through."""
    root = Path(store.data_root)
    ident = _own_folder(root, "data")
    if not isinstance(ident, tuple):
        return [] if ident is None else ident
    try:
        with os.scandir(root) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError:
        return []
    items = []
    ids = {pid.casefold() for pid in installed}  # data/DEV.T.W is data/dev.t.w on a case-insensitive disk
    for e in entries:
        if e.name.casefold() in ids:
            continue
        if e.is_symlink():
            items.append(Item(f"data/{e.name}", 0, _data_remover(store, root, ident, e.name, 0)))
        elif e.is_dir(follow_symlinks=False):
            size = _tree_bytes(Path(e.path))
            items.append(Item(f"data/{e.name}", size, _data_remover(store, root, ident, e.name, size)))
    return items


def _leftovers(store, ctx: _Ctx) -> Kind:
    kind = Kind("leftovers", header=_leftovers_header)
    try:
        installed = _installed(store)
    except Exception as e:
        kind.skipped = f"cannot read the plugin index: {_reason(e)}"
        return kind
    others = _others_installed(store, ctx.hub)
    used: list[str] = []
    if isinstance(others, str):
        images, why, (kept, kept_bytes) = [], others, (0, 0)
    else:
        images, why, (kept, kept_bytes) = _image_items(store, installed, ctx.run, others, used)
    kind.notes += used
    if why is not None:
        kind.notes.append(f"images: skipped: {why}")
        kind.failed_notes += 1
    if kept:
        kind.notes.append(
            f"{_count(kept, 'image')} built by another dock home or an older dock, {human(kept_bytes)}, kept"
        )
    data = _data_items(store, installed)
    if isinstance(data, str):
        kind.notes.append(f"data folders: skipped: {data}")
        kind.failed_notes += 1
        data = []
    kind.items = images + data
    return kind


# runs ---------------------------------------------------------------------------------------------------------------
def _lsize(path: Path) -> int:
    """Apparent size of a regular file (a link, a folder or nothing: 0)."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0
    return st.st_size if stat.S_ISREG(st.st_mode) else 0


def _job_label(job) -> str:
    return f"job {job.id}: {job.label or ' '.join(job.args)}"[:120]


def _run_size(runs: Runs, name: str) -> int:
    folder = runs.work(name)
    inside = _tree_bytes(folder) if folder.is_dir() and not folder.is_symlink() else 0
    return inside + _lsize(runs.record_path(name)) + _lsize(runs.lock_path(name))


class _JobDeleter:
    """Deletes every listed job of the runs kind in one Queue.remove_finished call, made at the first job item's
    delete; each job item then reads its own outcome. `only` is narrowed by the re-check after the prompt."""

    def __init__(self, q: Queue, runs: dict[int, str | None], before: float | None):
        self.q, self.runs, self.before = q, runs, before
        self.only = set(runs)
        self.result: tuple[set[int], set[str]] | None = None

    def outcome(self, job_id: int) -> tuple[bool, str | None]:
        """(deleted?, the run of that job that was busy and kept)."""
        if self.result is None:
            self.result = self.q.remove_finished(only=self.only, before=self.before)
        gone, busy = self.result
        run = self.runs.get(job_id)
        return job_id in gone, run if run in busy else None


def _job_remover(deleter: _JobDeleter, job_id: int, size: int) -> Callable[[], int]:
    def delete() -> int:
        deleted, busy = deleter.outcome(job_id)
        if not deleted:  # re-checked under the queue's lock
            raise OSError("no longer finished")
        if busy is not None:  # the job went; its run is being resumed or held: not freed
            raise OSError(f"deleted, but its run {busy} is busy and was kept")
        return size

    return delete


def _run_remover(runs: Runs, name: str, size: int) -> Callable[[], int]:
    def delete() -> int:
        if not runs.discard(name):
            raise OSError("busy or gone")
        return size

    return delete


def _runs_header(k: Kind) -> str:
    flows = sum(i.label.startswith("flow run ") for i in k.items)
    return f"{_count(flows, 'flow run')}, {_count(len(k.items) - flows, 'queue job')}"


def _runs(store, ctx: _Ctx) -> Kind:
    """Finished queue jobs (Queue.cleanable: no attempt still to come) and flow runs that are neither running nor
    referenced by any queue job, ended or changed before the cutoff (a run by its record's last change). A job's kept
    run goes with the last job that references it (Queue.remove_finished discards it once no remaining job does), and
    is counted there. Any job file that cannot be read skips the kind: its run could be taken for a free one."""
    kind = Kind("runs", header=_runs_header)
    home = Path(store.home)
    every: list = []
    runs = Runs(home) if (home / "flows").is_dir() else None
    if (home / "queue" / "jobs").is_dir():  # Queue() makes its folders: a home without a queue stays as it is
        q = Queue(home)
        try:
            every = q.jobs(strict=True)
        except UnreadableJob as e:
            kind.skipped = f"cannot read queue job {e.path.name}: {_reason(e.error)}"
            return kind
        fresh = set()
        if ctx.cutoff is not None and runs is not None:
            fresh = {j.run for j in every if j.run and _run_changed(runs, j.run, 0.0) >= ctx.cutoff}
        jobs = [j for j in q.cleanable(before=ctx.cutoff, jobs=every) if j.run not in fresh or not j.run]
        chosen = {j.id for j in jobs}
        held = {j.run for j in every if j.id not in chosen and j.run}
        last = {j.run: j.id for j in jobs if j.run}
        deleter = _JobDeleter(q, {j.id: j.run for j in jobs}, ctx.cutoff)
        ctx.job_deleter = deleter
        for j in sorted(jobs, key=lambda j: j.id):
            size = sum(_lsize(p) for p in (q._path(j.id), q.log_path(j.id), q.snapshot_path(j.id)))
            if j.run and runs is not None and j.run not in held and last[j.run] == j.id:
                size += _run_size(runs, j.run)
            kind.items.append(Item(_job_label(j), size, _job_remover(deleter, j.id, size), job=j.id))
    if runs is not None:
        referenced = {j.run for j in every if j.run}
        flows = []
        for r in sorted(runs.list(), key=lambda r: r.name):
            if r.status in ("running", "unreadable") or r.name in referenced:
                continue
            if ctx.cutoff is not None and _run_changed(runs, r.name, r.created) >= ctx.cutoff:
                continue
            size = _run_size(runs, r.name)
            flows.append(Item(f"flow run {r.name}", size, _run_remover(runs, r.name, size)))
        kind.items[:0] = flows  # flow runs first, then jobs by id
    return kind


def _run_changed(runs: Runs, name: str, default: float) -> float:
    """When a run last changed: its record's mtime, else `default`."""
    try:
        return os.lstat(runs.record_path(name)).st_mtime
    except OSError:
        return default


def _recheck_runs(store, ctx: _Ctx, kind: Kind) -> None:
    _recheck_by_label(_runs, store, ctx, kind)
    if ctx.job_deleter is not None:  # the one queue step deletes only the job items still listed
        ctx.job_deleter.only = {i.job for i in kind.items if i.job is not None}


# logs ---------------------------------------------------------------------------------------------------------------
def _log_remover(logs: Path, ident: tuple[int, int], name: str, size: int) -> Callable[[], int]:
    def delete() -> int:
        fd = _open_folder(logs, ident)  # logs/ as listed: one swapped for a link since then is refused
        try:
            if stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                raise OSError("now a folder")
            os.unlink(name, dir_fd=fd)  # a link goes as a link: what it points to is not ours
        finally:
            os.close(fd)
        return size

    return delete


def _starting_servers(home: Path) -> set[str]:
    """Plugin ids whose servers/<id>.lock is held now: a server is starting (its log is being written)."""
    out = set()
    try:
        with os.scandir(home / "servers") as it:
            names = [e.name for e in it if e.name.endswith(".lock")]
    except OSError:
        return out
    for name in names:
        try:
            fd = os.open(home / "servers" / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            out.add(name[: -len(".lock")])  # held (or cannot tell): as if starting
        finally:
            os.close(fd)
    return out


def _logs(store, ctx: _Ctx) -> Kind:
    """Files (and links) in <home>/logs, except the gateway's log and its rotated copies and the logs of live or
    starting servers (servers.json read strictly: a damaged one skips the kind), changed before the cutoff. A logs/
    that is a link is not cleaned through."""
    kind = Kind("logs", header=lambda k: _count(len(k.items), "file"))
    try:
        live = ctx.live_servers(store)
    except _Unreadable as e:
        kind.skipped = f"cannot read servers.json: {_reason(e)}"
        return kind
    logs = Path(store.logs_dir)
    ident = _own_folder(logs, "logs")
    if not isinstance(ident, tuple):
        kind.skipped = ident
        return kind
    try:
        with os.scandir(logs) as it:
            entries = sorted(it, key=lambda e: e.name)
    except OSError:
        return kind
    ids = set(map(str, live)) | _starting_servers(Path(store.home))
    busy = tuple(f"{pid}{sep}" for pid in ids for sep in (".", "-"))
    for e in entries:
        if e.name.startswith(GATEWAY_LOG) or e.name.startswith(busy):
            continue
        try:
            if not (e.is_symlink() or e.is_file(follow_symlinks=False)):
                continue
            st = e.stat(follow_symlinks=False)
        except OSError:
            continue
        if ctx.cutoff is not None and st.st_mtime >= ctx.cutoff:
            continue
        size = st.st_size if stat.S_ISREG(st.st_mode) else 0
        kind.items.append(Item(f"logs/{e.name}", size, _log_remover(logs, ident, e.name, size)))
    return kind


def _recheck_by_label(collect: Callable, store, ctx: _Ctx, kind: Kind) -> None:
    """Collect the kind again and keep only items listed before: a change meanwhile can drop one, never add one."""
    again = collect(store, ctx)
    if again.skipped is not None:
        kind.skipped, kind.items = again.skipped, []
        return
    shown = {i.label for i in kind.items}
    kind.items = [i for i in again.items if i.label in shown]


@dataclass
class _Ctx:
    hub: Path
    run: Callable
    live_servers: Callable
    gateway_shares_weights: Callable
    hub_items: set[tuple[str, str]] = field(default_factory=set)
    deleted_revisions: dict[str, set[str]] = field(default_factory=dict)
    applier: hubclean.Applier = field(init=False)
    cutoff: float | None = None  # --older-than: only runs, jobs and logs that ended or changed before this go
    job_deleter: _JobDeleter | None = None  # the runs kind's one queue step (from the latest listing)

    def __post_init__(self) -> None:
        self.applier = hubclean.Applier(self.hub)


COLLECT: dict[str, Callable] = {"weights": _weights, "runs": _runs, "logs": _logs, "leftovers": _leftovers}
RECHECK: dict[str, Callable] = {
    "weights": _recheck_weights,
    "runs": _recheck_runs,
    "logs": lambda store, ctx, kind: _recheck_by_label(_logs, store, ctx, kind),
}


# the run ------------------------------------------------------------------------------------------------------------
def _render(kinds: list[Kind]) -> list[str]:
    lines = []
    for k in kinds:
        if k.skipped is None and not k.items and not k.notes:
            continue  # nothing of this kind: a default run lists only what it found
        if k.skipped is not None:
            lines.append(f"{k.name}: skipped: {k.skipped}")
        else:
            counts = k.header(k) if k.header else _count(len(k.items), "item")
            lines.append(f"{k.name}: {counts}, {human(sum(i.size for i in k.items))}")
            for i in k.items[:SHOWN_PER_KIND]:
                lines.append(f"  {i.label}  {human(i.size) if i.size_known else 'size unknown'}")
            if len(k.items) > SHOWN_PER_KIND:
                lines.append(f"  … and {len(k.items) - SHOWN_PER_KIND} more")
        lines += [f"  {n}" for n in k.notes]
    return [_clean(ln) for ln in lines]


def _apply(kinds: list[Kind], out: Callable) -> int:
    total = failed = 0
    for k in kinds:
        if k.skipped is not None:
            out(_clean(f"{k.name}: skipped: {k.skipped}"))
            continue
        if not k.items:
            continue
        freed, failures = 0, []
        for i in k.items:
            try:
                freed += i.delete()
            except Exception as e:
                failures.append(f"{i.label}: {_reason(e)}")
        total += freed
        failed += len(failures)
        line = f"{k.name}: freed {human(freed)}"
        if failures:
            line += f", {len(failures)} failed: " + "; ".join(failures)
        out(_clean(line))
    out(f"freed {human(total)}" + (f", {failed} failed" if failed else ""))
    return failed


def cmd_clean(
    store,
    args: list[str],
    *,
    interactive: bool | None = None,
    ask: Callable[[str], str | None] | None = None,
    hub: Path | None = None,
    now: Callable[[], float] = time.time,
    run: Callable = run_bounded,
    live_servers: Callable | None = None,
    gateway_shares_weights: Callable | None = None,
    out: Callable = print,
    shell: bool = False,
) -> int:
    """0 when everything confirmed was deleted (or nothing to clean, or declined); 1 on any failure, skipped kind or
    no terminal to ask on; 2 for a usage error. `hub` defaults to weights.HUB, read at call time; `shell`: run from
    dock shell, which never asks."""
    parsed = _parse(args)
    if parsed is None:
        print(USAGE, file=sys.stderr, end="")
        return 2
    names, dry, yes, older = parsed
    ctx = _Ctx(
        Path(weights.HUB if hub is None else hub),
        run,
        live_servers or _live_servers,
        gateway_shares_weights or _gateway_shares_weights,
    )
    ctx.cutoff = None if older is None else now() - older
    kinds = [COLLECT[n](store, ctx) for n in names if n in COLLECT]
    troubled = any(k.skipped is not None for k in kinds) or any(k.failed_notes for k in kinds)
    if not any(k.items for k in kinds) and not troubled and not any(k.notes for k in kinds):
        out("nothing to clean")
        return 0
    for line in _render(kinds):
        out(line)
    if not any(k.items for k in kinds) or dry:
        return 1 if troubled else 0
    if not yes:
        if interactive is None:
            interactive = sys.stdin.isatty() and sys.stderr.isatty()
        if not interactive:
            _err(IN_SHELL if shell else NO_TERMINAL)
            return 1
        total = sum(i.size for k in kinds for i in k.items)
        try:
            answer = (ask or ask_stdin)(f"Delete these ({human(total)})? [y/N] ")
        except KeyboardInterrupt:
            _err("")
            return 130
        if answer is None or answer.strip().lower() not in ("y", "yes"):
            out("nothing deleted")
            return 0
    for k in kinds:
        if k.skipped is None and k.name in RECHECK:
            RECHECK[k.name](store, ctx, k)
    failed = _apply(kinds, out)
    if ctx.deleted_revisions:
        try:
            hubpins.forget_seen(ctx.hub, store.home, ctx.deleted_revisions)
        except OSError as e:
            _err(f"dock: clean: could not update this home's pinned-weights record: {_reason(e)}")
    if ctx.applier.deleted:
        try:
            weights.Verified(store).forget(ctx.applier.deleted)
        except OSError as e:
            _err(f"dock: clean: could not update the verified-weights memo: {_reason(e)}")
    return 1 if failed or troubled or any(k.skipped is not None for k in kinds) else 0
