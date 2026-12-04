"""The thumbnail command over stdio: a stand-in host answers llm.chat, a fake image server answers /generate."""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from conftest import free_port, wait_until
from PIL import Image

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"
BLUE = (40, 90, 160)
GOOD = json.dumps({"prompt": "a red door in a field", "title": "Open The Door"})
PROMPT_ONLY = json.dumps({"prompt": "a red door in a field"})
FILE_TEXT = "An article about doors that open onto fields."


class Host:
    """Runs the plugin as a process, answers its llm.chat requests with `replies` (the last repeats) and keeps
    every other message."""

    def __init__(self, tmp_path, server_url, replies):
        self.cwd, self.inn = tmp_path / "out", tmp_path / "in"
        self.cwd.mkdir(exist_ok=True)
        self.inn.mkdir(exist_ok=True)
        self.llm: list[dict] = []
        self.replies = replies
        self.msgs: list[dict] = []
        self.cond = threading.Condition()
        self.lock = threading.Lock()
        self.procs: list[subprocess.Popen] = []
        self.server = None
        e = {k: v for k, v in os.environ.items() if not k.startswith("DOCK_")}
        e["DOCK_IMAGE_URL"] = server_url
        self.env = e

    def doc(self, name="door.txt", text=FILE_TEXT):
        (self.inn / name).write_bytes(text.encode() if isinstance(text, str) else text)
        return name

    def send(self, **msg):
        with self.lock:
            try:
                assert self.p.stdin is not None
                self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
                self.p.stdin.flush()
            except OSError:
                pass

    def pump(self, p):
        assert p.stdout is not None
        for line in p.stdout:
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
        self.msgs.clear()
        self.p = p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True, env=self.env)
        self.procs.append(p)
        threading.Thread(target=self.pump, args=(p,), daemon=True).start()
        self.send(id=1, method="initialize", params={})
        self.send(id=2, method="invoke", params={"command": "thumbnail", "args": [], "cwd": str(self.cwd),
                                                 "in_dir": str(self.inn), "inputs": inputs})

    def answer(self):
        def found():
            return next((m for m in self.msgs if m.get("id") == 2 or m.get("eof")), None)

        with self.cond:
            assert self.cond.wait_for(found, 60), "no answer"
            return found()

    def finish(self):
        self.send(id=3, method="shutdown", params={})
        self.p.communicate(timeout=60)

    def run(self, inputs):
        """(answer, logs) of one more invoke in the same folders."""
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

    def picture(self, name):
        return Image.open(self.cwd / name)


@pytest.fixture
def make(tmp_path, image_server):
    hosts: list[Host] = []

    def build(replies=(GOOD,), server=None, url=None):
        srv = server or image_server()
        host = Host(tmp_path, url or srv.url, list(replies))
        host.server = srv
        hosts.append(host)
        return host

    yield build
    for h in hosts:
        for p in h.procs:
            p.kill()
            p.wait()


def failure(host, answer):
    """The message of a failed invoke: a coded Failure is an error reply, any other is logged with exit code 1."""
    if "error" in answer:
        return answer["error"]["message"]
    assert answer["result"] == {"exit_code": 1}
    return " ".join(host.logs("error"))


def ok(answer):
    assert answer["result"]["exit_code"] == 0, answer
    return answer["result"]["outputs"]


REFUSALS = [
    ({"source": ""}, "thumbnail needs"),
    ({"source": "x" * 81}, "80"),
    ({"source": "bad\x07title"}, "printable"),
    ({"source": "empty.txt"}, "empty"),
    ({"source": "Hi", "format": "wide"}, "format"),
    ({"source": "Hi", "title": "t" * 81}, "80"),
    ({"source": "Hi", "prompt": "p" * 401}, "400"),
    ({"source": "Hi", "prompt": ""}, "blank"),
    ({"source": "Hi", "seed": -1}, "seed"),
    ({"source": "Hi", "seed": 2**32}, "seed"),
    ({"source": "Hi", "seed": True}, "seed"),
    ({"source": "Hi", "output": "pic.jpg"}, ".png"),
    ({"source": "Hi", "output": "sub/pic.png"}, "plain name"),
    ({"source": "Hi", "output": "taken.png"}, "already exists"),
]


@pytest.mark.parametrize("inputs, message", REFUSALS)
def test_a_bad_input_is_refused_before_any_model_or_image_call(make, inputs, message):
    # catches: a bad option reaching the model or the image server, or a message that does not name the problem
    host = make()
    host.doc("empty.txt", " ")
    (host.cwd / "taken.png").write_bytes(b"old")
    answer, logs = host.run(dict(inputs))
    assert message in failure(host, answer)
    assert host.llm == [] and host.server.requests == []
    assert (host.cwd / "taken.png").read_bytes() == b"old"


@pytest.mark.parametrize("extra", [{}, {"title": "Mine"}])
def test_a_missing_md_file_fails_with_or_without_a_title(make, extra):
    # catches: a missing notes.md becoming a title and an image being generated
    host = make()
    answer, _ = host.run({"source": "notes.md", "prompt": "a sea", **extra})
    assert "notes.md: file not found in the in folder" in failure(host, answer)
    assert host.llm == [] and host.server.requests == [] and host.files() == []


def test_a_file_input_has_the_model_write_prompt_and_title_and_draws_the_title(make):
    # catches: the file text not sent, the model's title not drawn, or the prompt not sent to the image server
    host = make()
    result = ok(host.run({"source": host.doc()})[0])
    assert len(host.llm) == 1 and FILE_TEXT in host.llm[0]["text"]
    assert host.server.requests == [{"prompt": "a red door in a field", "width": 1280, "height": 720}]
    name = "thumbnail-open-the-door.png"
    assert host.files() == [name] and result["files"] == [str(host.cwd / name)]
    img = host.picture(name)
    assert img.size == (1280, 720) and img.getpixel((10, 10)) == BLUE
    assert img.getpixel((10, 700)) == BLUE and sum(img.getpixel((640, 650))) < sum(BLUE)  # the band is darker


def test_title_overrides_the_model_and_a_file_then_needs_only_the_prompt(make):
    # catches: the model asked for a title that --title replaces, or the override not used for the name
    host = make(replies=(PROMPT_ONLY,))
    ok(host.run({"source": host.doc(), "title": "My Own"})[0])
    assert len(host.llm) == 1 and '"title"' not in host.llm[0]["system"]
    assert host.files() == ["thumbnail-my-own.png"]


def test_a_title_input_with_a_prompt_makes_no_model_call(make):
    # catches: a model call that is not needed, or the given prompt changed
    host = make()
    ok(host.run({"source": "Big News", "prompt": "a calm sea"})[0])
    assert host.llm == []
    assert host.server.requests[0]["prompt"] == "a calm sea"
    assert host.files() == ["thumbnail-big-news.png"]


def test_a_title_input_alone_has_the_model_write_only_the_prompt(make):
    # catches: the title input being replaced by a model title
    host = make(replies=(PROMPT_ONLY,))
    ok(host.run({"source": "Big News"})[0])
    assert len(host.llm) == 1 and '"title"' not in host.llm[0]["system"] and "Big News" in host.llm[0]["text"]


def test_no_text_with_a_file_asks_only_for_the_prompt_and_draws_nothing(make):
    # catches: a title asked for or drawn with --no-text, or the picture changed from the plain crop
    host = make(replies=(PROMPT_ONLY,))
    ok(host.run({"source": host.doc(), "no_text": True})[0])
    assert len(host.llm) == 1 and '"title"' not in host.llm[0]["system"]
    img = host.picture("thumbnail-door.png")
    assert img.getcolors() == [(1280 * 720, BLUE)]


@pytest.mark.parametrize("inputs", [
    {"source": "你好", "prompt": "a sea"},
    {"source": "Fine", "title": "你好", "prompt": "a sea"},
])
def test_a_title_the_font_cannot_draw_fails_before_any_image_request(make, inputs):
    # catches: boxes drawn on the picture, or an image generated before the check
    host = make()
    answer, logs = host.run(inputs)
    assert failure(host, answer) == (
        "the title uses characters the font cannot draw; use --no-text or a Latin-script --title")
    assert host.server.requests == [] and host.files() == []


def test_a_model_title_the_font_cannot_draw_fails_before_any_image_request(make):
    # catches: the check only applied to titles given on the command line
    host = make(replies=(json.dumps({"prompt": "a sea", "title": "你好世界"}),))
    answer, _ = host.run({"source": host.doc()})
    assert "font cannot draw" in failure(host, answer)
    assert host.server.requests == [] and host.files() == []


def test_no_text_allows_a_title_the_font_cannot_draw(make):
    # catches: the font check applied when nothing is drawn
    host = make()
    ok(host.run({"source": "你好", "prompt": "a sea", "no_text": True})[0])
    assert host.files() == ["thumbnail.png"]


def test_the_seed_is_passed_and_reported(make):
    # catches: the seed dropped from the request or not told to the user
    host = make()
    result = ok(host.run({"source": "Hi", "prompt": "a sea", "seed": 123})[0])
    assert host.server.requests[0]["seed"] == 123 and result["seed"] == 123
    assert "seed 123" in " ".join(host.logs("info"))


def test_without_a_seed_none_is_sent_and_the_servers_seed_is_reported(make):
    # catches: a made-up seed sent, or the used seed not reported
    host = make()
    result = ok(host.run({"source": "Hi", "prompt": "a sea"})[0])
    assert "seed" not in host.server.requests[0] and result["seed"] == 7


@pytest.mark.parametrize("fmt, generated, final", [
    ("youtube", (1280, 720), (1280, 720)),
    ("square", (1088, 1088), (1080, 1080)),
    ("vertical", (1088, 1936), (1080, 1920)),
])
def test_each_format_is_generated_at_its_size_and_cropped_to_the_exact_size(make, fmt, generated, final):
    # catches: a wrong request size, or a final picture that is not the exact size
    host = make()
    ok(host.run({"source": "Hi", "prompt": "a sea", "format": fmt})[0])
    assert (host.server.requests[0]["width"], host.server.requests[0]["height"]) == generated
    assert host.picture("thumbnail-hi.png").size == final


def test_default_names_are_never_taken_twice_and_an_existing_output_is_kept(make):
    # catches: an overwrite, a name collision, or a bad slug fallback
    host = make()
    for expected in ("thumbnail-hi.png", "thumbnail-hi-2.png", "thumbnail-hi-3.png"):
        ok(host.run({"source": "Hi", "prompt": "a sea"})[0])
        assert expected in host.files()
    (host.cwd / "mine.png").write_bytes(b"old")
    answer, _ = host.run({"source": "Hi", "prompt": "a sea", "output": "mine.png"})
    assert "already exists" in failure(host, answer) and (host.cwd / "mine.png").read_bytes() == b"old"
    ok(host.run({"source": "Hi", "prompt": "a sea", "output": "new.png"})[0])
    assert host.files() == ["mine.png", "new.png", "thumbnail-hi-2.png", "thumbnail-hi-3.png", "thumbnail-hi.png"]


def test_the_slug_is_ascii_lowercase_words_cut_to_50(make):
    # catches: unsafe characters or an overlong name
    host = make()
    ok(host.run({"source": "Café: The Ünï Test, 2026! " + "word " * 10, "prompt": "p"})[0])
    (name,) = host.files()
    assert name.startswith("thumbnail-cafe-the-uni-test-2026-word") and len(name) <= len("thumbnail-") + 50 + 4
    assert name.endswith(".png") and "--" not in name


def test_an_image_error_line_is_one_error_and_leaves_no_file(make, image_server):
    # catches: a partial file, or a traceback shown
    host = make(server=image_server(lines=[{"error": "boom"}]))
    answer, _ = host.run({"source": "Hi", "prompt": "a sea"})
    assert "boom" in failure(host, answer) and host.files() == []


def test_a_wrong_sized_picture_from_the_server_is_refused(make, image_server):
    # catches: a picture of another size being resized and published
    from conftest import png
    import base64
    data = base64.b64encode(png((512, 512))).decode()
    host = make(server=image_server(lines=[{"png": data, "seed": 1}]))
    answer, _ = host.run({"source": "Hi", "prompt": "a sea"})
    assert "size" in failure(host, answer) and host.files() == []


def test_an_image_server_that_is_down_is_named(make):
    # catches: a bare connection error with no hint
    url = f"http://127.0.0.1:{free_port()}"
    host = make(url=url)
    answer, _ = host.run({"source": "Hi", "prompt": "a sea"})
    assert f"cannot reach the image server at {url}" in failure(host, answer) and host.files() == []


def test_a_cancel_while_generating_leaves_no_file(make, image_server):
    # catches: a .part file or a picture left after a cancel
    server = image_server()
    server.block = True
    host = make(server=server)
    host.start({"source": "Hi", "prompt": "a sea"})
    assert wait_until(server.blocked.is_set)
    host.send(method="cancel")
    answer = host.answer()
    host.finish()
    assert answer["error"]["code"] == -32800
    assert host.files() == []


def plan(output=None):
    return ("youtube", "title", "Hi", "Hi", "a sea", False, None, output, "")


@pytest.fixture
def inproc(tmp_path, monkeypatch):
    from conftest import png
    from types import SimpleNamespace

    from commands import run
    from plugkit import cancel

    ctx = SimpleNamespace(call=cancel.Call(), cwd=str(tmp_path), in_dir=None, work=None)
    monkeypatch.setattr(run.client, "fetch", lambda *a: (png((1280, 720)), 7))
    monkeypatch.setattr(run.ui, "bar", lambda *a, **k: None)
    monkeypatch.setattr(run.ui, "say", lambda *a, **k: None)
    return run, ctx, tmp_path


@pytest.mark.parametrize("output, expected", [(None, "thumbnail-hi-2.png"), ("mine.png", None)])
def test_a_name_taken_between_choosing_and_publishing(inproc, monkeypatch, output, expected):
    # catches: a default name losing a race failing outright, or an -o name being silently changed
    from plugkit import files
    from plugkit.cancel import Failure
    run, ctx, tmp = inproc
    real, calls = files.Outputs.publish, []

    def racing(self, items, call):
        calls.append(items)
        if len(calls) == 1:  # someone else takes the chosen name just before it is published
            (tmp / os.path.basename(items[0][0])).write_bytes(b"theirs")
        return real(self, items, call)

    monkeypatch.setattr(files.Outputs, "publish", racing)
    if expected:
        assert run.produce(plan(), ctx)["files"] == [str(tmp / expected)]
        assert (tmp / "thumbnail-hi.png").read_bytes() == b"theirs"
    else:
        with pytest.raises(Failure, match="already exists"):
            run.produce(plan(output), ctx)
        assert (tmp / "mine.png").read_bytes() == b"theirs" and len(calls) == 1


def test_a_cancel_after_generation_stops_before_drawing(inproc, monkeypatch):
    # catches: the picture being fitted and drawn after the user cancelled
    from plugkit.cancel import Cancelled
    run, ctx, _ = inproc

    def fetch(*a):
        ctx.call.stopped = True
        return b"", 7

    monkeypatch.setattr(run.client, "fetch", fetch)
    monkeypatch.setattr(run.compose, "fit", lambda *a: pytest.fail("fit was called"))
    with pytest.raises(Cancelled):
        run.produce(plan(), ctx)
