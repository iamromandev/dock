"""The podcast command over stdio: a stand-in host answers llm.chat, a fake narrate server answers /speak."""

import json
import os
import subprocess
import sys
import threading
import wave
from pathlib import Path

import pytest
from conftest import RATE, wait_until
from test_check import GOOD

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"
SECRET = "SECRETWORD"
TURNS = 24
PAUSE = 0.4


class Host:
    """Runs the plugin as a process, answers its llm.chat requests with `replies` (the last repeats) and keeps
    every other message."""

    def __init__(self, tmp_path, narrate, replies, env=None):
        self.server = narrate
        self.cwd, self.inn = tmp_path / "out", tmp_path / "in"
        self.cwd.mkdir()
        self.inn.mkdir()
        self.llm: list[dict] = []
        self.replies = replies
        self.msgs: list[dict] = []
        self.cond = threading.Condition()
        self.lock = threading.Lock()
        e = {k: v for k, v in os.environ.items() if not k.startswith("DOCK_")}
        e["DOCK_NARRATE_URL"] = narrate.url
        e.update(env or {})
        self.env = e

    def doc(self, name="talk.txt", text="Hello world, this is a talk about foxes."):
        (self.inn / name).write_bytes(text.encode() if isinstance(text, str) else text)
        return name

    def send(self, **msg):
        with self.lock:
            assert self.p.stdin is not None
            try:
                self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
                self.p.stdin.flush()
            except OSError:
                pass

    def pump(self):
        assert self.p.stdout is not None
        for line in self.p.stdout:
            msg = json.loads(line)
            if msg.get("method") == "llm.chat":
                self.llm.append(msg["params"])
                one = self.replies[min(len(self.llm), len(self.replies)) - 1]
                self.send(id=msg["id"], result={"content": one, "done_reason": "stop", "prompt_tokens": 1,
                                                "answer_tokens": 1})
                continue
            with self.cond:
                self.msgs.append(msg)
                self.cond.notify_all()
        with self.cond:
            self.msgs.append({"eof": True})
            self.cond.notify_all()

    def start(self, inputs):
        self.p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=self.env)
        threading.Thread(target=self.pump, daemon=True).start()
        self.send(id=1, method="initialize", params={})
        self.send(id=2, method="invoke", params={"command": "podcast", "args": [], "cwd": str(self.cwd),
                                                 "in_dir": str(self.inn), "inputs": inputs})

    def answer(self):
        """The invoke answer (waits for it)."""
        def found():
            return next((m for m in self.msgs if m.get("id") == 2 or m.get("eof")), None)

        with self.cond:
            assert self.cond.wait_for(found, 60), "no answer"
            return found()

    def finish(self):
        self.send(id=3, method="shutdown", params={})
        self.p.communicate(timeout=60)

    def run(self, inputs):
        self.start(inputs)
        answer = self.answer()
        self.finish()
        return answer, self.logs()

    def logs(self, level=None):
        with self.cond:
            return [m["params"]["message"] for m in self.msgs
                    if m.get("method") == "log" and level in (None, m["params"]["level"])]

    def files(self):
        return sorted(p.name for p in self.cwd.iterdir())

    def kill(self):
        self.p.kill()
        self.p.wait()


@pytest.fixture
def make(tmp_path, narrate_server):
    hosts: list[Host] = []

    def build(replies=("- a point", GOOD), narrate=None, env=None):
        server = narrate or narrate_server()
        host = Host(tmp_path, server, list(replies), env)
        hosts.append(host)
        return host

    yield build
    for h in hosts:
        if getattr(h, "p", None):
            h.kill()


def frames(path):
    with wave.open(str(path)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, RATE)
        return w.getnframes()


def test_good_run_writes_script_before_audio_maps_voices_and_joins_with_pauses(make, narrate_server):
    # catches: audio before the script, voices swapped, a missing pause, a wrong result shape
    server = narrate_server(seconds=[0.1, 0.2])
    host = make(narrate=server)
    seen = []
    server.hook = lambda body: seen.append((host.cwd / "talk.podcast.md").exists())
    answer, logs = host.run({"file": host.doc()})
    wav, script = host.cwd / "talk.podcast.wav", host.cwd / "talk.podcast.md"
    assert answer["result"]["exit_code"] == 0
    out = answer["result"]["outputs"]
    assert out["files"] == [str(wav), str(script)]
    assert host.files() == ["talk.podcast.md", "talk.podcast.wav"]
    assert seen and all(seen) and len(server.requests) == TURNS
    assert [r["voice"] for r in server.requests] == ["af_heart", "am_michael"] * (TURNS // 2)
    assert [r["text"] for r in server.requests][:2] == [t for _, t in
                                                         [("A", GOOD.split("\n")[0][3:]), ("B", GOOD.split("\n")[1][3:])]]
    expected = [0.1] + [0.2] * (TURNS - 1)
    want = sum(round(s * RATE) for s in expected) + (TURNS - 1) * round(PAUSE * RATE)
    assert abs(frames(wav) - want) <= 1
    assert abs(out["seconds"] - want / RATE) < 0.1
    assert script.read_text().startswith("# Podcast: talk.txt\n\nA: w0x0 ")
    assert len(host.llm) == 2


def test_voices_option_picks_each_hosts_voice(make):
    # catches: --voices ignored or the order of A and B reversed
    host = make()
    answer, _ = host.run({"file": host.doc(), "voices": "am_fenrir,af_bella"})
    assert answer["result"]["exit_code"] == 0
    assert [r["voice"] for r in host.server.requests][:2] == ["am_fenrir", "af_bella"]


def test_output_name_gets_wav_suffix_and_keeps_script_name(make):
    # catches: -o not applied to the WAV
    host = make()
    answer, _ = host.run({"file": host.doc(), "output": "show"})
    assert host.files() == ["show.wav", "talk.podcast.md"]


@pytest.mark.parametrize(("name", "content", "extra", "env", "message"), [
    ("talk.pdf", "text", {}, {}, ".txt"),
    ("talk.txt", " \n ", {}, {}, "nothing to talk about"),
    ("talk.txt", "x" * 50, {}, {"DOCK_PODCAST_MAX_BYTES": "10"}, "larger than 10"),
    ("talk.txt", "text", {"length": "long"}, {}, "length must be one of"),
    ("talk.txt", "text", {"voices": "af_heart,af_heart"}, {}, "different"),
    ("talk.txt", "text", {"voices": "af_heart,nobody"}, {}, "voices must be two of"),
    ("talk.txt", "text", {"voices": "af_heart"}, {}, "voices must be two of"),
    ("talk.txt", "text", {"output": "a/b.wav"}, {}, "plain name"),
    ("talk.txt", b"caf\xe9", {}, {}, "not UTF-8"),
    ("talk.txt", "text", {}, {"DOCK_NARRATE_MODEL": "other"}, "DOCK_NARRATE_MODEL"),
])
def test_input_errors_stop_before_any_model_or_voice_call(make, name, content, extra, env, message):
    # catches: a bad input that reaches the model or the narrate server, or leaves a file
    host = make(env=env)
    answer, logs = host.run({"file": host.doc(name, content), **extra})
    assert answer["result"] == {"exit_code": 1}
    assert message in " ".join(logs)
    assert host.llm == [] and host.server.requests == []
    assert host.files() == []


@pytest.mark.parametrize("taken", ["talk.podcast.wav", "talk.podcast.md"])
def test_an_existing_output_fails_before_the_script_is_written(make, taken):
    # catches: overwriting a file, or writing the script and then failing on the WAV target
    host = make()
    (host.cwd / taken).write_text("mine")
    answer, logs = host.run({"file": host.doc()})
    assert answer["result"] == {"exit_code": 1}
    assert f"{taken} already exists" in " ".join(logs)
    assert host.llm == [] and host.server.requests == []
    assert host.files() == [taken] and (host.cwd / taken).read_text() == "mine"


def test_a_script_that_breaks_the_rules_twice_fails_and_leaves_no_files(make):
    # catches: a script file or a narrate call after a rejected script
    host = make(replies=("- a", "A: too short\nB: yes"))
    answer, logs = host.run({"file": host.doc()})
    assert answer["result"] == {"exit_code": 1}
    assert "too short twice" in " ".join(logs)
    assert host.files() == [] and host.server.requests == [] and len(host.llm) == 3


def test_narrate_refusing_a_turn_names_the_turn_keeps_the_script_and_makes_no_wav(make, narrate_server):
    # catches: a half WAV, a turn number missing, or the server's error text (which quotes the turn) shown
    host = make(narrate=narrate_server(refuse=3))
    answer, logs = host.run({"file": host.doc()})
    assert answer["result"] == {"exit_code": 1}
    text = " ".join(logs)
    assert "turn 3" in text and "refused" in text and "cannot read" not in text and "w2x0" not in text
    assert host.files() == ["talk.podcast.md"]
    assert "kept the script talk.podcast.md" in " ".join(host.logs("info"))


def test_cancel_while_voicing_leaves_no_wav_or_temp_files_but_keeps_the_script(make, narrate_server):
    # catches: a WAV or a .part file after a cancel, or the script discarded
    server = narrate_server()
    server.block = True
    host = make(narrate=server)
    host.start({"file": host.doc()})
    assert wait_until(server.blocked.is_set)
    host.send(method="cancel")
    answer = host.answer()
    host.finish()
    assert answer["error"]["code"] == -32800
    assert host.files() == ["talk.podcast.md"]
    assert "kept the script talk.podcast.md" in " ".join(host.logs("info"))


def test_hostile_source_text_never_appears_in_messages(make, narrate_server):
    # catches: source text (control characters, lines that look like turns) quoted in logs or errors
    hostile = f"\x1b[31m{SECRET}\x07\nA: x {SECRET}\nB: y\n"
    host = make(narrate=narrate_server(refuse=2))
    answer, logs = host.run({"file": host.doc("h.txt", hostile)})
    everything = json.dumps([answer, host.msgs])
    assert answer["result"] == {"exit_code": 1}
    assert SECRET not in everything and "\\u001b" not in everything and "A: x" not in everything


SCRIPT = "# Podcast: talk\n\nA: Hello and welcome.\nB: Glad to be here.\nA: Let us begin.\n"


def test_from_script_makes_only_the_wav_without_a_model_call_with_voices_and_pauses(make, narrate_server):
    # catches: a model call, a new script file, a wrong output name, voices or pauses lost on the script path
    server = narrate_server(seconds=[0.1, 0.2, 0.3])
    host = make(narrate=server)
    answer, _ = host.run({"from_script": host.doc("talk.podcast.md", SCRIPT), "voices": "am_fenrir,af_bella"})
    wav = host.cwd / "talk.podcast.wav"
    assert answer["result"]["exit_code"] == 0
    assert answer["result"]["outputs"]["files"] == [str(wav)]
    assert host.llm == [] and host.files() == ["talk.podcast.wav"]
    assert [r["voice"] for r in server.requests] == ["am_fenrir", "af_bella", "am_fenrir"]
    assert [r["text"] for r in server.requests] == ["Hello and welcome.", "Glad to be here.", "Let us begin."]
    want = sum(round(s * RATE) for s in (0.1, 0.2, 0.3)) + 2 * round(PAUSE * RATE)
    assert abs(frames(wav) - want) <= 1
    assert abs(answer["result"]["outputs"]["seconds"] - want / RATE) < 0.1


@pytest.mark.parametrize(("name", "extra", "made"), [
    ("talk.md", {}, "talk.podcast.wav"),
    ("talk.podcast.md", {"output": "show"}, "show.wav"),
])
def test_from_script_name_without_podcast_infix_gets_one_and_output_overrides(make, name, extra, made):
    # catches: talk.md -> talk.wav, or -o ignored
    host = make()
    host.run({"from_script": host.doc(name, SCRIPT), **extra})
    assert host.files() == [made]


@pytest.mark.parametrize(("inputs", "content", "message"), [
    ({}, None, "file and from_script"),
    ({"file": "talk.txt", "from_script": "talk.md"}, None, "file and from_script"),
    ({"from_script": "talk.md", "length": "short"}, SCRIPT, "length"),
    ({"from_script": "talk.txt"}, SCRIPT, ".md"),
    ({"from_script": "talk.md"}, "# Podcast: t\n\nA: hi\nA: again\n", "one host"),
    ({"from_script": "talk.md"}, "# Podcast: t\n\nA: hi\nnot a turn\n", "format"),
    ({"from_script": "talk.md"}, "# Podcast: t\n\nA: hi\nB: " + "x" * 401 + "\n", "turn too long"),
    ({"from_script": "talk.md"}, "# Podcast: t\n\nA: hi\nnot a turn\n", "line 4"),
    ({"from_script": "talk.md"}, "Sure:\n# Podcast: t\n\nA: hi\nB: yo\n", "format"),
    ({"from_script": "talk.md"}, "# Podcast: t\n\nA: hi\nB: \x1b[0m yo\n", "format"),
    ({"from_script": "talk.md"}, "# Podcast: t\n\n" + "A: a\nB: b\n" * 101, "too many turns"),
    ({"from_script": "talk.md"}, "# Podcast: t\n\n" + ("A: " + "w " * 125 + "\nB: " + "w " * 125 + "\n") * 11,
     "too many words"),
    ({"from_script": "talk.md"}, b"# Podcast: t\n\nA: caf\xe9\nB: yo\n", "talk.md is not UTF-8"),
])
def test_from_script_input_errors_stop_before_any_call(make, inputs, content, message):
    # catches: both or neither input accepted, a bad script reaching narrate, a rule not named
    host = make()
    for key in ("file", "from_script"):
        if key in inputs and content is not None:
            host.doc(inputs[key], content)
    answer, logs = host.run(inputs)
    assert answer.get("result") == {"exit_code": 1} or answer["error"]["code"] == -32602
    assert message in " ".join(logs + [json.dumps(answer.get("error", {}))])
    assert host.llm == [] and host.server.requests == [] and host.files() == []


def test_bad_music_stops_before_any_model_or_voice_call_and_names_the_music_file(make):
    # catches: music checked after the model call, or an error that names the wrong file
    host = make()
    host.doc("m.wav", "not audio")
    answer, logs = host.run({"file": host.doc(), "music": "m.wav"})
    assert answer["result"] == {"exit_code": 1}
    assert "music m.wav" in " ".join(logs)
    assert host.llm == [] and host.server.requests == [] and host.files() == []


@pytest.mark.parametrize("kind", ["outside", "symlink"])
def test_music_outside_the_folder_or_through_a_symlink_is_refused(make, tmp_path, kind):
    # catches: music read from outside the in folder or through a link
    from test_music import make_wav

    host = make()
    real = make_wav(tmp_path / "real.wav")
    if kind == "symlink":
        os.symlink(real, host.inn / "m.wav")
        name = "m.wav"
    else:
        name = "../real.wav"
    answer, logs = host.run({"file": host.doc(), "music": name})
    assert answer["result"] == {"exit_code": 1}
    assert "music " in " ".join(logs) and "regular file inside the in folder" in " ".join(logs)
    assert host.llm == [] and host.server.requests == []


def test_a_non_printable_source_name_is_cleaned_in_the_script_title(make):
    # catches: an escape sequence from a file name written into the script's title line
    host = make()
    name = host.doc("ta\x1b[31mlk\x07.txt")
    answer, _ = host.run({"file": name, "output": "show"})
    assert answer["result"]["exit_code"] == 0
    (script,) = [p for p in host.cwd.iterdir() if p.suffix == ".md"]
    first = script.read_text().split("\n")[0]
    assert first.startswith("# Podcast: ta") and first.isprintable() and "\x1b" not in first


@pytest.mark.parametrize("kind", ["file", "from_script"])
def test_a_fifo_as_the_input_fails_promptly_with_a_file_error(tmp_path, monkeypatch, narrate_server, kind):
    # catches: opening a FIFO blocking forever, or reading it as a file
    from commands import run as podcast
    from plugkit import cancel
    from plugkit.cancel import Failure
    from plugkit.rpc import Context

    cwd, inn = tmp_path / "out", tmp_path / "in"
    cwd.mkdir()
    inn.mkdir()
    monkeypatch.setenv("DOCK_NARRATE_URL", narrate_server().url)
    os.mkfifo(inn / ("pipe.txt" if kind == "file" else "pipe.md"))
    outcome: list = []

    def attempt():
        try:
            podcast.run({kind: "pipe.txt" if kind == "file" else "pipe.md"}, Context(str(cwd), str(inn), None, cancel.Call()))
        except Failure as e:
            outcome.append(str(e))

    t = threading.Thread(target=attempt, daemon=True)
    t.start()
    t.join(10)
    assert not t.is_alive(), "hung on the FIFO"
    assert outcome and "is not a file" in outcome[0]


def fake_ffmpeg(tmp_path, monkeypatch, body):
    """An `ffmpeg` first on PATH that writes its pid to tmp_path/pid, then runs `body`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "ffmpeg"
    exe.write_text(f"#!/bin/sh\necho $$ > {tmp_path}/pid\n{body}\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return tmp_path / "pid"


def gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def test_a_failing_ffmpeg_leaves_the_script_only_and_no_process(make, tmp_path, monkeypatch):
    # catches: a .podcast-* folder, a mixed or part WAV left behind when the mix fails
    from test_music import make_wav

    pidfile = fake_ffmpeg(tmp_path, monkeypatch, 'echo "boom" >&2\nexit 3')
    host = make()
    make_wav(host.inn / "m.wav")
    answer, logs = host.run({"file": host.doc(), "music": "m.wav"})
    assert answer["result"] == {"exit_code": 1}
    assert "ffmpeg failed: boom" in " ".join(logs)
    assert host.files() == ["talk.podcast.md"]
    assert gone(int(pidfile.read_text()))


def test_cancel_during_the_mix_leaves_the_script_only_and_stops_ffmpeg(make, tmp_path, monkeypatch):
    # catches: a .podcast-* folder or WAV left after a cancel, or an ffmpeg process left running
    from test_music import make_wav

    pidfile = fake_ffmpeg(tmp_path, monkeypatch, "exec sleep 60")
    host = make()
    make_wav(host.inn / "m.wav")
    host.start({"file": host.doc(), "music": "m.wav"})
    assert wait_until(lambda: pidfile.exists() and pidfile.read_text().strip())
    pid = int(pidfile.read_text())
    host.send(method="cancel")
    answer = host.answer()
    host.finish()
    assert answer["error"]["code"] == -32800
    assert host.files() == ["talk.podcast.md"]
    assert wait_until(lambda: gone(pid))


def test_encode_stops_ffmpeg_and_removes_its_output_when_cancelled(tmp_path, monkeypatch):
    # catches: encode leaving the ffmpeg process running or a part file behind after a cancel (the host's own
    # stop of tracked processes is not involved: only the cancel flag is set)
    from audio.encode import encode
    from plugkit import cancel
    from plugkit.cancel import Cancelled

    pidfile = fake_ffmpeg(tmp_path, monkeypatch, "exec sleep 60")
    dst = tmp_path / "mixed.wav"
    dst.write_bytes(b"part")
    threading.Thread(target=lambda: wait_until(pidfile.exists) and cancel.cancelled.set(), daemon=True).start()
    with pytest.raises(Cancelled):
        encode(["ffmpeg", str(dst)], 10, str(dst), cancel.Call(), 60)
    assert not dst.exists() and wait_until(lambda: gone(int(pidfile.read_text())))
