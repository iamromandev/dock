"""The real plugins: each declares [weights], ships a lock that loads, and its loader pins the same revision."""

import ast
import re
from pathlib import Path

import pytest
from hostkit.manifest import Manifest

PLUGINS = Path(__file__).resolve().parents[5] / "plugins"
NAMES = ("bgremove", "ocr", "music", "image", "transcribe", "narrate", "lipsync")
HF = NAMES[:-1]


def sources(name: str) -> str:
    return "\n".join(p.read_text() for p in sorted((PLUGINS / name / "server" / "src").glob("*.py")))


@pytest.mark.parametrize("name", NAMES)
def test_plugin_declares_weights_and_its_lock_loads(name):
    # bug: a plugin without [weights], or a lock that does not match the declaration
    spec = Manifest.load(PLUGINS / name).weights
    assert spec is not None and spec.lock
    assert bool(spec.hf) == (name in HF) and bool(spec.files) == (name == "lipsync")


@pytest.mark.parametrize("name", HF)
def test_loader_pins_the_declared_revision(name):
    # bug: the lock names one commit and the loader asks for another, so the copied files are never read
    spec = Manifest.load(PLUGINS / name).weights
    text = sources(name)
    for repo in spec.hf:
        assert f'REVISION = "{repo.revision}"' in text, repo.repo
    # bug: a loader that downloads a narrower or wider file set than the lock lists, so the copy is never enough
    patterns = [ast.literal_eval(m) for m in re.findall(r"allow_patterns=(\[[^\]]*\])", text)]
    if name in ("image", "transcribe", "narrate"):
        assert patterns == [list(spec.hf[0].include)]
    # bug: music loads one of its two parts from the unpinned `main`, which the copied files do not cover
    if name == "music":
        assert patterns == [] and len(re.findall(r"from_pretrained\(REPO, revision=REVISION\)", text)) == 2
        assert text.count("from_pretrained(") == 2


def test_lipsync_hashes_are_the_ones_its_loader_pins():
    # bug: a file in the lock whose hash differs from what the server accepts
    text = sources("lipsync")
    for f in Manifest.load(PLUGINS / "lipsync").weights.files:
        assert f.sha256 in text and f.path in text, f.path


@pytest.mark.parametrize("name", NAMES)
def test_readme_tells_how_to_copy_weights_from_a_peer(name):
    # bug: the feature exists but a user of the plugin cannot find it
    assert f"dock mesh pull {name}" in (PLUGINS / name / "README.md").read_text()
