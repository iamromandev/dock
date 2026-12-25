"""The remembered answers: one small private file each, that no damage or full disk turns into a failed run."""

import json
import os
import threading

from files.memory import MAX_FILE, Memory, digest, key
from text import prompt
from text.entry import Entry

DRUM = Entry("A red drum on a floor.", ("drum", "red", "music"), "PEARL 鼓")
OWL = Entry("An owl sits on a branch.", ("owl", "branch", "bird"), "")
KEY = key("ab" * 32, "m")


def file_of(tmp_path, name=KEY):
    return tmp_path / "answers" / f"{name}.json"


def test_an_answer_is_kept_for_the_next_run_and_only_for_the_user(tmp_path):  # AC17
    # Catches an answer kept only in memory, a file others can read, and one that says more than the answer.
    old = os.umask(0)
    try:
        Memory(str(tmp_path)).put(KEY, DRUM)
    finally:
        os.umask(old)
    memory = Memory(str(tmp_path))
    assert (memory.get(KEY), memory.get(key("cd" * 32, "m"))) == (DRUM, None)
    assert (memory.failed, memory.damaged) == (False, False)
    assert json.loads(file_of(tmp_path).read_text()) == {
        "description": DRUM.description, "keywords": list(DRUM.keywords), "text": DRUM.text}
    assert os.listdir(tmp_path / "answers") == [f"{KEY}.json"]
    assert [os.stat(path).st_mode & 0o777 for path in (tmp_path / "answers", file_of(tmp_path))] == [0o700, 0o600]


def test_the_key_changes_with_the_image_the_model_and_the_prompt(tmp_path, monkeypatch):
    # Catches old answers that come back after the prompt was changed.
    big = os.urandom(3_000_000)  # more than one block
    for name, content in (("a", big), ("b", big), ("c", big[:-1] + bytes([big[-1] ^ 1]))):
        (tmp_path / name).write_bytes(content)
    looks, digests = [], []
    for name in "abc":
        fd = os.open(tmp_path / name, os.O_RDONLY)
        try:
            digests.append(digest(fd, lambda: looks.append(1)))
        finally:
            os.close(fd)
    assert digests[0] == digests[1] != digests[2]
    assert len(looks) >= 6  # a cancel is looked for between the blocks
    keys = {key(digests[0], "m"), key(digests[2], "m"), key(digests[0], "other")}
    monkeypatch.setattr(prompt, "VERSION", prompt.VERSION + 1)
    assert len(keys | {key(digests[0], "m")}) == 4


def test_a_damaged_answer_counts_as_not_remembered(tmp_path, subtests):  # AC19
    # Catches a half-written file that ends the run, and one that is read whole or through a link.
    huge = {"description": DRUM.description, "keywords": DRUM.keywords, "text": " " * MAX_FILE}
    few = {"description": DRUM.description, "keywords": ["drum"], "text": ""}
    for n, content in enumerate((b"", b"{", b"\xff\xfe", b"[]", json.dumps(few).encode(), json.dumps(huge).encode(),
                                 "link", "folder")):
        with subtests.test(str(content[:12])):
            data = tmp_path / str(n)
            data.mkdir()
            memory, path = Memory(str(data)), file_of(data)
            if content == "link":
                other = key("cd" * 32, "m")
                memory.put(other, DRUM)
                path.symlink_to(file_of(data, other))
            elif content == "folder":
                path.mkdir()
            else:
                path.write_bytes(content)
            assert (memory.get(KEY), memory.damaged, memory.failed) == (None, True, False)
            memory.put(KEY, OWL)
            assert memory.get(KEY) == (None if content == "folder" else OWL)


def test_text_put_into_the_file_is_cleaned_as_the_models_answer_is(tmp_path):
    # Catches a changed file that puts headings into the result.
    Memory(str(tmp_path)).put(KEY, DRUM)
    file_of(tmp_path).write_text(json.dumps({"description": "# A drum\n## on a floor", "keywords": ["a", "b", "c"], "text": ""}))
    assert Memory(str(tmp_path)).get(KEY).description == "A drum ## on a floor"


def test_without_a_folder_that_can_be_written_nothing_raises(tmp_path, subtests):  # AC19
    # Catches a run that ends because its folder is on a read-only disk.
    (tmp_path / "file").write_text("")
    (tmp_path / "locked").mkdir(0o500)
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "keep.json").write_text("")
    (tmp_path / "linked").mkdir()
    (tmp_path / "linked" / "answers").symlink_to(tmp_path / "mine")  # --forget must not empty that
    for name in (None, "missing", "file", "locked", "linked"):
        with subtests.test(str(name)):
            memory = Memory(name and str(tmp_path / name))
            memory.put(KEY, DRUM)
            assert (memory.get(KEY), memory.failed, memory.forget()) == (None, True, 0)
    assert os.listdir(tmp_path / "mine") == ["keep.json"]


def test_a_failed_write_leaves_the_old_answer_and_no_part(tmp_path, monkeypatch):
    memory = Memory(str(tmp_path))
    memory.put(KEY, DRUM)

    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", full)
    memory.put(KEY, OWL)
    assert (memory.failed, memory.get(KEY)) == (True, DRUM)
    assert os.listdir(tmp_path / "answers") == [f"{KEY}.json"]


def test_forget_removes_everything_and_counts_the_answers(tmp_path):  # AC18
    # Catches the part of a killed run that stays behind with a description in it.
    memory = Memory(str(tmp_path))
    for n in range(5):
        memory.put(key(f"{n:064}", "m"), DRUM)
    (tmp_path / "answers" / ".left.part").write_text("A red drum")
    assert (memory.forget(), os.listdir(tmp_path / "answers"), memory.forget()) == (5, [], 0)
    memory.put(KEY, OWL)
    assert (memory.get(KEY), memory.failed) == (OWL, False)


def test_two_runs_that_write_the_same_answer_never_show_a_half_one(tmp_path):
    # Catches a write into the file itself, which another run could read half done.
    ready, wrong = threading.Barrier(3), []

    def write(entry):
        memory = Memory(str(tmp_path))
        ready.wait(10)
        for _ in range(200):
            memory.put(KEY, entry)
            if memory.get(KEY) not in (DRUM, OWL) or memory.failed or memory.damaged:
                wrong.append(entry)

    threads = [threading.Thread(target=write, args=(entry,), daemon=True) for entry in (DRUM, OWL)]
    for thread in threads:
        thread.start()
    ready.wait(10)
    for thread in threads:
        thread.join(30)
    assert (wrong, [thread.is_alive() for thread in threads]) == ([], [False, False])
    assert os.listdir(tmp_path / "answers") == [f"{KEY}.json"]
