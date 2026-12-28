"""A host hears that a run has to build an image first (`building`). The runtime is a stand-in script."""

from __future__ import annotations

from test_broker import chat, env, go
from test_catalog import make_plugin

from hostkit import isolation
from hostkit.store import Store

__all__ = ["env"]  # a fixture


# AC22. Bug caught: the message comes after the build, or for every run although the image is there.
def test_a_build_is_said_before_it_starts_and_only_then(tmp_path):
    calls, runtime = tmp_path / "calls", tmp_path / "docker"
    runtime.write_text(
        f'#!/bin/sh\necho "$1" >> "{calls}"\n'
        f'if [ "$1" = build ]; then touch "{tmp_path}/built"; elif [ ! -e "{tmp_path}/built" ]; then exit 1; fi\n'
    )
    runtime.chmod(0o755)
    store = Store(tmp_path / "home", notice=lambda _text: None)
    m = store.install(make_plugin(tmp_path / "src", "p", "dev.t.p"))
    (store.home / "config.toml").write_text(f'[container]\nruntime = "{runtime}"\n')
    seen = []
    for _ in range(2):
        isolation.prepare(store, m, building=lambda: seen.append(calls.read_text().split()))
    assert seen == [["image"]] and calls.read_text().split() == ["image", "build", "image"]


# AC22. Bug caught: the model plugin that a call starts has no user interface of its own, so its build goes unsaid or
# fails the call.
def test_the_build_of_the_model_plugin_is_said_to_the_run_that_calls_it(env, tmp_path, monkeypatch):
    session, caller, events, _ = env
    real = isolation.prepare

    def prepare(*args, building=None, **kw):
        if building is not None:
            building()
        return real(*args, **kw)

    monkeypatch.setattr(isolation, "prepare", prepare)
    session.building = lambda ui, plugin_id: ui.warn(f"building {plugin_id}")
    result, _ = go(session, caller, tmp_path, [chat("echo:x")])
    assert result["outputs"]["replies"][0]["result"]["content"] == "x"
    said = [e for e in events if e[1] == "warn"]
    assert said == [(caller.id, "warn", f"building {pid}") for pid in (caller.id, "dev.dock.llm")]
