"""hubclean: which revisions of the Hugging Face cache dock may delete, and deleting them without ever leaving the hub
or following a link."""

import json
import os
import shutil
import time
from pathlib import Path

import pytest
from hubkit import R1, R2, R3, hub_blob, hub_manifest, hub_repo_dir, hub_tree, make_repo
from hostkit import hubclean

B1, B2 = b"shared weights " * 10, b"only in r2 " * 7


@pytest.fixture
def hub(tmp_path) -> Path:
    h = tmp_path / "hub"
    h.mkdir()
    return h


def _pinned_and_unpinned(hub: Path) -> Path:
    return make_repo(
        hub,
        "org/a",
        {R1: {"w.bin": B1}, R2: {"w.bin": B1, "sub/extra.bin": B2}},
        refs={"main": R2},
    )


def test_plan_offers_the_unpinned_revision_with_only_the_blobs_it_alone_uses(hub):
    # bug: a blob the pinned revision still links to is offered, or its size is counted
    root = _pinned_and_unpinned(hub)
    p = hubclean.plan(hub, {"org/a": {R1}})
    (item,) = p.items
    assert (item.repo, item.revision, item.snapshot) == ("org/a", R2, root / "snapshots" / R2)
    assert item.blobs == (hub_blob(hub, "org/a", B2),)
    assert item.refs == (root / "refs" / "main",)
    assert item.size == len(B2)


def test_apply_removes_the_snapshot_its_blob_and_ref_and_keeps_the_pinned_revision(hub):
    # bug: the shared blob is deleted (breaking r1), or a ref naming the deleted revision is left dangling
    root = _pinned_and_unpinned(hub)
    (item,) = hubclean.plan(hub, {"org/a": {R1}}).items
    assert hubclean.apply(hub, item) == len(B2)
    assert not os.path.lexists(root / "snapshots" / R2)
    assert not hub_blob(hub, "org/a", B2).exists()
    assert not (root / "refs" / "main").exists()
    assert (root / "snapshots" / R1 / "w.bin").read_bytes() == B1


def test_a_repo_no_plugin_uses_is_kept_and_counted_and_a_missing_hub_is_empty(hub, tmp_path):
    # bug: a repo dock's plugins don't name is offered for deletion, or its size is not reported
    _pinned_and_unpinned(hub)
    make_repo(hub, "other/z", {R1: {"a.bin": b"z" * 300}, R2: {"a.bin": b"y" * 200}})
    before = hub_tree(hub_repo_dir(hub, "other/z"))
    p = hubclean.plan(hub, {"org/a": {R1}})
    assert [i.repo for i in p.items] == ["org/a"]
    assert (p.kept_repos, p.kept_bytes) == (1, 500)
    assert hub_tree(hub_repo_dir(hub, "other/z")) == before
    assert hubclean.plan(tmp_path / "nowhere", {"org/a": {R1}}) == hubclean.HubPlan((), 0, 0)


def test_a_blob_no_snapshot_links_to_is_left_alone(hub):
    # bug: every blob not linked from a kept revision is deleted, including orphans someone else wrote
    root = _pinned_and_unpinned(hub)
    orphan = root / "blobs" / ("f" * 64)
    orphan.write_bytes(b"orphan")
    (item,) = hubclean.plan(hub, {"org/a": {R1}}).items
    assert orphan not in item.blobs
    hubclean.apply(hub, item)
    assert orphan.read_bytes() == b"orphan"
    assert not (root / "snapshots" / R2).exists()


def test_a_blob_two_unpinned_revisions_share_is_counted_once_and_freed_with_the_last(hub):
    # bug: the shared blob's size is counted twice, or it is deleted while another snapshot still links to it
    root = make_repo(hub, "org/a", {R1: {"k.bin": b"k"}, R2: {"w.bin": B2}, R3: {"w.bin": B2}})
    items = hubclean.plan(hub, {"org/a": {R1}}).items
    assert sorted(i.revision for i in items) == [R2, R3]
    assert sum(i.size for i in items) == len(B2)
    first, second = items
    hubclean.apply(hub, first)
    assert hub_blob(hub, "org/a", B2).read_bytes() == B2
    assert (root / "snapshots" / second.revision / "w.bin").read_bytes() == B2
    hubclean.apply(hub, second)
    assert not hub_blob(hub, "org/a", B2).exists()


def test_apply_keeps_a_blob_a_snapshot_written_since_the_plan_links_to(hub):
    # bug: apply trusts the plan's blob list, so a revision downloaded meanwhile is left with a dangling link
    root = _pinned_and_unpinned(hub)
    (item,) = hubclean.plan(hub, {"org/a": {R1}}).items
    make_repo(hub, "org/a", {R3: {"x.bin": B2}})
    assert hubclean.apply(hub, item) == 0
    assert (root / "snapshots" / R3 / "x.bin").read_bytes() == B2


def test_links_out_of_the_hub_are_removed_as_links_and_never_followed(hub, tmp_path):
    # bug: deleting follows a link (to a file or a folder) and removes the user's files, or counts their size
    root = _pinned_and_unpinned(hub)
    outside = tmp_path / "user"
    (outside / "keep").mkdir(parents=True)
    (outside / "keep" / "doc.txt").write_text("mine")
    (outside / "big.bin").write_bytes(b"u" * 999)
    snap = root / "snapshots" / R2
    os.symlink(outside / "big.bin", snap / "out.bin")
    os.symlink(outside / "keep", snap / "outdir")
    before = hub_tree(outside)
    (item,) = hubclean.plan(hub, {"org/a": {R1}}).items
    assert item.size == len(B2)
    hubclean.apply(hub, item)
    assert not os.path.lexists(snap)
    assert hub_tree(outside) == before


@pytest.mark.parametrize(
    "where, message",
    [
        ("snapshot", "outside the hub"),
        ("blob", "outside the hub"),
        ("ref", "outside the hub"),
        ("other repo's blob", "not in its repo folder"),
    ],
)
def test_apply_refuses_any_path_outside_the_hub_or_its_repo(hub, tmp_path, where, message):
    # bug: a crafted or stale item makes apply unlink a file outside the hub, or another repo's blob in the hub
    root = _pinned_and_unpinned(hub)
    other = make_repo(hub, "org/b", {R1: {"o.bin": b"other"}})
    (item,) = hubclean.plan(hub, {"org/a": {R1}}).items
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "x").write_text(R2)
    changes = {
        "snapshot": {"snapshot": victim},
        "blob": {"blobs": (victim / "x",)},
        "ref": {"refs": (victim / "x",)},
        "other repo's blob": {"blobs": (hub_blob(hub, "org/b", b"other"),)},
    }[where]
    bad = hubclean.RevisionItem(**{**item.__dict__, **changes})
    assert other.is_dir()
    before = hub_tree(tmp_path)
    with pytest.raises(OSError, match=message):
        hubclean.apply(hub, bad)
    assert hub_tree(tmp_path) == before
    assert (root / "snapshots" / R2).is_dir()


def test_a_cache_of_10000_files_is_planned_in_under_3_seconds(hub):
    # bug: planning re-walks the repo per snapshot or per blob (quadratic) and stalls on a real cache
    files1 = {f"d{i % 50}/f{i}.bin": b"a%d" % i for i in range(5000)}
    files2 = {f"d{i % 50}/f{i}.bin": b"b%d" % i for i in range(5000)}
    make_repo(hub, "org/big", {R1: files1, R2: files2})
    t0 = time.monotonic()
    p = hubclean.plan(hub, {"org/big": {R1}})
    assert time.monotonic() - t0 < 3.0
    (item,) = p.items
    assert len(item.blobs) == 5000


def test_pins_of_collects_hf_revisions_from_every_lock_and_ignores_file_entries():
    # bug: a second plugin's pin of the same repo overwrites the first, or a `file` root is taken as a repo
    ms = [
        hub_manifest("dev.a", {"org/a": R1}, files=("cache",)),
        hub_manifest("dev.b", {"org/a": R2, "org/b": R3}),
        type("NoWeights", (), {"weights": None})(),
    ]
    assert hubclean.pins_of(ms) == {"org/a": {R1, R2}, "org/b": {R3}}


def test_pins_whose_names_differ_only_in_case_all_protect_the_one_folder(hub):
    # bug: on a case-insensitive disk `Org/A` and `org/a` are one folder, but only one plugin's pins are honoured, so
    # the other plugin's pinned revision (and its blobs) are deleted
    make_repo(hub, "Org/A", {R1: {"a.bin": b"a"}, R2: {"b.bin": b"b"}, R3: {"c.bin": b"c"}})
    p = hubclean.plan(hub, {"Org/A": {R1}, "org/a": {R2}})
    assert [i.revision for i in p.items] == [R3]


def _move_and_link(path: Path, elsewhere: Path) -> None:
    elsewhere.parent.mkdir(parents=True, exist_ok=True)
    path.rename(elsewhere)
    path.symlink_to(elsewhere)


@pytest.mark.parametrize(
    "part",
    ["repo", "snapshots", "blobs", "refs", "pinned snapshot, absolute", "pinned snapshot, to a sibling"],
)
def test_a_repo_with_a_linked_folder_part_or_pinned_snapshot_is_kept_and_apply_refuses_it(
    hub, tmp_path, part
):
    # bug: a linked folder (or a pinned revision whose snapshot is a link, to another disk or to the unpinned
    # sibling) lets the plan reach, and apply delete, files the pinned revision or another repo still uses; apply
    # trusts a plan made before the folder was swapped for a link
    root = _pinned_and_unpinned(hub)
    (item,) = hubclean.plan(hub, {"org/a": {R1}}).items
    if part == "pinned snapshot, to a sibling":
        shutil.rmtree(root / "snapshots" / R1)
        (root / "snapshots" / R1).symlink_to(R2)
        why = f"snapshots/{R1}"
    elif part == "pinned snapshot, absolute":
        _move_and_link(root / "snapshots" / R1, tmp_path / "elsewhere" / "r1")
        why = f"snapshots/{R1}"
    else:
        _move_and_link(root if part == "repo" else root / part, tmp_path / "elsewhere" / part)
        why = "its folder" if part == "repo" else part
    before = hub_tree(tmp_path / "elsewhere"), hub_tree(hub)
    p = hubclean.plan(hub, {"org/a": {R1}})
    assert (p.items, p.skipped) == ((), (f"org/a: {why} is a link",))
    with pytest.raises(OSError, match="is a link"):
        hubclean.apply(hub, item)
    assert (hub_tree(tmp_path / "elsewhere"), hub_tree(hub)) == before


def test_an_unpinned_snapshot_that_is_itself_a_link_is_removed_as_a_link(hub, tmp_path):
    # bug: a candidate snapshot that is a link is left behind (or followed and its target deleted)
    root = _pinned_and_unpinned(hub)
    target = tmp_path / "user-models"
    target.mkdir()
    (target / "mine.bin").write_bytes(b"m")
    os.symlink(target, root / "snapshots" / R3)
    items = {i.revision: i for i in hubclean.plan(hub, {"org/a": {R1}}).items}
    hubclean.Applier(hub, {i.snapshot for i in items.values()}).apply(items[R3])
    assert not os.path.lexists(root / "snapshots" / R3)
    assert (target / "mine.bin").read_bytes() == b"m"


def test_an_absolute_snapshot_link_to_a_blob_keeps_that_blob(hub):
    # bug: only relative link text is recognised, so a pinned revision linking a blob by absolute path loses it
    root = make_repo(hub, "org/a", {R1: {"k.bin": b"k"}, R2: {"w.bin": B2}})
    alias = (
        hub.parent / "alias"
    )  # the same hub reached by another path: link text alone does not name the blob
    alias.symlink_to(hub)
    blob = hub_blob(hub, "org/a", B2)
    (root / "snapshots" / R1 / "w.bin").symlink_to(alias / blob.relative_to(hub))
    (item,) = hubclean.plan(hub, {"org/a": {R1}}).items
    assert item.blobs == ()
    hubclean.apply(hub, item)
    assert (root / "snapshots" / R1 / "w.bin").read_bytes() == B2


def test_entries_in_snapshots_that_are_not_revision_folders_are_ignored(hub):
    # bug: a `.DS_Store` (or any stray file) under snapshots/ becomes an item whose delete fails, exit 1
    root = _pinned_and_unpinned(hub)
    (root / "snapshots" / ".DS_Store").write_bytes(b"finder")
    (root / "snapshots" / "notes").mkdir()
    assert [i.revision for i in hubclean.plan(hub, {"org/a": {R1}}).items] == [R2]


def test_a_ref_pointing_elsewhere_by_the_time_of_apply_is_kept(hub):
    # bug: apply removes refs from the plan without reading them again, dropping a ref moved to a kept revision
    root = _pinned_and_unpinned(hub)
    (item,) = hubclean.plan(hub, {"org/a": {R1}}).items
    (root / "refs" / "main").write_text(R1)
    hubclean.apply(hub, item)
    assert (root / "refs" / "main").read_text() == R1


def test_revisions_no_record_has_seen_are_kept_and_counted(hub):
    # bug: a revision downloaded before dock kept records (or by another tool) is deleted although dock never pinned it
    make_repo(hub, "org/a", {R1: {"k.bin": b"k"}, R2: {"w.bin": B2}, R3: {"x.bin": b"x" * 40}})
    p = hubclean.plan(hub, {"org/a": {R1}}, recorded={"org/a": {R1, R2}})
    assert [i.revision for i in p.items] == [R2]
    assert (p.unrecorded, p.unrecorded_bytes) == (1, 40)


def test_one_applier_walks_each_remaining_snapshot_once_per_run(hub, monkeypatch):
    # bug: every item re-walks all snapshots of its repo, which is quadratic on a cache with many revisions
    revs = [f"{i:040x}" for i in range(2, 8)]
    make_repo(hub, "org/a", {R1: {"k.bin": b"k"}} | {r: {"w.bin": r.encode()} for r in revs})
    items = hubclean.plan(hub, {"org/a": {R1}}).items
    walked = []
    real = hubclean._links
    monkeypatch.setattr(hubclean, "_links", lambda s, *a: walked.append(s) or real(s, *a))
    applier = hubclean.Applier(hub)
    for item in items:
        applier.apply(item)
    assert len(walked) <= len(revs) + 1


def test_the_applier_lists_every_regular_file_it_deleted(hub):
    # bug: only blobs are reported, so the verified memo keeps entries of regular files a snapshot held
    root = _pinned_and_unpinned(hub)
    (root / "snapshots" / R2 / "plain.txt").write_text("regular")
    (item,) = hubclean.plan(hub, {"org/a": {R1}}).items
    applier = hubclean.Applier(hub)
    applier.apply(item)
    assert sorted(applier.deleted) == sorted(
        [root / "snapshots" / R2 / "plain.txt", hub_blob(hub, "org/a", B2)]
    )


def test_verified_forget_drops_only_named_deleted_files_and_rewrites_only_on_change(tmp_path):
    # bug: forget drops memo entries it was not given (or of files still there), or rewrites an unchanged memo
    from hostkit.store import Store
    from hostkit.weights import Verified

    files = {n: tmp_path / "blobs" / n for n in ("gone", "here", "other")}
    files["here"].parent.mkdir()
    files["here"].write_bytes(b"x")
    store = Store(tmp_path / "dockhome")
    v = Verified(store)
    v.memo = {str(p.resolve()): [1, 1, "h"] for p in files.values()}
    v._save()
    v = Verified(store)
    v.forget([files["gone"], files["here"]])
    kept = {str(files["here"].resolve()), str(files["other"].resolve())}
    assert set(json.loads(v.path.read_text())) == kept
    assert v.path.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in v.path.parent.iterdir()] == [v.path.name]
    before = v.path.stat().st_ino, v.path.stat().st_mtime_ns
    v.forget([files["gone"], tmp_path / "never-memoized"])
    assert (v.path.stat().st_ino, v.path.stat().st_mtime_ns) == before
