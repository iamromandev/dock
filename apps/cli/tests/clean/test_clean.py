"""dock clean: what dock uses on disk, by kind and size, deleted once confirmed (phase 1: weights, leftovers)."""

import json
import os

import pytest
from hostkit import hubpins
from cleankit import (
    C1,
    C2,
    C3,
    ONLY2,
    FakeRuntime,
    SHARED,
    clean_a,
    clean_blob,
    clean_hf_repo,
    clean_index,
    clean_plugin,
    clean_record,
    clean_repo_dir,
    clean_store,
    clean_tree,
    live_entry,
    no_ask,
    run_clean,
)

IMAGES = [
    "dock/dev.t.w:1.0.0",
    "dock/dev.t.w:0.9.0",
    "dock/dev.t.gone:2.0",
    "dock-host/app:1",
    "<none>:<none>",
    "dock/dev.t.w:<none>",
]


@pytest.fixture
def env(tmp_path):
    """(store, hub) with dev.t.w pinning org/a at C1 (and this home's record saying it pinned C2 before), org/a
    holding C1 + C2, and other/z used by no plugin."""
    store = clean_store(tmp_path)
    hub = tmp_path / "hub"
    clean_plugin(store, tmp_path, "dev.t.w", {"org/a": C1})
    clean_record(hub, store.home, {"org/a": {C1, C2}})
    clean_a(hub)
    clean_hf_repo(hub, "other/z", {C1: {"z.bin": b"z" * 300}})
    return store, hub


def _all(store, hub):
    return clean_tree(store.home, hub)


# usage --------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "args",
    [
        ["bogus"],
        ["--yes", "--yes"],
        ["-y", "--yes"],
        ["--dry-run", "--dry-run"],
        ["--older-than", "3w"],
        ["weights", "leftovers", "--older-than", "7d"],
        ["--older-than", "7"],
        ["--older-than"],
    ],
)
def test_bad_arguments_exit_2_with_usage_and_change_nothing(env, capsys, args):
    # bug: an unknown kind, a repeated flag, a bad age, or --older-than with only kinds it does not apply to is
    # accepted (and something is deleted)
    store, hub = env
    before = _all(store, hub)
    code, lines = run_clean(store, hub, args)
    assert code == 2
    assert "usage: dock clean" in capsys.readouterr().err
    assert lines == []
    assert _all(store, hub) == before


# weights ------------------------------------------------------------------------------------------------------------
def test_dry_run_lists_the_unpinned_revision_and_the_kept_repo_and_changes_nothing(env):
    # bug: --dry-run deletes or asks, or the header miscounts (the shared blob counted, the kept repo not shown)
    store, hub = env
    before = _all(store, hub)
    code, lines = run_clean(store, hub, ["weights", "--dry-run"])
    assert code == 0
    assert lines == [
        "weights: 1 revision of 1 repo, 77 B",
        f"  org/a @ {C2[:8]}  77 B",
        "  1 repo not used by dock plugins, 300 B, kept",
    ]
    assert _all(store, hub) == before


def test_answering_no_deletes_nothing_and_exits_0(env):
    # bug: anything but y deletes, or declining is reported as a failure
    store, hub = env
    before = _all(store, hub)
    asked = []
    code, lines = run_clean(store, hub, ["weights"], ask=lambda q: asked.append(q) or "n\n")
    assert (code, lines[-1]) == (0, "nothing deleted")
    assert asked == ["Delete these (77 B)? [y/N] "]
    assert _all(store, hub) == before


def test_answering_yes_deletes_the_unpinned_revision_and_reports_what_was_freed(env):
    # bug: the pinned revision, the shared blob or the unused repo goes, or the freed size is wrong
    store, hub = env
    root = clean_repo_dir(hub, "org/a")
    z = clean_tree(clean_repo_dir(hub, "other/z"))
    code, lines = run_clean(store, hub, ["weights"], ask=lambda q: "y\n")
    assert code == 0
    assert lines[-2:] == ["weights: freed 77 B", "freed 77 B"]
    assert not (root / "snapshots" / C2).exists() and not clean_blob(hub, "org/a", ONLY2).exists()
    assert not (root / "refs" / "main").exists()
    assert (root / "snapshots" / C1 / "w.bin").read_bytes() == SHARED
    assert clean_tree(clean_repo_dir(hub, "other/z")) == z
    (rec,) = hubpins.read_all(hub)
    assert (rec.pinned, rec.seen) == ({"org/a": {C1}}, {"org/a": {C1}})


def test_an_empty_home_has_nothing_to_clean(tmp_path):
    # bug: an empty home asks a question, crashes on a missing hub, or exits 1
    store = clean_store(tmp_path)
    code, lines = run_clean(store, tmp_path / "no-hub")
    assert (code, lines) == (0, ["nothing to clean"])


@pytest.mark.parametrize("why", ["server", "gateway"])
def test_weights_are_skipped_while_servers_or_a_weights_sharing_gateway_run(env, why):
    # bug: weights a running server (or a peer through the gateway) may be reading are deleted, or the skip stops
    # the other kinds too
    store, hub = env
    (store.data_root / "dev.t.gone").mkdir()
    seams = (
        {"live_servers": lambda s: {"dev.t.w": {"pid": 1}}}
        if why == "server"
        else {"gateway_shares_weights": lambda s: True}
    )
    before = clean_tree(hub)
    code, lines = run_clean(store, hub, ["--yes"], **seams)
    assert code == 1
    reason = (
        "plugin servers are running (dev.t.w)" if why == "server" else "the mesh gateway is sharing weights"
    )
    assert lines[0] == f"weights: skipped: {reason}"
    assert clean_tree(hub) == before
    assert not (store.data_root / "dev.t.gone").exists()


def test_deleted_blobs_leave_the_verified_memo_and_the_others_stay(env):
    # bug: the memo keeps entries of deleted files, or forgets the pinned revision's verified blobs
    store, hub = env
    memo_path = store.home / "mesh" / "weights-verified.json"
    memo_path.parent.mkdir()
    b1, b2 = (str(clean_blob(hub, "org/a", c).resolve()) for c in (SHARED, ONLY2))
    plain = (
        clean_repo_dir(hub, "org/a") / "snapshots" / C2 / "plain.txt"
    )  # a regular file, not a link to a blob
    plain.write_text("p")
    memo = {
        b1: [150, 1, "x"],
        b2: [77, 1, "y"],
        str(plain.resolve()): [1, 1, "p"],
        "/elsewhere/f": [1, 1, "z"],
    }
    memo_path.write_text(json.dumps(memo))
    code, _ = run_clean(store, hub, ["weights", "--yes"])
    assert code == 0
    assert set(json.loads(memo_path.read_text())) == {b1, "/elsewhere/f"}


def test_without_a_terminal_or_yes_it_lists_deletes_nothing_and_exits_1(env, capsys):
    # bug: a script (no terminal) deletes without --yes, or reports success
    store, hub = env
    before = _all(store, hub)
    code, lines = run_clean(store, hub, ["weights"], interactive=False)
    assert code == 1
    assert lines[0] == "weights: 1 revision of 1 repo, 77 B"
    assert "rerun with --yes" in capsys.readouterr().err
    assert _all(store, hub) == before


def test_an_unreadable_plugin_skips_weights(env):
    # bug: a plugin whose lock cannot be read has its pinned revisions treated as unpinned and deleted
    store, hub = env
    clean_index(store, "dev.t.gone", {"version": "1.0.0", "path": str(store.home / "missing")})
    before = clean_tree(hub)
    code, lines = run_clean(store, hub, ["weights", "--yes"])
    assert code == 1
    assert lines[0].startswith("weights: skipped: cannot read dev.t.gone's weights lock: ")
    assert clean_tree(hub) == before


@pytest.mark.parametrize("change", ["pin", "server"])
def test_pins_and_servers_are_checked_again_after_the_answer(env, tmp_path, change):
    # bug: a plugin installed (pinning C2) or a server started while the prompt waited does not stop the delete
    store, hub = env

    def answer(question):
        if change == "pin":
            clean_plugin(store, tmp_path, "dev.t.new", {"org/a": C2})
        else:
            live["dev.t.w"] = {"pid": 1}
        return "y"

    live: dict = {}
    before = clean_tree(hub)
    code, lines = run_clean(store, hub, ["weights"], ask=answer, live_servers=lambda s: dict(live))
    assert lines[0] == "weights: 1 revision of 1 repo, 77 B"
    assert clean_tree(hub) == before
    if change == "server":
        assert code == 1 and "weights: skipped: plugin servers are running (dev.t.w)" in lines
    else:
        assert code == 0


def test_the_check_after_the_answer_never_adds_a_revision(env, tmp_path):
    # bug: the re-check rebuilds the plan and deletes a revision another home unpinned while the prompt waited,
    # although the user was never shown it
    store, hub = env
    other = tmp_path / "other-home"
    other.mkdir()
    clean_hf_repo(hub, "org/a", {C3: {"c.bin": b"c" * 5}})
    clean_record(hub, other, {"org/a": {C3}})

    def answer(question):
        clean_record(hub, other, {}, seen={"org/a": {C3}})
        return "y"

    code, lines = run_clean(store, hub, ["weights"], ask=answer)
    assert lines[0] == "weights: 1 revision of 1 repo, 77 B"
    assert (code, lines[-1]) == (0, "freed 77 B")
    assert (clean_repo_dir(hub, "org/a") / "snapshots" / C3 / "c.bin").read_bytes() == b"c" * 5


def test_revisions_dock_has_no_record_of_are_kept_and_counted_in_one_note(env):
    # bug: a revision downloaded before dock kept records (or by another tool) is deleted
    store, hub = env
    clean_hf_repo(hub, "org/a", {C3: {"c.bin": b"c" * 40}})
    code, lines = run_clean(store, hub, ["weights", "--dry-run"])
    assert code == 0
    assert lines[:2] == ["weights: 1 revision of 1 repo, 77 B", f"  org/a @ {C2[:8]}  77 B"]
    assert "  1 revision dock has no record of, 40 B, kept" in lines


@pytest.mark.parametrize("other", ["live home", "damaged record"])
def test_other_dock_homes_records_protect_their_pins(env, tmp_path, other):
    # bug: cleaning one dock home deletes a revision another home's plugins pin (they share the HF cache), or a
    # damaged record is read as "pins nothing" (a missing home's record: tests/cleansafety)
    store, hub = env
    home = tmp_path / "other-home"
    clean_record(hub, home, {"org/a": {C2}})
    if other == "live home":
        home.mkdir()
    if other == "damaged record":
        hubpins.record_path(hub, home).write_text("{broken")
    before = clean_tree(hub)
    code, lines = run_clean(store, hub, ["weights", "--dry-run"])
    if other == "live home":
        assert (code, lines) == (
            0,
            ["weights: 0 revisions of 0 repos, 0 B", "  1 repo not used by dock plugins, 300 B, kept"],
        )
    else:
        assert code == 1 and lines[0].startswith("weights: skipped: ") and "damaged" in lines[0]
    assert clean_tree(hub) == before


@pytest.mark.parametrize("state", ["server", "gateway", "other home's server", "damaged servers.json"])
def test_the_real_safety_check_reads_every_recorded_homes_servers_and_gateway(env, tmp_path, state):
    # bug: the default check is not wired (or reads only this home, or reads a damaged servers.json as "no servers"),
    # so weights a running server or a weights-sharing gateway may be reading are deleted
    store, hub = env
    home = store.home
    if state == "other home's server":
        home = tmp_path / "other-home"
        home.mkdir()
        clean_record(hub, home, {})
    if state == "gateway":
        from hostkit.pidstart import fingerprint

        (home / "mesh").mkdir(exist_ok=True)
        serve = {
            "pid": os.getpid(),
            "lstart": fingerprint(os.getpid()),
            "port": 1,
            "servers": [],
            "started": 0.0,
        }
        (home / "mesh" / "serve.json").write_text(json.dumps(serve))
        (home / "mesh" / "share.json").write_text(json.dumps({"weights": True}))
    elif state == "damaged servers.json":
        (home / "servers.json").write_text("{not json")
    else:
        (home / "servers.json").write_text(json.dumps({"dev.t.w": live_entry()}))
    before = clean_tree(hub)
    code, lines = run_clean(store, hub, ["weights", "--yes"], live_servers=None, gateway_shares_weights=None)
    assert code == 1
    assert lines[0].startswith(
        {
            "server": "weights: skipped: plugin servers are running (dev.t.w)",
            "gateway": "weights: skipped: the mesh gateway is sharing weights",
            "other home's server": f"weights: skipped: plugin servers are running in {home.resolve()} (dev.t.w)",
            "damaged servers.json": "weights: skipped: cannot read servers.json: ",
        }[state]
    )
    assert clean_tree(hub) == before


def test_without_a_terminal_seam_a_test_run_is_not_a_terminal_and_only_lists(env, capsys):
    # bug: the default terminal check is wrong (e.g. only stdin), so a script's run asks or deletes without --yes
    store, hub = env
    before = _all(store, hub)
    code, lines = run_clean(store, hub, ["weights"], interactive=None)
    assert code == 1 and lines[0] == "weights: 1 revision of 1 repo, 77 B"
    assert "rerun with --yes" in capsys.readouterr().err
    assert _all(store, hub) == before


def test_a_long_list_shows_ten_items_and_how_many_more(tmp_path):
    # bug: hundreds of revisions flood the screen, or the hidden ones are not counted
    store = clean_store(tmp_path)
    hub = tmp_path / "hub"
    clean_plugin(store, tmp_path, "dev.t.w", {"org/a": C1})
    revs = {f"{i:040x}": {"w.bin": b"%d" % i} for i in range(2, 14)}
    clean_hf_repo(hub, "org/a", {C1: {"w.bin": SHARED}} | revs)
    clean_record(hub, store.home, {"org/a": {C1, *revs}})
    code, lines = run_clean(store, hub, ["weights", "--dry-run"])
    assert lines[0] == "weights: 12 revisions of 1 repo, 16 B"
    assert len([ln for ln in lines if ln.startswith("  org/a @ ")]) == 10
    assert lines[11] == "  … and 2 more"


def test_hostile_ids_are_printed_sanitized(env):
    # bug: a plugin id or server id with terminal escapes is printed raw and drives the terminal
    store, hub = env
    clean_index(store, "dev.\x1b[31mevil", {"version": "1", "path": str(store.home / "nope")})
    (store.data_root / "old\x1b[2Jdata").mkdir()
    rt = FakeRuntime(
        images=["dock/ev\x1b[1mil:1", "dock/x:1"],
        home=store.home,
        labels={"dock/x:1": "\x1b[2J\n\x1b]0;t\x07"},
    )
    code, lines = run_clean(store, hub, ["--dry-run"], run=rt)
    assert any(ln.startswith("  data/old") for ln in lines) and any(
        ln.startswith("  dock/ev") for ln in lines
    )
    assert "  1 image built by another dock home or an older dock, 1 kB, kept" in lines
    code2, lines2 = run_clean(
        store, hub, ["weights", "--dry-run"], live_servers=lambda s: {"x\x1b]0;t\x07": {}}
    )
    assert lines and lines2
    assert not any("\x1b" in ln or "\x07" in ln for ln in lines + lines2)


# wiring -------------------------------------------------------------------------------------------------------------
def test_shell_clean_lists_with_dry_run_and_never_asks_inside_the_shell(env, capsys):
    # bug: /clean is unknown in the shell, or it prompts inside the shell's input loop (or deletes without --yes)
    from unittest import mock

    from src.commands.shell import Shell

    store, hub = env
    shell = Shell(store, mock.Mock())
    shell.clean_seams = {
        "hub": hub,
        "run": FakeRuntime(),
        "live_servers": lambda s: {},
        "gateway_shares_weights": lambda s: False,
        "ask": no_ask,
    }
    before = _all(store, hub)
    shell.run_line("/clean --dry-run")
    shell.run_line("clean weights")
    out, err = capsys.readouterr()
    assert out.splitlines().count("weights: 1 revision of 1 repo, 77 B") == 2
    assert "lists only in the shell; rerun with --yes" in err and "needs a terminal" not in err
    assert "unknown command" not in err
    assert _all(store, hub) == before


def test_main_dispatches_clean_help_lists_it_and_in_out_are_said_to_be_ignored(tmp_path, monkeypatch, capsys):
    # bug: `dock clean` falls through to the plugin lookup, help does not mention it, or --in/--out are silently
    # taken (or block it) although clean has no use for them
    from src.main import main

    monkeypatch.setenv("DOCK_HOME", str(tmp_path / "home"))
    assert main(["help"]) == 0
    assert (
        "clean [weights|runs|logs|leftovers ...] [--dry-run] [--yes] [--older-than" in capsys.readouterr().out
    )
    assert main(["clean", "bogus"]) == 2
    assert "usage: dock clean" in capsys.readouterr().err
    assert main(["--in", str(tmp_path), "clean", "bogus"]) == 2
    assert "dock: clean ignores --in/--out" in capsys.readouterr().err


def test_a_dock_subprocess_records_pins_under_the_test_hub_not_the_real_cache(tmp_path):
    # bug: a test that runs dock as a subprocess (where no monkeypatch applies) writes into ~/.cache/huggingface
    import subprocess
    import sys
    from pathlib import Path

    test_hub = Path(os.environ["DOCK_HF_HUB"])
    src = clean_plugin(clean_store(tmp_path / "src-home"), tmp_path, "dev.t.sub", {"org/a": C1})
    store = clean_store(tmp_path)
    env = os.environ | {"DOCK_HOME": str(store.home)}
    done = subprocess.run(
        [sys.executable, "-m", "src", "plugin", "install", str(src)],
        cwd=Path(__file__).resolve().parents[2],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    assert done.returncode == 0, done.stderr
    assert hubpins.record_path(test_hub, store.home).is_file()


def test_installing_and_removing_a_plugin_records_its_pins_beside_the_hub(tmp_path, scratch_hub):
    # bug: install/remove do not refresh the record, so other homes delete a new pin, or a removed plugin's revision
    # is never cleanable
    from src import main as cli

    store = clean_store(tmp_path)
    src = clean_plugin(clean_store(tmp_path / "src-home"), tmp_path, "dev.t.w", {"org/a": C1})
    assert cli.install_from(store, src) == 0
    assert [r.pinned for r in hubpins.read_all(scratch_hub)] == [{"org/a": {C1}}]
    assert cli.cmd_plugin(store, ["remove", "dev.t.w"]) == 0
    (rec,) = hubpins.read_all(scratch_hub)
    assert (rec.pinned, rec.seen) == ({}, {"org/a": {C1}})


# leftovers ----------------------------------------------------------------------------------------------------------
def test_dry_run_lists_this_homes_images_of_removed_plugins_and_old_versions_only(env):
    # bug: the installed version's image, another tool's image or an untagged one is offered; a bad size crashes;
    # an image another dock home built (or an unlabeled one, or one whose label only has this home on a later line)
    # is offered, so cleaning one home deletes another home's images
    store, hub = env
    home = str(store.home.resolve())
    rt = FakeRuntime(
        images=IMAGES + ["dock/dev.t.other:1", "dock/dev.t.old:1", "dock/dev.t.pod:1", "dock/dev.t.sly:1"],
        sizes={
            "dock/dev.t.w:0.9.0": "2000",
            "dock/dev.t.gone:2.0": "n/a",
            "dock/dev.t.other:1": "3000",
            "dock/dev.t.old:1": "n/a",
        },
        home=store.home,
        labels={
            "dock/dev.t.other:1": "/elsewhere/.dock",
            "dock/dev.t.old:1": "",
            "dock/dev.t.pod:1": "<no value>",
            "dock/dev.t.sly:1": f"/elsewhere\n{home}",
        },
    )
    code, lines = run_clean(store, hub, ["leftovers", "--dry-run"], run=rt)
    assert code == 0
    assert lines == [
        "leftovers: 2 images, 0 data folders, 2 kB",
        "  dock/dev.t.w:0.9.0  2 kB",
        "  dock/dev.t.gone:2.0  size unknown",
        "  4 images built by another dock home or an older dock, 5 kB, kept",
    ]
    assert rt.calls[0][1:] == ["image", "ls", "--format", "{{.Repository}}:{{.Tag}}"]
    assert rt.calls[1][1:] == [
        "image",
        "inspect",
        "--format",
        '{{.ID}} {{.Size}} {{index .Config.Labels "dev.dock.home"}}',
        "dock/dev.t.w:1.0.0",
    ]
    assert not [c for c in rt.calls if c[1:3] == ["image", "rm"]]


def test_an_image_whose_home_label_changed_after_the_listing_is_not_removed(env):
    # bug: the label is only read when listing, so an image retagged by another dock home meanwhile is deleted
    store, hub = env
    home = str(store.home.resolve())
    rt = FakeRuntime(
        images=["dock/dev.t.gone:2.0", "dock/dev.t.w:0.9.0"],
        home=store.home,
        labels={"dock/dev.t.gone:2.0": [home, "/elsewhere/.dock"]},
    )
    code, lines = run_clean(store, hub, ["leftovers", "--yes"], run=rt)
    assert code == 1
    assert [c[1:] for c in rt.calls if c[1:3] == ["image", "rm"]] == [["image", "rm", "dock/dev.t.w:0.9.0"]]
    assert lines[-2:] == [
        "leftovers: freed 1 kB, 1 failed: dock/dev.t.gone:2.0: no longer this dock home's image",
        "freed 1 kB, 1 failed",
    ]


def test_images_are_removed_without_force_and_an_image_in_use_fails_with_exit_1(env):
    # bug: `image rm -f` kills a container's image, or a refused removal is reported as freed with exit 0
    store, hub = env
    rt = FakeRuntime(
        images=IMAGES,
        sizes={"dock/dev.t.w:0.9.0": "2000", "dock/dev.t.gone:2.0": "500"},
        rm={"dock/dev.t.gone:2.0": (1, "Error: image is being used by a container\nmore\n")},
        home=store.home,
    )
    code, lines = run_clean(store, hub, ["leftovers", "--yes"], run=rt)
    assert code == 1
    rms = [c for c in rt.calls if c[1:3] == ["image", "rm"]]
    assert [c[1:] for c in rms] == [
        ["image", "rm", "dock/dev.t.w:0.9.0"],
        ["image", "rm", "dock/dev.t.gone:2.0"],
    ]
    assert lines[-2:] == [
        "leftovers: freed 2 kB, 1 failed: dock/dev.t.gone:2.0: Error: image is being used by a container",
        "freed 2 kB, 1 failed",
    ]


def test_data_folders_of_removed_plugins_go_installed_ones_stay_and_links_are_not_followed(env, tmp_path):
    # bug: an installed plugin's data goes, or a link (the entry itself or one inside) is followed out of data/
    store, hub = env
    outside = tmp_path / "user"
    (outside / "d").mkdir(parents=True)
    (outside / "d" / "f.txt").write_text("mine")
    (store.data_root / "dev.t.w").mkdir()
    (store.data_root / "dev.t.w" / "keep.db").write_bytes(b"k" * 10)
    gone = store.data_root / "dev.t.gone"
    (gone / "sub").mkdir(parents=True)
    (gone / "sub" / "cache.bin").write_bytes(b"c" * 1500)
    (gone / "out").symlink_to(outside / "d")
    (store.data_root / "dev.t.link").symlink_to(outside)
    before = clean_tree(outside, store.data_root / "dev.t.w")
    code, lines = run_clean(store, hub, ["leftovers", "--yes"])
    assert code == 0
    assert "  data/dev.t.gone  2 kB" in lines
    assert "  data/dev.t.link  0 B" in lines
    assert not gone.exists() and not (store.data_root / "dev.t.link").is_symlink()
    assert clean_tree(outside, store.data_root / "dev.t.w") == before


@pytest.mark.parametrize("problem", ["missing", "silent"])
def test_a_missing_or_silent_runtime_skips_images_and_still_cleans_data_folders(tmp_path, problem):
    # bug: no runtime crashes the command or stops the data folders being cleaned, or exits 0 as if all was done
    store = clean_store(tmp_path, runtime=str(tmp_path / "no" / "docker") if problem == "missing" else None)
    (store.data_root / "dev.t.gone").mkdir()
    rt = FakeRuntime(fail=TimeoutError("no answer in 30 s"))
    code, lines = run_clean(store, tmp_path / "hub", ["leftovers", "--yes"], run=rt)
    assert code == 1
    note = next(ln for ln in lines if ln.startswith("  images: skipped: "))
    assert ("not found" in note) if problem == "missing" else note.endswith("docker: no answer in 30 s")
    assert not (store.data_root / "dev.t.gone").exists()


def test_without_a_kind_every_kind_is_listed_then_cleaned_with_a_total(env):
    # bug: a kind is left out of the default run, or the total is not the sum of the kinds
    store, hub = env
    (store.data_root / "dev.t.gone").mkdir()
    (store.data_root / "dev.t.gone" / "f").write_bytes(b"f" * 23)
    rt = FakeRuntime(images=["dock/dev.t.gone:2.0"], sizes={"dock/dev.t.gone:2.0": "900"}, home=store.home)
    code, lines = run_clean(store, hub, [], run=rt, ask=lambda q: "yes")
    assert code == 0
    assert [ln for ln in lines if not ln.startswith("  ")] == [
        "weights: 1 revision of 1 repo, 77 B",
        "leftovers: 1 image, 1 data folder, 923 B",
        "weights: freed 77 B",
        "leftovers: freed 923 B",
        "freed 1 kB",
    ]


def test_a_data_folder_named_for_an_installed_plugin_in_any_case_or_installed_meanwhile_stays(env, tmp_path):
    # bug: data/DEV.T.W (the same folder as data/dev.t.w on a case-insensitive disk) is deleted, or a plugin installed
    # while the prompt waited loses its data folder
    store, hub = env
    (store.data_root / "DEV.T.W").mkdir()
    (store.data_root / "DEV.T.W" / "db").write_text("keep")
    (store.data_root / "dev.t.new").mkdir()

    def answer(question):
        clean_plugin(store, tmp_path, "dev.t.new")
        return "y"

    code, lines = run_clean(store, hub, ["leftovers"], ask=answer)
    assert lines[0] == "leftovers: 0 images, 1 data folder, 0 B"
    assert code == 1 and "now installed" in lines[-2]
    assert (store.data_root / "DEV.T.W" / "db").read_text() == "keep"
    assert (store.data_root / "dev.t.new").is_dir()


def test_podman_local_images_named_localhost_dock_are_listed_and_matched(env):
    # bug: podman's `localhost/dock/<id>` names are ignored, so its leftovers are never cleaned (or the installed one
    # is offered)
    store, hub = env
    rt = FakeRuntime(
        images=["localhost/dock/dev.t.w:1.0.0", "localhost/dock/dev.t.gone:2.0"], home=store.home
    )
    code, lines = run_clean(store, hub, ["leftovers", "--yes"], run=rt)
    assert code == 0
    assert lines[:2] == ["leftovers: 1 image, 0 data folders, 1 kB", "  localhost/dock/dev.t.gone:2.0  1 kB"]
    assert [c[1:] for c in rt.calls if c[1:3] == ["image", "rm"]] == [
        ["image", "rm", "localhost/dock/dev.t.gone:2.0"]
    ]


def test_tags_sharing_an_image_id_count_its_size_once_and_only_when_its_last_tag_goes(env):
    # bug: an old tag of the installed image (same ID) is reported as freeing the whole image, or two tags of one
    # removed image count it twice
    store, hub = env
    rt = FakeRuntime(
        images=["dock/dev.t.w:1.0.0", "dock/dev.t.w:0.9.0", "dock/dev.t.gone:2.0", "dock/dev.t.gone:1.0"],
        sizes={"dock/dev.t.w:1.0.0": "2000", "dock/dev.t.w:0.9.0": "2000", "dock/dev.t.gone:2.0": "500"},
        ids={
            "dock/dev.t.w:1.0.0": "sha256:a",
            "dock/dev.t.w:0.9.0": "sha256:a",
            "dock/dev.t.gone:2.0": "sha256:b",
        }
        | {"dock/dev.t.gone:1.0": "sha256:b"},
        home=store.home,
    )
    rt.sizes["dock/dev.t.gone:1.0"] = "500"
    code, lines = run_clean(store, hub, ["leftovers", "--yes"], run=rt)
    assert code == 0
    assert lines[:4] == [
        "leftovers: 3 images, 0 data folders, 500 B",
        "  dock/dev.t.w:0.9.0  0 B",
        "  dock/dev.t.gone:2.0  0 B",
        "  dock/dev.t.gone:1.0  500 B",
    ]
    assert lines[-1] == "freed 500 B"
