"""Where a recording goes: a new name in the out folder, never an existing file and never half a file."""

import errno
import os
from collections import namedtuple

import pytest

from files import save
from plugkit import rpc
from plugkit.cancel import Call, Cancelled, Failure

FILE = "20261226-143205.m4a"
SOUND = bytes(range(256)) * 40


@pytest.fixture
def ctx(tmp_path):
    (tmp_path / "data/audio").mkdir(parents=True)
    (tmp_path / "data/audio" / FILE).write_bytes(SOUND)
    (tmp_path / "out").mkdir()
    return rpc.Context(str(tmp_path / "out"), None, None, Call(), str(tmp_path / "data"))


@pytest.fixture
def out(tmp_path):
    return tmp_path / "out"


@pytest.mark.parametrize("name", ["a.mp3", "x/a.m4a", ".m4a", "a\n.m4a", "a" * 250 + ".m4a"])
def test_a_name_with_another_ending_or_a_folder_is_refused(name):
    with pytest.raises(Failure) as e:
        save.check_name(name)
    assert e.value.code == -32602


def test_a_name_taken_meanwhile_gives_the_next_free_one(ctx, out):
    (out / "idea.m4a").write_text("mine")
    (out / ".idea.m4a.part").write_text("of a run that was killed")
    assert [save.copy(ctx, FILE, "idea.m4a", len(SOUND)) for _ in range(2)] == [str(out / "idea-2.m4a"), str(out / "idea-3.m4a")]
    assert (out / "idea.m4a").read_text() == "mine" and (out / "idea-3.m4a").read_bytes() == SOUND
    assert sorted(os.listdir(out)) == [".idea.m4a.part", "idea-2.m4a", "idea-3.m4a", "idea.m4a"]


def test_a_cancel_midway_leaves_nothing(ctx, out, monkeypatch):
    monkeypatch.setattr(save, "BLOCK", 1000)
    seen = []

    class Midway(Call):
        def cancelled(self):
            seen.append(os.listdir(out))
            return len(seen) == 4

    ctx.call = Midway()
    with pytest.raises(Cancelled):
        save.copy(ctx, FILE, "idea.m4a", len(SOUND))
    assert seen[3] == [".idea.m4a.part"] and os.listdir(out) == []


def test_a_full_disk_leaves_nothing_and_says_so(ctx, out, monkeypatch):
    def full(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(save.os, "fsync", full)
    with pytest.raises(Failure, match="disk is full"):
        save.copy(ctx, FILE, "idea.m4a", len(SOUND))
    assert os.listdir(out) == []


def test_a_copy_that_is_not_the_whole_file_is_not_saved(ctx, out):
    with pytest.raises(Failure, match="10240 of 10241 bytes"):
        save.copy(ctx, FILE, "idea.m4a", len(SOUND) + 1)
    assert os.listdir(out) == []


def test_a_folder_that_can_be_written_is_left_as_it_was(ctx, out):
    save.check(ctx.cwd, "idea.m4a", 60)
    assert os.listdir(out) == []
    out.chmod(0o500)
    with pytest.raises(Failure, match="cannot write to the out folder"):
        save.check(ctx.cwd, None, 60)


def test_too_little_room_for_the_whole_time_is_refused(ctx, monkeypatch):
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(save.shutil, "disk_usage", lambda path: usage(0, 0, 100_000_000))
    save.check(ctx.cwd, None, 3600)
    with pytest.raises(Failure, match=r"127 MB.*100 MB"):
        save.check(ctx.cwd, None, 14400)
