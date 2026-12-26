"""The folder of audio files, on real files with set times."""

import os
import threading

import pytest

import rig
from audio import Store
from errors import Refusal
from rig import DAY, NOW, until

ID = "20261226-143205"


def piece(kind: bytes, data=b"") -> bytes:
    return (len(data) + 8).to_bytes(4, "big") + kind + data


SOUND = piece(b"moof") + piece(b"mdat", b"x")


def keep(store, data=SOUND, age=0.0) -> str:
    """A recording that a helper left behind `age` seconds ago."""
    name, fd = store.create()
    os.write(fd, piece(b"ftyp") + piece(b"moov") + data)
    os.close(fd)
    os.utime(store.folder / f"{name}.part.m4a", (NOW - age, NOW - age))
    return name


def test_a_recording_is_named_by_its_local_start_time_and_only_this_user_can_read_it(store):
    assert [keep(store), keep(store)] == [ID, f"{ID}-2"]
    assert rig.mode(store.folder) == 0o700
    assert [rig.mode(p) for p in store.folder.iterdir()] == [0o600, 0o600]


def test_a_folder_that_others_could_read_is_closed(store):
    store.folder.mkdir(mode=0o755)
    keep(store)
    assert rig.mode(store.folder) == 0o700


def test_a_link_in_place_of_the_audio_folder_is_never_used(store, tmp_path):
    name = keep(store, age=8 * DAY)
    outside = store.folder.rename(tmp_path / "outside")
    before = {p.name: p.read_bytes() for p in outside.iterdir()}
    for put in (lambda: store.folder.symlink_to(outside), lambda: store.folder.write_text("a file")):
        put()
        for act in (store.create, store.sweep, store.kept, lambda: store.playable(name), lambda: store.pack(name),
                    lambda: store.forget(name)):
            with pytest.raises(Refusal, match="audio") as e:
                act()
            assert e.value.status == 500
        assert {p.name: p.read_bytes() for p in outside.iterdir()} == before
        store.folder.unlink()


def test_kept_recordings_are_listed_oldest_first_without_the_running_one(store):
    names = [keep(store) for _ in range(11)]
    (store.folder / "notes.txt").write_text("not a recording")
    (store.folder / "20200101-000000.part.m4a").symlink_to(store.folder / "notes.txt")
    listed = store.kept({names[4]})
    assert [k["recording"] for k in listed] == names[:4] + names[5:]  # -10 comes after -9
    assert listed[1] == {"recording": f"{ID}-2", "started": "2026-12-26 14:32:05", "seconds": 1.0}


def test_audio_that_cannot_be_read_is_listed_with_no_length_and_blocks_nothing(store):
    bad, good = keep(store, b"?"), keep(store)
    assert [(k["recording"], k["seconds"]) for k in store.kept()] == [(bad, 0.0), (good, 1.0)]
    assert store.pack(good)["file"] == f"{good}.m4a"


def test_a_repacked_file_is_private_and_made_once(store, fakes, temp):
    name = keep(store, SOUND * 3)
    answer = {"file": f"{name}.m4a", "seconds": 3.0, "bytes": (store.folder / f"{name}.part.m4a").stat().st_size,
              "whole": True}
    assert store.pack(name) == answer
    assert rig.mode(store.folder / f"{name}.m4a") == 0o600
    assert list(temp.iterdir()) == []
    fakes.plan(repack=1)
    assert store.pack(name) == answer
    assert [k["recording"] for k in store.kept()] == [name]  # its files, the pieces too, are one recording
    assert len(list(store.folder.iterdir())) == 2


def test_a_failed_repack_leaves_the_pieces_and_nothing_half_made(store, fakes, temp):
    name = keep(store)
    (store.folder / f"{name}.new.m4a").write_bytes(b"left by a killed helper")
    fakes.plan(repack=1)
    with pytest.raises(Refusal) as e:
        store.pack(name)
    assert (e.value.status, name in e.value.reason) == (500, False)
    assert (store.folder / f"{name}.part.m4a").exists()
    assert not (store.folder / f"{name}.m4a").exists()
    assert list(temp.iterdir()) == []
    fakes.plan()
    assert store.pack(name)["seconds"] == 1.0
    assert not (store.folder / f"{name}.new.m4a").exists()


def test_a_file_much_shorter_than_its_pieces_is_not_whole(store, fakes):
    short, enough = keep(store, SOUND * 7), keep(store, SOUND * 6)
    fakes.plan(cut=20 + len(SOUND))
    assert (store.pack(short)["seconds"], store.pack(short)["whole"]) == (1.0, False)
    assert store.pack(enough)["whole"] is True
    assert store.pack(enough, heard=7)["whole"] is False


def test_links_put_in_the_folder_during_a_repack_overwrite_nothing(store, fakes, tmp_path):
    name, victim = keep(store), tmp_path / "victim"
    victim.write_text("mine")
    fakes.plan(swap=[(store.folder / f"{name}.{kind}m4a", victim) for kind in ("new.", "")])
    assert store.pack(name)["seconds"] == 1.0
    assert victim.read_text() == "mine"
    made = store.folder / f"{name}.m4a"
    assert (made.is_symlink(), rig.mode(made)) == (False, 0o600)


def test_pieces_swapped_for_a_link_after_the_listing_are_not_read(store, tmp_path, monkeypatch):
    name, other = keep(store), tmp_path / "other.m4a"
    pieces = (store.folder / f"{name}.part.m4a").rename(other)
    (store.folder / f"{name}.part.m4a").write_bytes(b"")
    listing = store._files

    def swapped(*args):
        found = listing(*args)
        pieces = store.folder / f"{name}.part.m4a"
        pieces.unlink()
        pieces.symlink_to(other)
        return found

    for act in (lambda: store.pack(name), lambda: store.kept()[0]["seconds"], lambda: store.playable(name)):
        (store.folder / f"{name}.part.m4a").unlink()
        (store.folder / f"{name}.part.m4a").write_bytes(b"")
        with monkeypatch.context() as m:
            m.setattr(store, "_files", swapped)
            try:
                assert act() in (0.0, False)
            except Refusal as e:
                assert e.status == 500


def test_a_repack_holds_up_no_other_request_and_a_forgotten_recording_does_not_come_back(store, fakes, temp):
    first, second = keep(store), keep(store)
    fakes.plan(hold=8)
    failed = []

    def pack():
        try:
            store.pack(first)
        except Refusal as e:
            failed.append(e.status)

    thread = threading.Thread(target=pack)
    thread.start()
    until((fakes.folder / "holding").exists)
    keep(store)
    assert store.playable(second)
    store.sweep()
    store.forget(first)
    assert thread.is_alive()
    (fakes.folder / "go").touch()
    thread.join(20)
    assert failed == [410]
    assert first not in [k["recording"] for k in store.kept()]
    assert list(temp.iterdir()) == []


def test_a_helper_that_stops_ends_a_repack_and_the_next_one_clears_what_a_killed_one_left(store, data, fakes, temp):
    name = keep(store)
    fakes.plan(hold=20)
    thread = threading.Thread(target=pytest.raises, args=(Refusal, store.pack, name))
    thread.start()
    until((fakes.folder / "holding").exists)
    (left,) = temp.iterdir()
    store.close()
    assert list(temp.iterdir()) == []
    thread.join(20)
    left.mkdir()
    (left / "out.m4a").write_bytes(b"sound")
    (temp / "of another program").mkdir()
    Store(data, fakes.programs).clear()
    assert [p.name for p in temp.iterdir()] == ["of another program"]


def test_only_an_id_that_is_in_the_folder_works_and_forgetting_deletes_all_its_files(store):
    first, second = keep(store), keep(store)
    store.pack(first)
    (store.folder / f"{first}.new.m4a").write_bytes(b"left by a killed helper")
    for name in ("20200101-000000", f"../audio/{first}", ""):
        for act in (store.pack, store.forget):
            with pytest.raises(Refusal) as e:
                act(name)
            assert e.value.status == 410
    store.forget(first)
    assert [p.name for p in store.folder.iterdir()] == [f"{second}.part.m4a"]


def test_audio_older_than_seven_days_goes_but_never_the_running_one(store):
    old, running, newer = keep(store, age=8 * DAY), keep(store, age=8 * DAY), keep(store, age=6 * DAY)
    store.pack(old)  # its new file is young: the pieces give the age
    store.sweep({running})
    assert [k["recording"] for k in store.kept()] == [running, newer]


def test_a_recording_is_playable_from_its_first_whole_piece_on(store):
    for content, playable in (
        (b"", False),
        (piece(b"ftyp") + piece(b"moov"), False),
        (piece(b"moof") + piece(b"mdat", b"x" * 50)[:-1], False),
        (piece(b"moof") + piece(b"mdat", b"x" * 50), True),
        (b"\0\0\0\0mdat", False),  # damaged: a box without a length must not be read for ever
    ):
        name, fd = store.create()
        os.write(fd, content)
        os.close(fd)
        assert store.playable(name) is playable, content


def test_the_disk_must_have_room_for_the_pieces_and_two_copies_of_the_file(data, fakes):
    needed = 3600 * 8000 * 1.1 * 3 + 200_000_000  # the one in the making is in the temporary folder
    Store(data, fakes.programs, free=lambda folder: int(needed) + 1).check_room(3600)
    with pytest.raises(Refusal, match="disk") as e:
        Store(data, fakes.programs, free=lambda folder: int(needed) - 1).check_room(3600)
    assert e.value.status == 507
