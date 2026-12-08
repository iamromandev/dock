"""How the model is fetched: from the local cache first, from the network only when it is not cached."""

import os

import pytest

import engine


def test_the_cache_is_tried_first_and_no_download_happens_when_it_hits(monkeypatch):
    calls = []

    def loader(repo, **kw):
        calls.append(kw["local_files_only"])
        return "model"

    monkeypatch.delenv("HF_HUB_DISABLE_TELEMETRY", raising=False)
    assert engine.load_pretrained(loader, revision="r") == "model"
    assert calls == [True]
    assert os.environ["HF_HUB_DISABLE_TELEMETRY"] == "1"


def test_a_cache_miss_falls_back_to_a_download_of_the_same_revision():
    calls = []

    def loader(repo, **kw):
        calls.append((repo, kw["local_files_only"], kw["revision"]))
        if kw["local_files_only"]:
            raise OSError("not cached")
        return "model"

    assert engine.load_pretrained(loader, revision="r") == "model"
    assert calls == [(engine.REPO, True, "r"), (engine.REPO, False, "r")]


def test_a_failing_download_is_not_hidden():
    def loader(repo, **kw):
        raise OSError("offline")

    with pytest.raises(OSError, match="offline"):
        engine.load_pretrained(loader, revision="r")
