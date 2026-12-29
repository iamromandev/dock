"""The story plugin driven over its stdio protocol; the test driver answers its llm.chat requests."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
STORY = PLUGIN / "src" / "main.py"

TEXT = "TITLE: The Brave Fox\n\nOnce upon a time there lived a fox.\n\nThe end."
BODY = "Once upon a time there lived a fox.\n\nThe end."


def ok(content, **kw):
    """An llm.chat result."""
    return {"result": {"content": content, "done_reason": "stop", "prompt_tokens": 10, "answer_tokens": 5, **kw}}


def refusal(message):
    """An llm.chat error answer: the host's -32000 with the llm plugin's message."""
    return {"error": {"code": -32000, "message": message}}


class Llm:
    """Answers the plugin's llm.chat requests with `reply` (an answer dict, or {"block": True} to never answer)."""

    def __init__(self, reply=None):
        self.requests: list[dict] = []
        self.reply = reply or ok(TEXT)
        self.cond = threading.Condition()

    def reply_to(self, params):
        with self.cond:
            self.requests.append(params)
            self.cond.notify_all()
        return None if self.reply.get("block") else self.reply

    def wait_for_request(self):
        with self.cond:
            if not self.cond.wait_for(lambda: self.requests, 30):
                raise AssertionError("no llm.chat request")


class Story(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dock-story-")).resolve()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.procs: list[subprocess.Popen] = []
        self.out = {}  # process -> the messages it wrote that are not llm.chat requests
        self.out_cond = threading.Condition()
        self.write_lock = threading.Lock()

    def tearDown(self):
        for p in self.procs:
            p.kill()
            p.wait()

    def start(self, llm):
        env = {k: v for k, v in os.environ.items() if not k.startswith("DOCK_STORY")}
        p = subprocess.Popen([sys.executable, str(STORY)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=env)
        self.procs.append(p)
        self.out[p] = []
        threading.Thread(target=self.pump, args=(p, llm), daemon=True).start()
        return p

    def pump(self, p, llm):
        for line in p.stdout:
            msg = json.loads(line) if line.startswith("{") else None
            if msg and msg.get("method") == "llm.chat":
                reply = llm.reply_to(msg["params"])
                if reply is not None:
                    self.send(p, id=msg["id"], **reply)
                continue
            with self.out_cond:
                self.out[p].append(msg)
                self.out_cond.notify_all()
        with self.out_cond:
            self.out[p].append({"eof": True})
            self.out_cond.notify_all()

    def send(self, p, **msg):
        with self.write_lock:
            try:
                p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
                p.stdin.flush()
            except OSError:
                pass

    def begin(self, llm, inputs=None):
        p = self.start(llm)
        inputs = {"prompt": "a brave fox"} if inputs is None else inputs
        self.send(p, id=1, method="initialize", params={})
        self.send(p, id=2, method="invoke", params={"command": "story", "args": [], "cwd": str(self.dir),
                                                    "inputs": inputs})
        return p

    def wait_msg(self, p, ident):
        with self.out_cond:
            def found():
                return next((m for m in self.out[p] if m and (m.get("id") == ident or m.get("eof"))), None)

            if not self.out_cond.wait_for(found, 60):
                raise AssertionError("no answer")
            return found()

    def collect(self, p):
        # Wait for the shutdown answer before closing stdin: closing it mid-invoke cancels the invoke.
        self.wait_msg(p, 3)
        p.communicate(timeout=30)
        with self.out_cond:
            msgs = [m for m in self.out[p] if m and not m.get("eof")]
        return next(m for m in msgs if m.get("id") == 2), [m for m in msgs if "method" in m]

    def invoke(self, llm, inputs=None):
        """Returns (the invoke answer, the notifications seen before it)."""
        p = self.begin(llm, inputs)
        self.send(p, id=3, method="shutdown", params={})
        return self.collect(p)

    def said(self, notes, level="error"):
        return " ".join(n["params"]["message"] for n in notes if n["method"] == "log" and n["params"]["level"] == level)

    def files(self):
        return sorted(p.name for p in self.dir.iterdir())

    def system_prompt(self, s):
        return s.requests[0]["system"]

    def test_a_story_is_saved_as_markdown_and_reported(self):  # AC1
        s = Llm()
        answer, notes = self.invoke(s)
        files = self.files()
        self.assertEqual(len(files), 1)
        self.assertRegex(files[0], r"^story-\d{8}-\d{6}\.md$")
        words = len(BODY.split())
        self.assertEqual(answer["result"], {"exit_code": 0, "outputs": {"files": [str(self.dir / files[0])],
                                                                        "words": words}})
        self.assertEqual((self.dir / files[0]).read_text(encoding="utf-8"), f"# The Brave Fox\n\n{BODY}\n")
        self.assertIn(f"saved {files[0]} ({words} words)", self.said(notes, "info"))
        [req] = s.requests
        self.assertEqual(req["text"], "a brave fox")
        self.assertEqual(req["num_ctx"], 8192)
        self.assertNotIn("format", req)

    def test_bad_inputs_are_refused_and_nothing_is_created(self):  # AC2
        (self.dir / "taken.md").write_text("old")
        s = Llm()
        for label, inputs in {"empty prompt": {"prompt": "  "}, "missing prompt": {}, "prompt not a string": {"prompt": 5},
                              "too long": {"prompt": "x" * 2001},
                              "audience not a string": {"prompt": "x", "audience": 3}}.items():
            with self.subTest(label):
                answer, _ = self.invoke(s, inputs)
                self.assertEqual(answer["error"]["code"], -32602)
        for label, extra in {"audience": {"audience": "teen"}, "length": {"length": "huge"}}.items():
            with self.subTest(label):
                answer, notes = self.invoke(s, {"prompt": "x", **extra})
                self.assertEqual(answer["result"], {"exit_code": 1})
                self.assertTrue(self.said(notes))
        self.assertEqual(s.requests, [])
        self.assertEqual(self.files(), ["taken.md"])

    def test_a_prompt_of_2000_characters_is_accepted(self):  # AC2 boundary
        answer, _ = self.invoke(Llm(), {"prompt": "x" * 2000})
        self.assertEqual(answer["result"]["exit_code"], 0)

    def test_without_a_title_the_first_six_words_of_the_prompt_are_used(self):  # AC3
        answer, _ = self.invoke(Llm(ok("Once upon a time.\n\nMore.")),
                                {"prompt": "a little dragon who learns to share toys today"})
        path = Path(answer["result"]["outputs"]["files"][0])
        self.assertEqual(path.read_text(encoding="utf-8"),
                         "# A Little Dragon Who Learns To\n\nOnce upon a time.\n\nMore.\n")

    def test_a_leading_hash_line_is_the_title(self):  # AC3
        answer, _ = self.invoke(Llm(ok("# Moon Tale\n\nHello there.")))
        path = Path(answer["result"]["outputs"]["files"][0])
        self.assertEqual(path.read_text(encoding="utf-8"), "# Moon Tale\n\nHello there.\n")

    def test_the_system_prompt_has_the_audience_rules_and_the_word_target(self):  # AC4
        rules = {"kids": "no violence", "adult": "no explicit sexual content"}
        targets = {"short": "300", "medium": "800", "long": "1500"}
        for audience, rule in rules.items():
            for length, target in targets.items():
                with self.subTest(audience=audience, length=length):
                    s = Llm()
                    self.invoke(s, {"prompt": "x", "audience": audience, "length": length,
                                    "output": f"{audience}-{length}.md"})
                    system = self.system_prompt(s)
                    self.assertIn(rule, system.lower())
                    self.assertIn(target, system)
                    self.assertIn("TITLE:", system)
        s = Llm()
        self.invoke(s, {"prompt": "x"})
        self.assertIn("no violence", self.system_prompt(s).lower())  # kids is the default

    def test_a_bad_or_taken_output_name_is_refused_and_never_replaced(self):  # AC5
        (self.dir / "taken.md").write_text("old")
        for name in ("../x.md", "a/b.md", "a\\b.md", "x.txt", "a\nb.md", "taken.md", "a" * 238 + ".md"):
            with self.subTest(name):
                s = Llm()
                answer, notes = self.invoke(s, {"prompt": "x", "output": name})
                self.assertEqual(answer["result"], {"exit_code": 1})
                self.assertTrue(self.said(notes))
                self.assertEqual(s.requests, [])
        self.assertEqual(self.files(), ["taken.md"])
        self.assertEqual((self.dir / "taken.md").read_text(), "old")

    def test_the_output_name_is_used(self):  # AC5
        answer, _ = self.invoke(Llm(), {"prompt": "x", "output": "fox.md"})
        self.assertEqual(answer["result"]["outputs"]["files"], [str(self.dir / "fox.md")])

    def test_progress_starts_unknown_and_ends_done(self):  # AC6
        _, notes = self.invoke(Llm())
        bars = [n["params"] for n in notes if n["method"] == "bar"]
        self.assertEqual(bars[0], {"id": "story", "label": "writing", "percent": None})
        self.assertEqual(bars[-1], {"id": "story", "label": "writing", "percent": 100, "done": True})

    def test_cancel_during_the_call_ends_with_32800_and_leaves_no_file(self):  # AC7
        s = Llm({"block": True})
        p = self.begin(s)
        s.wait_for_request()
        began = time.monotonic()
        self.send(p, method="cancel", params={})
        self.send(p, id=3, method="shutdown", params={})
        answer, _ = self.collect(p)
        self.assertLess(time.monotonic() - began, 1.5)
        self.assertEqual(answer["error"]["code"], -32800)
        self.assertEqual(self.files(), [])

    def test_a_cancel_sent_right_after_the_invoke_still_cancels_it(self):  # finding 3
        p = self.begin(Llm({"block": True}))
        self.send(p, method="cancel", params={})  # no wait: the invoke may not have started yet
        self.send(p, id=3, method="shutdown", params={})
        answer, _ = self.collect(p)
        self.assertEqual(answer["error"]["code"], -32800)
        self.assertEqual(self.files(), [])

    def test_closing_stdin_during_the_call_stops_the_plugin_and_leaves_no_file(self):  # finding 9
        s = Llm({"block": True})
        p = self.begin(s)
        s.wait_for_request()
        p.stdin.close()
        p.communicate(timeout=10)
        self.assertEqual(self.files(), [])

    def test_a_cancel_with_nothing_running_is_ignored(self):  # finding 3 guard
        p = self.start(Llm())
        self.send(p, method="cancel", params={})
        self.send(p, id=2, method="invoke", params={"command": "story", "cwd": str(self.dir),
                                                    "inputs": {"prompt": "x"}})
        self.send(p, id=3, method="shutdown", params={})
        answer, _ = self.collect(p)
        self.assertEqual(answer["result"]["exit_code"], 0)

    def test_a_model_failure_is_reported_with_the_llm_message_and_exit_1(self):  # AC8
        for label, reply in {"refusal": refusal("the model said boom"), "empty story": ok("  ")}.items():
            with self.subTest(label):
                answer, notes = self.invoke(Llm(reply))
                self.assertEqual(answer["result"], {"exit_code": 1})
                if label == "refusal":
                    self.assertIn("the model said boom", self.said(notes))
                else:
                    self.assertTrue(self.said(notes))
                self.assertEqual(self.files(), [])

    def test_a_story_outside_the_word_range_is_saved_with_a_warning(self):  # finding 5
        answer, notes = self.invoke(Llm(ok("TITLE: T\n\nOnly five words here ok.")))
        self.assertEqual(answer["result"]["exit_code"], 0)
        self.assertIn("outside", self.said(notes, "warning"))
        self.assertEqual(len(self.files()), 1)
        answer, notes = self.invoke(Llm(ok("TITLE: T\n\n" + "word " * 700)), {"prompt": "x", "output": "long.md"})
        self.assertEqual(answer["result"]["exit_code"], 0)
        self.assertIn("outside", self.said(notes, "warning"))

    def test_a_lone_surrogate_in_the_prompt_still_saves_the_story(self):
        answer, _ = self.invoke(Llm(ok("Once upon a time.")), {"prompt": "\ud800 x"})
        self.assertEqual(answer["result"]["exit_code"], 0)
        [name] = self.files()
        self.assertIn("?", (self.dir / name).read_text(encoding="utf-8"))

    def test_no_message_quotes_the_prompt(self):  # privacy
        prompt = "zebra-secret-prompt"
        for reply in (refusal("boom"), ok("  ")):
            answer, notes = self.invoke(Llm(reply), {"prompt": prompt})
            self.assertNotIn(prompt, json.dumps([answer, notes]))

    def test_the_manifest_asks_for_exactly_llm_and_cwd_write(self):  # NFR2
        manifest = tomllib.loads((PLUGIN / "plugin.toml").read_text(encoding="utf-8"))
        self.assertEqual(manifest["capabilities"]["permissions"], ["llm", "fs:write:cwd"])
        self.assertEqual(manifest["capabilities"].get("env", []), [])
        self.assertEqual(manifest["id"], "dev.dock.story")


if __name__ == "__main__":
    unittest.main()
