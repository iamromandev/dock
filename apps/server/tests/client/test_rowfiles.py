"""Which files named in a plugin's rows the server confirms for the client to open."""

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.client.rowfiles import access, confirm


@pytest.fixture
def folders(tmp_path):
    """An in and an out folder, with files around them that a plugin must not reach."""
    base = tmp_path.resolve()
    in_dir, out_dir = base / "in", base / "out"
    for folder in (in_dir, out_dir, base / "in-other"):
        (folder / "sub").mkdir(parents=True)
    (base / "secret.txt").write_text("s")
    (base / "in-other" / "near.txt").write_text("n")
    (in_dir / "notes.md").write_text("in")
    (in_dir / "sub" / "deep.md").write_text("d")
    (out_dir / "notes.md").write_text("out")
    (out_dir / "made.txt").write_text("m")
    (in_dir / "leads-out").symlink_to(base / "secret.txt")
    (in_dir / "folder-out").symlink_to(base / "in-other")
    (in_dir / "stays").symlink_to(in_dir / "sub" / "deep.md")
    os.mkfifo(in_dir / "pipe")
    (in_dir / "loop").symlink_to(in_dir / "loop")
    return base, in_dir, out_dir


# AC14, NFR3. Bug caught (each name): the client is told to open a file outside the two folders, or something that is
# no file, or one bad name ends the run with a traceback.
@pytest.mark.parametrize(
    "name",
    [
        "/etc/hosts",
        "../secret.txt",
        "sub/../../secret.txt",
        "../in-other/near.txt",
        "leads-out",
        "folder-out/near.txt",
        "sub",
        ".",
        "",
        "pipe",
        "loop",
        "gone.md",
        "notes.md\x00.txt",
        "x" * 5000,
        "./" * 3000 + "notes.md",
        "\udcff",
    ],
    ids=ascii,
)
def test_a_name_that_is_no_file_inside_the_folders_is_not_confirmed(folders, name):
    _, in_dir, out_dir = folders
    assert confirm([name], [str(in_dir), str(out_dir)]) == [None]


# R17. Bug caught: a good file is refused, the answers are out of order, or the out folder wins over the in folder.
def test_a_file_inside_a_folder_is_confirmed_by_its_real_path(folders):
    _, in_dir, out_dir = folders
    names = ["notes.md", "sub/deep.md", "stays", "made.txt", "no", str(out_dir / "made.txt")]
    deep, made = str(in_dir / "sub" / "deep.md"), str(out_dir / "made.txt")
    assert confirm(names, [str(in_dir), str(out_dir)]) == [str(in_dir / "notes.md"), deep, deep, made, None, made]
    assert confirm(["notes.md"], []) == [None]


# NFR3. Bug caught: a folder that is itself reached by a link makes every file look as if it were outside it.
def test_a_folder_given_as_a_link_still_holds_its_files(folders):
    base, in_dir, out_dir = folders
    (base / "link").symlink_to(in_dir)
    manifest = SimpleNamespace(id="p", permissions=["fs:read:in"], app=APP)
    roots = access(manifest, [], SimpleNamespace(in_dir=base / "link", out_dir=out_dir))("p")["roots"]
    assert confirm(["notes.md"], roots) == [str(in_dir / "notes.md")]


# NFR3. Bug caught: a plugin that may write the out folder swaps a parent of the in folder below it for a link during
# the run, and the files of wherever the link leads are confirmed.
def test_a_folder_swapped_for_a_link_during_the_run_confirms_nothing_outside(tmp_path):
    out_dir = tmp_path.resolve() / "out"
    in_dir, outside = out_dir / "a" / "b", tmp_path.resolve() / "outside"
    in_dir.mkdir(parents=True)
    (outside / "b").mkdir(parents=True)
    (outside / "b" / "secret.txt").write_text("s")
    manifest = SimpleNamespace(id="p", permissions=["fs:read:in", "fs:write:cwd"], app=APP)
    granted = access(manifest, [], SimpleNamespace(in_dir=in_dir, out_dir=out_dir))
    (out_dir / "a").rename(out_dir / "old")
    (out_dir / "a").symlink_to(outside)
    names = ["secret.txt", str(outside / "b" / "secret.txt"), str(in_dir / "secret.txt")]
    assert confirm(names, granted("p")["roots"]) == [None, None, None]


APP = {"tabs": [{"table": "t", "click": {"open": "File"}, "buttons": []}]}
DIRS = SimpleNamespace(in_dir=Path("/in"), out_dir=Path("/out"))


# R17, NFR3. Bug caught: a plugin learns about files in a folder it has no permission for, another plugin of the run
# borrows the screen's plugin's folders, or a run with picked files opens the in folder.
@pytest.mark.parametrize(
    "permissions, plugin, picked, in_dir, roots",
    [
        ([], "p", [], "/in", []),
        (["network", "llm"], "p", [], "/in", []),
        (["fs:read:in"], "p", [], "/in", ["/in"]),
        (["fs:write:cwd"], "p", [], "/in", ["/out"]),
        (["fs:write:cwd", "fs:read:in"], "p", [], "/in", ["/in", "/out"]),
        (["fs:read:in"], "p", [], None, ["/out"]),
        (["fs:write:cwd", "fs:read:in"], "dev.dock.llm", [], "/in", None),
        (["fs:write:cwd", "fs:read:in"], "p", ["a file"], "/in", None),
    ],
)
def test_a_run_confirms_files_only_in_the_folders_of_its_plugin(permissions, plugin, picked, in_dir, roots):
    manifest = SimpleNamespace(id="p", permissions=permissions, app=APP)
    dirs = SimpleNamespace(in_dir=None if in_dir is None else Path(in_dir), out_dir=DIRS.out_dir)
    expected = {} if roots is None else {"opens": {"t": {"File"}}, "roots": roots}
    assert access(manifest, picked, dirs)(plugin) == expected
