import os
import unicodedata
from pathlib import Path

import pytest
from hostkit.inputs import InputSpec, UsageError
from hostkit.isolation import Picked
from hostkit.manifest import Command
from hostkit.store import Store

from src.client.picked import take

CMD = Command(
    "go",
    "",
    [InputSpec("video", "string"), InputSpec("subs", "string"), InputSpec("clips", "list"), InputSpec("note", "string")],
    [],
    {"fields": {n: {"widget": "file"} for n in ("video", "subs", "clips")} | {"note": {"label": "Note"}}},
)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "home")


@pytest.fixture
def folder(tmp_path):
    """Where the picked files are; its name must never show up in a message."""
    path = tmp_path / "secretfolder"
    path.mkdir()
    return path


def write(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    return str(path)


def refused(store, raw, inputs=None, enabled=True) -> str:
    with pytest.raises(UsageError) as e:
        take(raw, CMD, inputs, enabled, store)
    assert "secretfolder" not in str(e.value)
    return str(e.value)


# AC5
@pytest.mark.parametrize(
    "raw, inputs, enabled, reason",
    [
        ({"video": ["F"]}, None, False, "--pick-files"),
        ([], None, True, "picked must be"),
        ("F", None, True, "picked must be"),
        ({"video": "F"}, None, True, "picked must be"),
        ({"video": [1]}, None, True, "picked must be"),
        ({"nope": ["F"]}, None, True, "nope: "),
        ({"note": ["F"]}, None, True, "note: "),
        ({"video": ["F"]}, {"video": "a.mp4"}, True, "video: "),
        ({"video": []}, None, True, "video: needs exactly one file"),
        ({"video": ["F", "F"]}, None, True, "video: needs exactly one file"),
        ({"clips": []}, None, True, "clips: needs at least one file"),
        ({"clips": ["F"] * 100, "video": ["F"]}, None, True, "100"),
    ],
)
def test_a_choice_that_does_not_fit_the_command_is_refused(store, folder, raw, inputs, enabled, reason):
    # bug: a client reads files the owner did not allow, or through an input whose author did not ask for a file
    file = write(folder / "a.mp4")
    if isinstance(raw, dict):
        raw = {k: [file if p == "F" else p for p in v] if isinstance(v, list) else v for k, v in raw.items()}
    assert reason in refused(store, raw, inputs, enabled)


@pytest.mark.parametrize("raw", [None, {}])
def test_no_choice_adds_nothing_with_the_option_off(store, raw):
    # bug: a client that always sends the key cannot run anything on a server without the option
    assert take(raw, CMD, {}, False, store) == ({}, [])


def test_100_files_are_accepted(store, folder):
    # bug: the limit is one off
    names, files = take({"clips": [write(folder / "a.mp4")] * 100}, CMD, None, True, store)
    assert len(names["clips"]) == len(files) == len({f.name for f in files}) == 100


# AC6
def test_a_path_that_is_no_readable_file_is_refused_by_name_and_reason(store, folder):
    # bug: a folder or the server's token is handed over, a FIFO blocks the server, or the message tells the folder
    (folder / "dir").mkdir()
    os.mkfifo(folder / "fifo")
    os.chmod(write(folder / "locked"), 0)
    write(store.home / "config.toml")
    (folder / "token").symlink_to(store.home / "config.toml")
    (store.home / "out").symlink_to(write(folder / "a.mp4"))
    (folder / "broken").symlink_to(folder / "gone")
    write(folder / "end ")
    write(folder / "wide\u2003")
    (folder / "ends").symlink_to(folder / "end ")
    (folder / "clean").symlink_to(write(folder / "sub\n" / "b.mp4"))
    space = "has a name or path that ends in a space"
    control = "has a name or path with a character that cannot be used"
    cases = [
        (folder / "missing", "missing: no such file"),
        (folder / "broken", "broken: no such file"),
        (folder / "a.mp4" / "x", "x: no such file"),
        (folder / "dir", "dir: not a file"),
        (folder / "fifo", "fifo: not a file"),
        (folder / "locked", "locked: cannot be read"),
        (store.home / "config.toml", "config.toml: is in dock's own folder"),
        (folder / "token", "token: is in dock's own folder"),
        (store.home / "out", "out: is in dock's own folder"),
        (folder / "end ", f"end : {space}"),
        (folder / "wide\u2003", f"wide\u2003: {space}"),
        (folder / "ends", f"ends: {space}"),
        (folder / "a\nb", f"a\ufffdb: {control}"),
        (folder / "a\udcff", f"a\ufffd: {control}"),
        (folder / "a\x00", f"a\ufffd: {control}"),
        (folder / "sub\n" / "b.mp4", f"b.mp4: {control}"),
        (folder / "clean", f"clean: {control}"),
        ("secretfolder/a.mp4", "a.mp4: is not an absolute path"),
    ]
    assert [refused(store, {"video": [str(path)]}) for path, _ in cases] == [f"video: {m}" for _, m in cases]


def test_a_file_named_by_its_number_is_refused(store, folder):
    # bug: macOS opens /.vol/<device>/<inode>, so the server's token is picked by a path that does not show its folder
    info = os.stat(write(store.home / "config.toml"))
    number = f"{info.st_dev}/{info.st_ino}"
    (folder / "link").symlink_to(f"/.vol/{number}")
    starts = ["/.vol", "//.vol", "/.VOL", "/.nofollow/.vol", "/.resolve/0/.vol"]
    said = [refused(store, {"video": [p]}) for p in [*(f"{s}/{number}" for s in starts), str(folder / "link")]]
    reason = "has a special macOS path that cannot be used"
    assert said == [f"video: {n}: {reason}" for n in [str(info.st_ino)] * len(starts) + ["link"]]


def test_a_path_over_4096_bytes_is_refused_before_it_is_followed(store, folder, monkeypatch):
    # bug: one very long path holds up the server for seconds, or comes back whole in the message
    start = str(folder)
    longest = start + "/" * (4096 - len(start.encode()) - 5) + "a.mp4"
    write(folder / "a.mp4")
    assert take({"video": [longest]}, CMD, None, True, store)[0] == {"video": "a.mp4"}

    def follow(path, **_):
        raise AssertionError("the path was followed")

    paths = ["/" + longest, start + "/" + "é" * 3000 + "/"]  # the second: fewer characters than 4096
    with monkeypatch.context() as patch:
        patch.setattr(os.path, "realpath", follow)
        patch.setattr(os.path, "normpath", follow)
        said = [refused(store, {"video": [p]}) for p in paths]
    reason = "has a path longer than 4096 bytes"
    assert said == [f"video: a.mp4: {reason}", f"video: {'é' * 255}…: {reason}"]


def test_a_link_is_read_through_and_keeps_its_own_name(store, folder):
    # bug: the link itself is mounted, or the plugin sees the name of its target
    target = write(folder / "target.mp4")
    (folder / "link.mp4").symlink_to(target)
    files = [Picked(os.path.realpath(target), "link.mp4")]
    assert take({"video": [str(folder / "link.mp4")]}, CMD, None, True, store) == ({"video": "link.mp4"}, files)


# AC7
@pytest.mark.parametrize(
    "names, expected",
    [
        (["a.mp4", "A.mp4", "a.mp4"], ["a.mp4", "A-2.mp4", "a-3.mp4"]),
        (["a.mp4", "a.mp4", "a-2.mp4"], ["a.mp4", "a-2.mp4", "a-2-2.mp4"]),
        ([unicodedata.normalize("NFC", "é.mp4"), unicodedata.normalize("NFD", "é.mp4")], ["é.mp4", "e\u0301-2.mp4"]),
        ([".env", ".env"], [".env", ".env-2"]),
        (["é" * 125 + ".mp4"] * 2, ["é" * 125 + ".mp4", "é" * 124 + "-2.mp4"]),
    ],
)
def test_equal_names_are_told_apart_and_fit_255_bytes(store, folder, names, expected):
    # bug: two files get one place in the folder, a letter is cut in half, or a name is too long to mount
    paths = [write(folder / str(n) / name) for n, name in enumerate(names)]
    got, files = take({"clips": paths}, CMD, None, True, store)
    assert got == {"clips": expected} and [f.name for f in files] == expected
    assert [f.source for f in files] == [os.path.realpath(p) for p in paths]


def test_names_are_told_apart_across_inputs(store, folder):
    # bug: two inputs with a file of the same name both get the first file
    raw = {"video": [write(folder / "1" / "a")], "subs": [write(folder / "2" / "a")]}
    assert take(raw, CMD, None, True, store)[0] == {"video": "a", "subs": "a-2"}
