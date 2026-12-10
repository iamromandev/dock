"""build_job: which files a job sends (only what the arguments name, plus --in), and the limits checked before any upload."""

import hashlib
import os

import pytest
from hostkit.mesh import jobclient, jobs
from hostkit.mesh.jobclient import JobError, build_job

from jobdata import ARG0, PLUGIN

NEEDS = [(PLUGIN, "1.0")]


@pytest.fixture
def tree(tmp_path):
    """cwd with an input folder, an output folder and files around them."""
    cwd = tmp_path / "work"
    (cwd / "in" / "sub").mkdir(parents=True)
    (cwd / "out").mkdir()
    (cwd / "in" / "talk.mp4").write_bytes(b"talk" * 10)
    (cwd / "in" / "other.mov").write_bytes(b"other")
    (cwd / "in" / "sub" / "frame.png").write_bytes(b"png")
    (cwd / "out" / "music.wav").write_bytes(b"wav")
    (cwd / "stray.txt").write_bytes(b"stray")
    return cwd


def build(tree, args, *, in_given=False, **kw):
    return build_job(
        [ARG0, *args],
        cwd=tree,
        in_dir=tree / "in",
        out_dir=tree / "out",
        in_given=in_given,
        needs=NEEDS,
        **kw,
    )


def test_only_the_files_the_arguments_name_are_sent_with_their_streamed_sha256(tree, monkeypatch):
    # bug: a whole folder uploaded for one file argument (AC2); a wrong or whole-file-in-memory hash
    monkeypatch.setattr(jobclient, "HASH_CHUNK", 7)  # the 40-byte file is hashed in several reads
    job = build(tree, ["run", "in/talk.mp4", "--speed", "2", "stray.txt-not-there", "out/music.wav"])
    assert job.args == [ARG0, "run", {"file": 0}, "--speed", "2", "stray.txt-not-there", {"file": 1}]
    assert [(f.root, f.rel, f.size) for f in job.files] == [("out", "talk.mp4", 40), ("out", "music.wav", 3)]
    assert job.files[0].sha256 == hashlib.sha256(b"talk" * 10).hexdigest()
    assert job.has_in is False and job.needs == NEEDS and job.kind == "command"
    assert not any(f.rel == "other.mov" for f in job.files)


@pytest.mark.parametrize("given", [True, False])
def test_the_in_folder_travels_whole_only_when_given(tree, given):
    # bug: --in ignored, or the folder sent without being asked for (AC3)
    job = build(tree, ["run", "in/talk.mp4"], in_given=given)
    rels = sorted((f.root, f.rel) for f in job.files)
    if given:
        assert rels == [("in", "other.mov"), ("in", "sub/frame.png"), ("in", "talk.mp4")]
        # the file argument is one of the folder's files, not a second copy
        assert job.args[2] == {"file": next(i for i, f in enumerate(job.files) if f.rel == "talk.mp4")}
    else:
        assert rels == [("out", "talk.mp4")]
    assert job.has_in is given


def test_links_are_never_followed_out_of_the_folders(tree, tmp_path):
    # bug: a symlink in --in uploads a file from elsewhere on this machine; a link argument is read as a file
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"secret")
    os.symlink(secret, tree / "in" / "link.txt")
    os.symlink(tree.parent, tree / "in" / "dirlink")
    job = build(tree, ["run", "in/link.txt"], in_given=True)
    assert sorted(f.rel for f in job.files) == ["other.mov", "sub/frame.png", "talk.mp4"]
    assert job.args[2] == "in/link.txt"  # not a file of the folders: stays the plain word


@pytest.mark.parametrize(
    ("limit", "value", "text"),
    [("MAX_FILES", 2, "3 files"), ("MAX_INPUT_BYTES", 10, "over")],
)
def test_limits_refuse_before_anything_is_hashed(tree, monkeypatch, limit, value, text):
    # bug: a 2.1 GB input found too big only after it was uploaded (AC12)
    monkeypatch.setattr(jobs, limit, value)
    monkeypatch.setattr(
        jobclient, "_digest", lambda *_a: pytest.fail("hashed before the limits were checked")
    )
    with pytest.raises(JobError, match=text):
        build(tree, ["run", "in/talk.mp4"], in_given=True)


def test_a_file_name_the_peer_would_refuse_is_refused_here(tree):
    # bug: the whole upload started, then the peer refuses "bad path" for one name
    (tree / "in" / "back\\slash.txt").write_bytes(b"x")
    with pytest.raises(JobError, match="back"):
        build(tree, ["run"], in_given=True)
