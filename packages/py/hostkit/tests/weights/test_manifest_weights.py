"""[weights] in plugin.toml, weights.lock.json, and the lock tool."""

import hashlib
import json

import pytest
from weightdata import REPO, REV, UNET, WEIGHTS_TOML, lock_data
from hostkit import weights
from hostkit.manifest import Manifest, ManifestError


def test_valid_weights_load(manifest):
    w = manifest.weights
    assert [(h.repo, h.revision) for h in w.hf] == [(REPO, REV)]
    assert w.roots[0].name == "cache" and w.roots[0].env == "DOCK_X_CACHE"
    assert [e.path for e in w.lock] == ["m/unet.bin", "config.json", "model.safetensors", "onnx/sub/deep.bin"]
    assert len(w.lock_digest) == 64


def test_no_weights_table_loads_as_before(make_plugin):
    assert Manifest.load(make_plugin(weights="", lock=None)).weights is None


UNET_FILE = f'{{ root = "cache", path = "m/unet.bin", sha256 = "{hashlib.sha256(UNET).hexdigest()}", size = {len(UNET)} }}'
HF = f'{{ repo = "{REPO}", revision = "{REV}", include = ["*.json"] }}'


@pytest.mark.parametrize(
    ("old", "new", "needle"),
    [
        (f'"{REV}"', '"abc1234"', "hf[0] 'revision' must be 40 lowercase hex characters"),
        (f'sha256 = "{hashlib.sha256(UNET).hexdigest()}", ', "", "files[0] needs a 'sha256'"),
        ("sha256 = ", "sha257 = ", "files[0] 'sha257': unknown key"),
        ("roots = {", "extra = 1\nroots = {", "'extra': unknown key"),
        (
            'env = "DOCK_X_CACHE"',
            'env = "DOCK_OTHER"',
            "must start with DOCK_ and be listed in [capabilities].env",
        ),
        ('default = "~/.cache/dock/x"', 'default = "/etc"', "'default' must be a path under ~/.cache/"),
        ('path = "m/unet.bin"', 'path = "../unet.bin"', "files[0] 'path' must be a relative path"),
        ('path = "m/unet.bin"', 'path = "/etc/unet.bin"', "files[0] 'path' must be a relative path"),
        ('path = "m/unet.bin"', 'path = "m\\\\unet.bin"', "files[0] 'path' must be a relative path"),
        ('path = "m/unet.bin"', 'path = "m/./unet.bin"', "files[0] 'path' must be a relative path"),
        ('path = "m/unet.bin"', 'path = "m/\\u0000unet.bin"', "files[0] 'path' must be a relative path"),
        (
            'include = ["*.safetensors", "*.json", "onnx/*"]',
            'include = [""]',
            "'include' must be a list of non-empty",
        ),
        ('root = "cache", path', 'root = "nope", path', "files[0] 'root' must be a declared root: 'nope'"),
        (
            'root = "cache", path',
            'root = ["cache"], path',
            "files[0] 'root' must be a declared root: ['cache']",
        ),
        (UNET_FILE, f"{UNET_FILE}, {UNET_FILE}", "files[1] repeats m/unet.bin"),
        (f'hf = [{{ repo = "{REPO}"', f'hf = [{HF}, {{ repo = "{REPO}"', "hf[1] repeats"),
        (
            f'hf = [{{ repo = "{REPO}"',
            f'hf = [{HF.replace(REV, "b" * 40)}, {{ repo = "{REPO}"',
            "two revisions",
        ),
    ],
)
def test_bad_weights_name_the_entry(make_plugin, old, new, needle):
    toml = WEIGHTS_TOML.replace(old, new, 1)
    assert toml != WEIGHTS_TOML
    with pytest.raises(ManifestError) as e:
        Manifest.load(make_plugin(weights=toml))
    assert "[weights]" in str(e.value) and needle in str(e.value)


def _entry(i, **kw):
    return lambda lock: lock["entries"][i].update(kw)


def _dup(lock):
    lock["entries"].append(dict(lock["entries"][1]))


@pytest.mark.parametrize(
    ("edit", "needle"),
    [
        (_entry(2, sha256="G" * 64), "'sha256' must be 64 lowercase hex characters"),
        (_entry(1, git_sha1="z" * 40), "'git_sha1' must be 40 lowercase hex characters"),
        (_entry(2, path="a/./b"), "'path' must be a relative path"),
        (_entry(2, path="a\x00b"), "'path' must be a relative path"),
        (_dup, "config.json is listed twice"),
    ],
)
def test_bad_lock_entries_are_refused(make_plugin, edit, needle):
    lock = lock_data()
    edit(lock)
    with pytest.raises(ManifestError) as e:
        Manifest.load(make_plugin(lock=lock))
    assert needle in str(e.value)


def test_unreadable_lock_is_a_manifest_error(make_plugin):
    root = make_plugin()
    (root / "weights.lock.json").chmod(0)
    try:
        with pytest.raises(ManifestError, match=r"weights\.lock\.json"):
            Manifest.load(root)
    finally:
        (root / "weights.lock.json").chmod(0o600)


FILES_ONLY = f"""
[weights]
roots = {{ cache = {{ env = "DOCK_X_CACHE", default = "~/.cache/dock/x" }} }}
files = [{UNET_FILE}]
"""


def test_synthesized_lock_digest_is_pinned(make_plugin):
    got = Manifest.load(make_plugin(weights=FILES_ONLY, lock=None)).weights.lock_digest
    assert got == "9ef28a1ebaa2bc7d1daa0940aaf74aa3bf6d3049d1526c15eccc0d4e5fa8c7f7"


def test_missing_lock_is_refused(make_plugin):
    with pytest.raises(ManifestError, match=r"weights\.lock\.json"):
        Manifest.load(make_plugin(lock=None))


def test_lock_repo_not_declared_is_refused(make_plugin):
    lock = lock_data()
    lock["entries"][1]["repo"] = "other/repo"
    with pytest.raises(ManifestError, match="other/repo"):
        Manifest.load(make_plugin(lock=lock))


def test_lock_file_entry_must_match_declaration(make_plugin):
    lock = lock_data()
    lock["entries"][0]["size"] += 1
    with pytest.raises(ManifestError, match=r"m/unet\.bin"):
        Manifest.load(make_plugin(lock=lock))


def tree(*files):
    out = []
    for path, lfs in files:
        item = {"type": "file", "path": path, "oid": "b" * 40, "size": 5}
        if lfs:
            item["lfs"] = {"oid": "c" * 64, "size": 99}
        out.append(item)
    out.append({"type": "directory", "path": "onnx"})
    return out


def test_lock_tool_writes_sorted_filtered_lock_that_loads_back(make_plugin):
    root = make_plugin(lock=None)

    def stub(repo, revision):
        return tree(
            ("zz.json", False), ("model.safetensors", True), ("skip.txt", False), ("onnx/a.bin", True)
        )

    weights.write_lock(root, fetch_tree=stub)
    written = json.loads((root / "weights.lock.json").read_text())
    got = [(e["kind"], e.get("repo") or e["root"], e["path"]) for e in written["entries"]]
    assert got == sorted(got)
    assert "skip.txt" not in [e["path"] for e in written["entries"]]
    lfs = next(e for e in written["entries"] if e["path"] == "model.safetensors")
    assert (lfs["sha256"], lfs["size"]) == ("c" * 64, 99)
    small = next(e for e in written["entries"] if e["path"] == "zz.json")
    assert (small["git_sha1"], small["size"]) == ("b" * 40, 5)
    assert Manifest.load(root).weights is not None


class Page:
    def __init__(self, items, nxt=None):
        self.body, self.headers = json.dumps(items).encode(), {}
        if nxt:
            self.headers["Link"] = f'<{nxt}>; rel="next"'

    def read(self, n=-1):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_fetch_tree_follows_pagination(monkeypatch):
    seen = []

    def urlopen(req, timeout):
        seen.append(req.full_url)
        n = len(seen)
        return Page([{"path": f"f{n}"}], None if n == 3 else f"https://huggingface.co/page{n + 1}")

    monkeypatch.setattr(weights.urllib.request, "urlopen", urlopen)
    assert [i["path"] for i in weights.fetch_tree(REPO, REV)] == ["f1", "f2", "f3"]
    assert seen[1:] == ["https://huggingface.co/page2", "https://huggingface.co/page3"]


def test_fetch_tree_gives_up_after_100_pages(monkeypatch):
    monkeypatch.setattr(
        weights.urllib.request, "urlopen", lambda req, timeout: Page([], "https://huggingface.co/again")
    )
    with pytest.raises(weights.WeightError, match="100 pages"):
        weights.fetch_tree(REPO, REV)


def test_lock_tool_warns_when_a_repo_matches_nothing(make_plugin, capsys):
    root = make_plugin(lock=None)
    weights.write_lock(root, fetch_tree=lambda repo, rev: tree(("skip.txt", False)))
    assert f"no files in {REPO}" in capsys.readouterr().err


def test_lock_tool_warns_when_the_lock_is_too_big_to_share(make_plugin, capsys):
    # bug: a lock whose bitmap cannot fit one reply is written without a word, and nobody can share it
    root = make_plugin(lock=None)
    items = [{"type": "file", "path": f"f{i}.json", "oid": "b" * 40, "size": 5} for i in range(12001)]
    weights.write_lock(root, fetch_tree=lambda repo, rev: items)
    assert "12002 entries" in capsys.readouterr().err  # the sample's own `files` entry is one more
    weights.write_lock(root, fetch_tree=lambda repo, rev: items[:11999])  # exactly 12000: fits
    assert capsys.readouterr().err == ""


def test_lock_tool_refuses_a_bad_lock_and_keeps_the_old_one(make_plugin):
    root = make_plugin()
    before = (root / "weights.lock.json").read_text()
    bad = [{"type": "file", "path": "../x.json", "oid": "b" * 40, "size": 5}]
    with pytest.raises(ManifestError, match="'path' must be a relative path"):
        weights.write_lock(root, fetch_tree=lambda repo, rev: bad)
    assert (root / "weights.lock.json").read_text() == before
    assert [p.name for p in root.iterdir() if p.name.endswith(".tmp")] == []
