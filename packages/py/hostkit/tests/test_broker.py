"""llm.chat: the host routes a plugin's model call to dev.dock.llm (LlmBroker) and answers it later (Deferred).

No runtime needed: both plugins run as plain Python processes (isolation.prepare is replaced), so these tests
watch the host's routing, queuing, cancels and cleanup, not the container.
"""

import base64
import dataclasses
import hashlib
import json
import os
import shutil
import statistics
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from hostkit import broker
from hostkit import isolation
from hostkit.lifecycle import Session
from hostkit.store import Store
from test_lifecycle_seams import RecordingUI

FIXTURES = ROOT / "tests" / "fixtures"
LLM, CALLER = FIXTURES / "llmfake", FIXTURES / "llmcaller"
PREPARED: list = []  # (plugin id, work_dir) of each isolation.prepare call
PICKED: dict = {}  # plugin id -> the picked files its isolation.prepare call got


class BarUI(RecordingUI):
    def bar(self, p):
        self.events.append((self.plugin_id, "bar", p))


@pytest.fixture
def env(tmp_path, monkeypatch):
    """(session, caller manifest, events, pids file) for a home with the fake llm and the caller installed."""
    home = tmp_path / "home"
    home.mkdir()
    store = Store(home)
    store.install(LLM)
    store.install(CALLER)
    pids = tmp_path / "pids"
    pids.touch()

    PREPARED.clear()
    PICKED.clear()

    def prepare(store, m, cwd=None, work_dir=None, **kw):
        PREPARED.append((m.id, work_dir))
        PICKED[m.id] = kw.get("picked", ())
        script = Path(m.root) / "main.py"
        return isolation.Launch(
            [sys.executable, str(script)],
            {**os.environ, "FAKE_LLM_PIDS": str(pids)},
            runtime="true",
            container="none",
        )

    monkeypatch.setattr(isolation, "prepare", prepare)
    events = []
    session = Session(store, lambda pid: BarUI(pid, events))
    yield session, store.get("dev.dock.llmcaller"), events, pids
    session.close()


def go(session, manifest, tmp_path, calls, **opts):
    """Runs the caller's go; returns (its result, the answers it recorded in order)."""
    record = tmp_path / "record"
    record.write_text("")
    result = session.invoke_inputs(manifest, "go", {"calls": calls, "record": str(record), **opts})
    return result, [json.loads(line) for line in record.read_text().splitlines()]


def chat(text, **extra):
    return {"system": "sys", "text": text, **extra}


def starts(pids):
    return [line for line in pids.read_text().splitlines() if line != "overlap"]


def gone(pid, within=3.0):
    end = time.monotonic() + within
    while time.monotonic() < end:
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        time.sleep(0.05)
    return False


def test_three_calls_at_once_reuse_one_llm_one_at_a_time_and_it_stops_after_the_run(env, tmp_path):
    # bug: a second llm is started per call, two invokes are sent at once, answers are crossed between ids,
    # or the llm outlives the run
    session, caller, _, pids = env
    result, _ = go(
        session, caller, tmp_path, [chat("slow"), chat("echo:two"), chat("echo:three")], together=True
    )
    replies = result["outputs"]["replies"]
    assert [r["result"]["content"] for r in replies] == ["slow", "two", "three"]
    assert "overlap" not in pids.read_text()
    (pid,) = starts(pids)
    assert gone(pid)
    assert [p.manifest.id for p in session.procs] == ["dev.dock.llmcaller"]


def test_the_llm_gets_none_of_the_picked_files_of_the_run(env, tmp_path):
    # bug: every plugin of the session gets the files, so one that may read files sees what was picked for another
    session, caller, _, _ = env
    session.picked = (isolation.Picked("/films/a.mp4", "a.mp4"),)
    go(session, caller, tmp_path, [chat("echo:x")])
    assert {"dev.dock.llmcaller": session.picked, "dev.dock.llm": ()} == PICKED


def test_a_format_object_reaches_the_llm_as_a_json_string(env, tmp_path):
    # bug: the schema object is passed on as is, which the llm's string input rejects
    session, caller, _, _ = env
    result, _ = go(session, caller, tmp_path, [chat("echo:x", format={"type": "object"})])
    assert json.loads(result["outputs"]["replies"][0]["result"]["format"]) == {"type": "object"}


@pytest.mark.parametrize(
    ("params", "message"),
    [
        (chat("x" * 300_000), "text is over 256 KB"),
        (chat("x", format="{}"), "format must be a JSON object"),
        ({"system": "s"}, "llm.chat needs text as a string"),
        (chat("x", timeout=1.5), "timeout must be an integer"),
        (chat("x", timeout=True), "timeout must be an integer"),
        (chat("x", model=1), "model must be a string"),
        (chat("x", num_ctx="8192"), "num_ctx must be an integer"),
    ],
)
def test_params_over_the_limits_get_32602_and_start_nothing(env, tmp_path, params, message):
    # bug: the size or type is checked by the llm only, so a huge request starts a container first
    session, caller, _, pids = env
    _, answers = go(session, caller, tmp_path, [params])
    assert answers[0]["error"] == {"code": -32602, "message": message}
    assert starts(pids) == []


def b64(data):
    return base64.b64encode(data).decode("ascii")


JPEG, PNG, WEBP = b"\xff\xd8\xff\xe0", b"\x89PNG\r\n\x1a\n", b"RIFF\x00\x00\x00\x00WEBP"


@pytest.mark.parametrize("magic", [JPEG, PNG, WEBP], ids=["jpeg", "png", "webp"])
def test_an_image_of_2_mb_reaches_the_llm_unchanged_and_its_confirmation_comes_back(env, tmp_path, magic):
    # bug: the broker drops the image, re-encodes or cuts it, refuses one of the three formats or the limit itself
    session, caller, _, _ = env
    data = magic + bytes(range(256)) * 7813
    data = data[:2_000_000]
    _, answers = go(session, caller, tmp_path, [chat("echo:x", image=b64(data))])
    assert answers[0]["result"]["image"] is True
    assert answers[0]["result"]["sha256"] == hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize(
    ("image", "message"),
    [
        (7, "image must be a string"),
        ("!!!!", "image is not valid base64"),
        (b64(JPEG)[:4] + "\n" + b64(JPEG)[4:], "image is not valid base64"),
        ("é" * 8, "image is not valid base64"),
        (b64(JPEG + bytes(2_000_001 - len(JPEG))), "image is over 2 MB"),
        ("!" * 3_000_000, "image is over 2 MB"),
        (b64(b"GIF89a" + bytes(20)), "image must be a JPEG, PNG or WEBP"),
        (b64(b"RIFF\x00\x00\x00\x00WAVE"), "image must be a JPEG, PNG or WEBP"),
        ("", "image must be a JPEG, PNG or WEBP"),
    ],
    ids=["number", "broken", "line-break", "non-ascii", "one-byte-over", "huge", "gif", "wav", "empty"],
)
def test_a_wrong_image_gets_32602_and_starts_nothing(env, tmp_path, image, message):
    # bug: a wrong image is found by the llm or the model only, after a container was started
    session, caller, _, pids = env
    _, answers = go(session, caller, tmp_path, [chat("x", image=image)])
    assert answers[0]["error"] == {"code": -32602, "message": message}
    assert starts(pids) == []


def test_an_llm_without_an_image_input_refuses_an_image_before_it_starts(env, tmp_path):
    # bug: an old llm ignores the input, and the model describes a picture it never saw
    session, caller, _, pids = env
    old = tmp_path / "oldllm"
    shutil.copytree(LLM, old)
    manifest = (old / "plugin.toml").read_text()
    (old / "plugin.toml").write_text(
        "".join(line for line in manifest.splitlines(True) if 'name = "image"' not in line)
    )
    session.store.install(old)
    _, answers = go(session, caller, tmp_path, [chat("x", image=b64(JPEG))])
    assert answers[0]["error"] == {"code": -32000, "message": broker.TOO_OLD}
    assert starts(pids) == []
    _, answers = go(session, caller, tmp_path, [chat("echo:text")])
    assert answers[0]["result"]["content"] == "text"


def test_nothing_of_the_image_is_in_the_hosts_logs_or_errors(env, tmp_path):
    # bug: the broker logs its inputs, or quotes the image in an error
    session, caller, events, _ = env
    image = b64(JPEG + b"SECRETPICTUREBYTES" * 20)
    bad = image + "!"
    calls = [chat("chatty:ok", image=image), chat("fail", image=image), chat("x", image=bad)]
    _, answers = go(session, caller, tmp_path, calls)
    assert answers[0]["result"]["image"] is True  # it did go through the broker
    session.close()
    logs = [p.read_text(errors="replace") for p in session.store.home.rglob("*.log")]
    assert logs
    everything = "".join(logs) + json.dumps([events, [a.get("error") for a in answers]])
    assert image[8:40] not in everything


def test_an_llm_chat_without_an_id_is_ignored(env, tmp_path):
    # bug: a notification queues a chat nobody can take the answer of (here: one that crashes the llm)
    session, caller, _, pids = env
    result, _ = go(session, caller, tmp_path, [chat("echo:x")], notify=[chat("crash")])
    assert result["outputs"]["replies"][0]["result"]["content"] == "x"
    assert len(starts(pids)) == 1


def test_a_plugin_without_the_llm_permission_gets_32601(env, tmp_path):
    # bug: llm.chat is offered to every plugin, so any plugin could reach the model (and the network)
    session, caller, _, pids = env
    plain = dataclasses.replace(caller, permissions=[])
    _, answers = go(session, plain, tmp_path, [chat("echo:x")])
    assert answers[0]["error"]["code"] == -32601
    assert starts(pids) == []


def test_without_the_llm_installed_the_caller_is_told_to_install_it(env, tmp_path):
    # bug: a missing dev.dock.llm hangs the caller or raises in the host instead of answering the request
    session, caller, _, _ = env
    session.store.remove("dev.dock.llm")
    _, answers = go(session, caller, tmp_path, [chat("echo:x")])
    assert answers[0]["error"] == {"code": -32000, "message": broker.NOT_INSTALLED}


def test_a_failed_chat_answers_its_error_log_and_progress_is_forwarded_under_the_callers_bar(env, tmp_path):
    # bug: the llm's own bar id leaks into the caller's view, its output/table reach the caller, or a failed chat
    # answers without the llm's message
    session, caller, events, _ = env
    # or a forwarded bar gets another id than the caller's own bar (a second bar) or keeps the llm's per-chat `done`
    session, caller, events, _ = env
    _, answers = go(session, caller, tmp_path, [chat("chatty:ok"), chat("chatty:two"), chat("fail")])
    assert answers[0]["result"]["content"] == "ok"
    assert answers[2]["error"] == {"code": -32000, "message": "the model's answer was cut off"}
    shown = [(pid, kind, p) for pid, kind, p in events if kind in ("bar", "log", "output", "table")]
    bars = [
        ("dev.dock.llmcaller", "bar", {"id": "llmcaller", "label": "llm", "percent": 50}),
        ("dev.dock.llmcaller", "log", "asking"),
        ("dev.dock.llmcaller", "bar", {"id": "llmcaller", "label": "llm", "percent": 100}),
    ]
    assert shown == bars * 2


def test_an_llm_crash_fails_that_call_and_the_next_call_starts_a_fresh_llm(env, tmp_path):
    # bug: the call waits forever on a dead llm, or the dead process is reused for the next call
    session, caller, _, pids = env
    _, answers = go(session, caller, tmp_path, [chat("crash"), chat("echo:again")])
    assert answers[0]["error"] == {"code": -32000, "message": "dev.dock.llm stopped unexpectedly"}
    assert answers[1]["result"]["content"] == "again"
    assert len(starts(pids)) == 2


def cancel_when_llm_runs(session, pids, delay=0.3):
    def watch():
        end = time.monotonic() + 10
        while not starts(pids) and time.monotonic() < end:
            time.sleep(0.02)
        time.sleep(delay)
        session.cancel()

    threading.Thread(target=watch, daemon=True).start()


def test_a_cancel_answers_the_running_and_queued_calls_32800_and_stops_the_llm(env, tmp_path):
    # bug: the cancel waits for the model, leaves the queued call to start later, or leaves the llm running
    session, caller, _, pids = env
    record = tmp_path / "record"
    record.write_text("")
    session.begin()
    cancel_when_llm_runs(session, pids)
    started = time.monotonic()
    result = session.invoke_inputs(
        caller, "go", {"calls": [chat("hang"), chat("echo:queued")], "together": True, "record": str(record)}
    )
    assert result == {"exit_code": 130}
    answers = [json.loads(line) for line in record.read_text().splitlines()]
    assert [a["error"]["code"] for a in answers] == [-32800, -32800]
    assert time.monotonic() - started < 1.5 + 0.3 + 1.0  # cancel within 1.5 s of being asked (plus the start)
    (pid,) = starts(pids)
    assert gone(pid)


def test_a_caller_that_exits_mid_call_leaves_no_llm_running(env, tmp_path):
    # bug: the llm keeps working for a caller that is gone, and outlives the run
    session, caller, _, pids = env
    with pytest.raises(Exception, match="exited"):
        go(session, caller, tmp_path, [chat("hang")], together=True, exit=True)
    end = time.monotonic() + 5
    while not starts(pids) and time.monotonic() < end:
        time.sleep(0.02)
    for pid in starts(pids):
        assert gone(pid)
    assert session.procs == []


def test_the_host_adds_at_most_50_ms_per_call(env, tmp_path):
    # bug: the deferred answer waits on a poll interval (e.g. a pump timeout) instead of going out at once
    session, caller, _, _ = env
    result, _ = go(session, caller, tmp_path, [chat("echo:x")] * 21)
    assert statistics.median(result["outputs"]["seconds"][1:]) <= 0.05  # the first one starts the llm


def test_an_llm_that_dies_after_starting_is_started_at_most_once_per_call(env, tmp_path, monkeypatch):
    # bug: the broker restarts a dead llm for the same queued call over and over (an endless loop)
    monkeypatch.setenv("FAKE_LLM_DIE", "1")
    session, caller, _, pids = env
    start = session.start

    def start_and_wait_for_its_exit(
        manifest, ui, **options
    ):  # the llm is dead before the broker hands it the call
        proc = start(manifest, ui, **options)
        if manifest.id == broker.LLM_ID:
            proc.proc.wait(timeout=5)
        return proc

    monkeypatch.setattr(session, "start", start_and_wait_for_its_exit)
    _, answers = go(session, caller, tmp_path, [chat("echo:a"), chat("echo:b")], together=True)
    assert [a["error"] for a in answers] == [{"code": -32000, "message": broker.CRASHED}] * 2
    assert 1 <= len(starts(pids)) <= 2


def test_a_cancel_while_the_llm_starts_answers_32800_and_leaves_no_llm(env, tmp_path, monkeypatch):
    # bug: a cancel during the llm's initialize is lost (the call waits for the start) or the half-started llm stays
    monkeypatch.setenv("FAKE_LLM_INIT_DELAY", "3")
    session, caller, _, pids = env
    record = tmp_path / "record"
    record.write_text("")
    session.begin()
    cancel_when_llm_runs(session, pids, delay=0.2)
    started = time.monotonic()
    result = session.invoke_inputs(caller, "go", {"calls": [chat("echo:x")], "record": str(record)})
    assert result == {"exit_code": 130}
    assert time.monotonic() - started < 2.5
    assert [json.loads(line)["error"]["code"] for line in record.read_text().splitlines()] == [-32800]
    (pid,) = starts(pids)
    assert gone(pid)


def test_each_flow_step_gets_its_own_llm_without_the_work_folder_and_it_stops_with_the_step(env, tmp_path):
    # bug: dev.dock.llm gets the flow's work folder mounted read-write, outlives its step, or a second invoke
    # in the same session reuses the closed broker
    session, caller, _, pids = env
    session.work_dir = tmp_path / "work"
    for step in ("one", "two"):
        result, _ = go(session, caller, tmp_path, [chat(f"echo:{step}")])
        assert result["outputs"]["replies"][0]["result"]["content"] == step
        assert session.broker is None
        assert gone(starts(pids)[-1])
    prepared = list(PREPARED)
    assert prepared == [
        ("dev.dock.llmcaller", session.work_dir),
        ("dev.dock.llm", None),
        ("dev.dock.llm", None),
    ]


def test_in_docker_the_llm_container_is_gone_when_the_run_ends(tmp_path):
    # bug: the llm's container is left running (or stopped but not removed) after the caller's invoke
    import dockenv

    dockenv.require_runtime()
    store = Store(tmp_path / "home", notice=lambda _message: None)
    store.install(LLM)
    caller = store.install(CALLER)
    wrapper, calls = dockenv.recording_runtime(tmp_path)
    dockenv.write_config(store.home, dockenv.require_runtime())
    dockenv.prebuild(store.home, [caller.id, broker.LLM_ID])
    dockenv.write_config(store.home, wrapper)
    work = tmp_path / "work"
    work.mkdir()
    session = Session(store, lambda pid: RecordingUI(pid, []), work_dir=work)
    try:
        result, _ = go(session, caller, work, [chat("echo:x")])
        assert result["outputs"]["replies"][0]["result"]["content"] == "x"
        names = [c[c.index("--name") + 1] for c in dockenv.calls_in(calls) if c[:1] == ["run"]]
        (name,) = [n for n in names if n.startswith("dock-dev-dock-llm-")]
        end = time.monotonic() + 15
        while dockenv.container_exists(name) and time.monotonic() < end:
            time.sleep(0.1)
        assert not dockenv.container_exists(name)
    finally:
        session.close()
