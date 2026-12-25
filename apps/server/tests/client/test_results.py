import os

import pytest

from src.client.results import result_files


@pytest.fixture
def out(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    return folder


def write(folder, name: str, data: bytes = b"x") -> str:
    path = folder / name
    path.write_bytes(data)
    return os.path.realpath(path)


def test_lists_file_then_files_with_resolved_paths_and_sizes_once_each(out, tmp_path):
    # bug: files come before file, a bare name is not resolved against the out folder, a file is listed twice, or an
    # out folder that is itself a link refuses everything
    a = write(out, "a.wav", b"abc")
    b = write(out, "b.png", b"12345")
    linked = tmp_path / "linked"
    linked.symlink_to(out)
    outputs = {"file": "a.wav", "files": [b, "a.wav", str(linked / "a.wav")]}
    assert result_files(outputs, linked) == ([{"path": a, "size": 3}, {"path": b, "size": 5}], False)


def test_leaves_out_everything_that_is_no_regular_file_inside_the_out_folder(out, tmp_path, caplog):
    # bug: a plugin makes the server hand a client a host path outside the out folder, or a bad name raises
    good = write(out, "good.txt")
    secret = write(tmp_path, "x")
    evil = tmp_path / "out-evil"  # its name starts with that of the out folder
    evil.mkdir()
    beside = write(evil, "x")
    (out / "escape").symlink_to(secret)
    (out / "folder").mkdir()
    bad = ["/etc/hosts", "../x", "../out-evil/x", beside, "escape", "folder", "missing", "", "a\x00b", "\udcff", 7, None, str(out)]
    assert result_files({"files": [*bad, "good.txt"]}, out) == ([{"path": good, "size": 1}], False)
    assert "/etc/hosts" not in caplog.text and secret not in caplog.text


def test_a_file_named_in_two_cases_is_listed_once_and_hard_links_both_stay(out):
    # bug: on a disk that ignores case one file is listed twice, or two names of one file are taken for the same result
    upper = write(out, "A.TXT")
    if not (out / "a.txt").exists():
        pytest.skip("the disk tells upper from lower case")
    os.link(upper, out / "other.txt")
    files, _ = result_files({"files": ["A.TXT", "a.txt", "other.txt"]}, out)
    assert files == [{"path": upper, "size": 1}, {"path": os.path.realpath(out / "other.txt"), "size": 1}]


@pytest.mark.parametrize("count, more", [(100, False), (101, True)])
def test_lists_at_most_100_files_and_says_when_there_were_more(out, count, more):
    # bug: all files are sent, or `more` is set although nothing was left out
    names = [f"{n:03}.txt" for n in range(count)]
    for name in names:
        write(out, name)
    files, said = result_files({"files": names}, out)
    assert [os.path.basename(f["path"]) for f in files] == names[:100] and said is more


@pytest.mark.parametrize("outputs", [None, {}, {"file": None}, "a.wav", ["a.wav"], {"files": "a.wav"}])
def test_outputs_without_file_names_give_no_files(out, outputs):
    # bug: outputs of another shape raise, or a string in `files` is read letter by letter
    write(out, "a.wav")
    write(out, "a")
    assert result_files(outputs, out) == ([], False)
