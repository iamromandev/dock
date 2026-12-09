import hashlib
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import weights
from weights import Artifact


class Files:
    """A local HTTP server of {path: bytes} that counts the requests it gets."""

    def __init__(self, files, length=True, slow=0.0):
        self.files, self.hits = files, []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.hits.append(self.path)
                data = outer.files[self.path]
                self.send_response(200)
                if length:
                    self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                half = len(data) // 2
                self.wfile.write(data[:half])
                self.wfile.flush()
                time.sleep(slow)
                self.wfile.write(data[half:])

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def remote():
    made = []

    def start(files, **kw):
        made.append(Files(files, **kw))
        return made[-1]

    yield start
    for f in made:
        f.server.shutdown()
        f.server.server_close()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def test_missing_file_is_downloaded_once_and_a_full_cache_makes_no_request(remote, tmp_path):
    # catches: re-downloading on every start, or a file used before it was verified
    r = remote({"/a": b"hello"})
    art = [Artifact("d/a.txt", f"{r.url}/a", sha(b"hello"))]
    assert weights.ensure(art, tmp_path)["d/a.txt"].read_bytes() == b"hello"
    weights.ensure(art, tmp_path)
    assert r.hits == ["/a"]


def test_wrong_hash_is_refused_and_leaves_nothing_in_the_cache(remote, tmp_path):
    # catches: an unpinned file (a swapped upstream) being accepted and kept
    r = remote({"/a": b"tampered"})
    with pytest.raises(RuntimeError, match="sha256"):
        weights.ensure([Artifact("a.txt", f"{r.url}/a", sha(b"hello"))], tmp_path)
    assert list(tmp_path.rglob("*")) == []


def test_unreachable_server_names_the_file(tmp_path):
    # catches: a bare socket error on the first offline start
    with pytest.raises(RuntimeError, match="cannot download"):
        weights.ensure([Artifact("a.txt", "http://127.0.0.1:9/a", sha(b"x"))], tmp_path)


@pytest.mark.parametrize("kind", ["safetensors", "pt"])
def test_legacy_checkpoint_is_stored_as_a_state_dict_that_loads_without_pickle(remote, tmp_path, kind):
    # catches: a pickle checkpoint kept in the cache (loaded unsafely at every start), or tensors altered by the conversion
    import io

    import torch

    state = {"w": torch.arange(6.0).reshape(2, 3), "b": torch.ones(3)}
    buf = io.BytesIO()
    torch.save(state, buf)
    r = remote({"/c.pth": buf.getvalue()})
    path = weights.ensure([Artifact(f"c.{kind}", f"{r.url}/c.pth", sha(buf.getvalue()), kind)], tmp_path)[
        f"c.{kind}"
    ]
    if kind == "safetensors":
        from safetensors.torch import load_file

        got = load_file(str(path))
    else:
        got = torch.load(path, weights_only=True)
    assert all(torch.equal(got[k], v) for k, v in state.items())
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        path.name,
        path.name + ".sha256",
    ]  # the original is gone


@pytest.mark.parametrize("length", [True, False], ids=["content-length says so", "no content-length"])
def test_a_download_over_its_expected_size_is_aborted_and_leaves_nothing(
    remote, tmp_path, monkeypatch, length
):
    # catches: a server sending gigabytes filling the disk before the hash is even looked at
    monkeypatch.setattr(weights, "MARGIN", 10)
    r = remote({"/a": b"x" * 5000}, length=length)
    with pytest.raises(RuntimeError, match="larger than expected"):
        weights.ensure([Artifact("a.bin", f"{r.url}/a", sha(b"x" * 5000), size=100)], tmp_path)
    assert list(tmp_path.rglob("*")) == []


def converted(remote, tmp_path):
    import io

    import torch

    buf = io.BytesIO()
    torch.save({"w": torch.arange(4.0)}, buf)
    r = remote({"/c.pth": buf.getvalue()})
    return r, [Artifact("c.safetensors", f"{r.url}/c.pth", sha(buf.getvalue()), "safetensors")]


def test_a_converted_file_that_no_longer_matches_its_sidecar_hash_is_rebuilt(remote, tmp_path):
    # catches: a corrupt or edited converted file loaded because only the download was ever verified
    r, art = converted(remote, tmp_path)
    path = weights.ensure(art, tmp_path)["c.safetensors"]
    good = path.read_bytes()
    weights.ensure(art, tmp_path)
    assert r.hits == ["/c.pth"]  # intact: no second download
    path.write_bytes(good[:-1] + b"?")
    assert weights.ensure(art, tmp_path)["c.safetensors"].read_bytes() == good
    assert r.hits == ["/c.pth", "/c.pth"]
    (tmp_path / "c.safetensors.sha256").unlink()  # a missing sidecar is a mismatch too
    weights.ensure(art, tmp_path)
    assert len(r.hits) == 3


def test_two_servers_starting_at_once_do_not_clobber_each_others_download(remote, tmp_path):
    # catches: both processes writing the same .download file (a mixed-up file fails the hash for one of them)
    data = bytes(range(256)) * 400
    r = remote({"/a": data}, slow=0.3)
    art = [Artifact("a.bin", f"{r.url}/a", sha(data))]
    errors = []

    def start():
        try:
            weights.ensure(art, tmp_path)
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=start) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert errors == [] and (tmp_path / "a.bin").read_bytes() == data
    assert [p.name for p in tmp_path.iterdir()] == ["a.bin"]


def test_stale_download_temp_files_are_removed_on_start_and_fresh_ones_kept(tmp_path):
    # catches: crashed downloads piling up in the cache, or a concurrent start's live download deleted
    (tmp_path / "musetalk").mkdir()
    old, fresh = tmp_path / "musetalk" / "u.1.aa.download", tmp_path / "w.2.bb.download"
    other = tmp_path / "musetalk" / "keep.safetensors"
    for p in (old, fresh, other):
        p.write_bytes(b"x")
    long_ago = time.time() - 2 * 3600
    os.utime(old, (long_ago, long_ago))
    os.utime(other, (long_ago, long_ago))
    weights.ensure([], tmp_path)
    assert not old.exists() and fresh.exists() and other.exists()
