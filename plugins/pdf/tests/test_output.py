"""Output names: -o rules, never replacing a file, and the split folder."""

import os
import threading

import pikepdf
import pytest
from files import output
from plugkit.cancel import Call, Cancelled, Failure


# bug caught: -o accepts a path, or adds a second .pdf
@pytest.mark.parametrize("name,expected", [(None, "default"), ("notes", "notes"), ("notes.pdf", "notes"), ("N.PDF", "N"), ("a.b", "a.b")])
def test_stem_for(name, expected):
    assert output.stem_for(name, "default") == expected


@pytest.mark.parametrize("name", ["../x", "a/b", "..", "a\\b", "x" * 300])
def test_dash_o_must_be_a_plain_name(name):
    with pytest.raises(Failure, match=r"^pdf: "):
        output.stem_for(name, "default")


# bug caught: an existing file is overwritten instead of getting -1, -2
def test_pick_name_never_reuses_a_name(tmp_path):
    assert output.pick_name(str(tmp_path), "a") == str(tmp_path / "a.pdf")
    (tmp_path / "a.pdf").write_text("x")
    (tmp_path / "a-1.pdf").write_text("x")
    assert output.pick_name(str(tmp_path), "a") == str(tmp_path / "a-2.pdf")


def test_part_is_written_through_the_fd_and_published_without_overwriting(tmp_path):
    final = output.pick_name(str(tmp_path), "a")
    part, fd = output.make_part(str(tmp_path), final)
    pdf = pikepdf.new()
    pdf.add_blank_page()
    output.write_part(fd, pdf)
    (tmp_path / "a.pdf").write_text("someone else")  # appeared after the name was picked
    got = output.publish(part, final, Call(), str(tmp_path), "a")
    assert os.path.basename(got) == "a-1.pdf"
    assert (tmp_path / "a.pdf").read_text() == "someone else"
    with pikepdf.open(tmp_path / "a-1.pdf") as saved:
        assert len(saved.pages) == 1
    assert sorted(os.listdir(tmp_path)) == ["a-1.pdf", "a.pdf"]  # the part is gone


def test_publish_after_a_cancel_writes_nothing(tmp_path):
    final = output.pick_name(str(tmp_path), "a")
    part, fd = output.make_part(str(tmp_path), final)
    os.close(fd)
    call = Call()
    call.stop()
    with pytest.raises(Cancelled):
        output.publish(part, final, call, str(tmp_path), "a")
    assert not (tmp_path / "a.pdf").exists()


def test_make_part_in_a_missing_folder_fails_cleanly(tmp_path):
    with pytest.raises(Failure, match=r"pdf: cannot write a.pdf"):
        output.make_part(str(tmp_path / "nope"), str(tmp_path / "nope" / "a.pdf"))


# bug caught: the split folder reuses or enters an existing folder or file
def test_new_folder_takes_the_next_free_name(tmp_path):
    first = output.new_folder(str(tmp_path), "doc")
    assert first == str(tmp_path / "doc-pages") and os.path.isdir(first)
    (tmp_path / "doc-pages-1").write_text("a file")
    assert output.new_folder(str(tmp_path), "doc") == str(tmp_path / "doc-pages-2")


# bug caught: two runs at once get the same folder or file name
def test_concurrent_runs_get_distinct_names(tmp_path):
    n = 8
    barrier = threading.Barrier(n)
    folders, files = [], []

    def work():
        barrier.wait()
        folders.append(output.new_folder(str(tmp_path), "doc"))
        final = output.pick_name(str(tmp_path), "a")
        part, fd = output.make_part(str(tmp_path), final)
        pdf = pikepdf.new()
        pdf.add_blank_page()
        output.write_part(fd, pdf)
        barrier.wait()
        files.append(output.publish(part, final, Call(), str(tmp_path), "a"))

    threads = [threading.Thread(target=work) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(folders)) == n and len(set(files)) == n
    assert sorted(p for p in os.listdir(tmp_path) if p.endswith(".pdf")) == sorted(os.path.basename(f) for f in files)
