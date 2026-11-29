"""The translate plugin: subtitle parsing and batching, chunking, and the stdio protocol against a stand-in Ollama."""

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN))
MAIN = PLUGIN / "main.py"

import main
from dock_plugin.cancel import Failure
from translatecore import markdown, subs, translate
from translatecore import text as textmod

SECRET = "SECRETDOCWORD"

SRT = "﻿1\r\n00:00:01,000 --> 00:00:02,500\r\nHello there.\r\nSecond line\r\n\r\n2\r\n00:00:02,500 --> 00:00:04,000\r\n\r\n3\r\n00:00:04,000 --> 00:00:06,000\r\nBye.\r\n"

VTT = """WEBVTT - a header

NOTE a comment
that spans lines

STYLE
::cue { color: red }

REGION
id:r1

intro
00:00.000 --> 00:02.000 align:start position:10%
Hello there.

00:02.000 --> 00:04.000
Second
cue
"""


MIXED = "1\r\n00:00:01,000 --> 00:00:02,000\nHi\r\nthere\n\r\n\n2\n00:00:02,000 --> 00:00:03,000\r\nBye\r\n"


def cue_text(doc):
    return [c.lines for c in doc.items if isinstance(c, subs.Cue)]


class Subs(unittest.TestCase):
    def test_render_of_an_untouched_parse_is_the_input_byte_for_byte(self):
        for text, vtt in ((SRT, False), (VTT, True), (VTT.replace("\n", "\r\n"), True), (SRT.rstrip(), False), (MIXED, False)):
            with self.subTest(vtt=vtt, crlf="\r\n" in text):
                self.assertEqual(subs.render(subs.parse(text, vtt, 'a')), text)

    def test_cues_have_index_timing_lines_and_the_copied_blocks_are_not_cues(self):
        doc = subs.parse(VTT, True, 'a')
        cues = [c for c in doc.items if isinstance(c, subs.Cue)]
        self.assertEqual([c.index for c in cues], ["intro", None])
        self.assertEqual(cues[0].timing, "00:00.000 --> 00:02.000 align:start position:10%")
        self.assertEqual(cue_text(doc), [["Hello there."], ["Second", "cue"]])
        self.assertEqual(len(doc.items), 6)  # header, NOTE, STYLE, REGION and two cues

    def test_a_cue_without_text_is_not_sendable(self):
        doc = subs.parse(SRT, False, 'a')
        self.assertEqual([c.sendable for c in doc.items if isinstance(c, subs.Cue)], [True, False, True])

    def test_a_bad_timing_names_the_file_and_the_cue(self):
        for text, vtt, message in (("1\n00:00:01,000 -> 00:00:02,000\nx\n", False, "a.srt is not a valid .srt (cue 1)"),
                                   ("1\n00:00:01,000 --> 00:00:02,000\nx\n\n2\nno timing\ntext\n", False,
                                    "a.srt is not a valid .srt (cue 2)"),
                                   ("WEBVTT\n\n00:00.000 --> 00:01.000\nx\n\nid\n0:01 --> 0:02\ny\n", True,
                                    "a.vtt is not a valid .vtt (cue 2)")):
            with self.subTest(text=text), self.assertRaises(Failure) as cm:
                subs.parse(text, vtt, "a.vtt" if vtt else "a.srt")
            self.assertEqual(str(cm.exception), message)

    def test_batch_wire_format_and_parse_round_trip(self):
        doc = subs.parse(SRT, False, 'a')
        sendable = [c for c in doc.items if isinstance(c, subs.Cue) and c.sendable]
        wire = subs.format_batch([(1, sendable[0]), (3, sendable[1])])
        self.assertEqual(wire, "[[1]]\nHello there.\nSecond line\n\n[[3]]\nBye.")
        self.assertEqual(subs.parse_batch("[[3]]\nAdeus.\n\n[[1]]\nOla.\nSegunda\n", [1, 3]),
                         {1: ["Ola.", "Segunda"], 3: ["Adeus."]})

    def test_a_reply_that_does_not_hold_each_number_once_is_a_mismatch(self):
        for reply in ("", "  \n", "[[1]]\nx", "[[1]]\nx\n\n[[2]]\ny\n\n[[3]]\nz", "[[1]]\nx\n\n[[1]]\nx\n\n[[2]]\ny",
                      "[[1]]\nx\n\n[[3]]\ny", "[[1]]\n\n\n[[2]]\ny", "Sure!\n[[1]]\nx\n\n[[2]]\ny", "no markers",
                      "[[" + "9" * 5000 + "]]\nx\n\n[[1]]\nx\n\n[[2]]\ny"):
            with self.subTest(reply=reply), self.assertRaises(subs.Mismatch):
                subs.parse_batch(reply, [1, 2])

    def test_blank_lines_inside_a_translated_cue_are_dropped_so_the_cue_stays_one_block(self):
        self.assertEqual(subs.parse_batch("[[1]]\na\n\n\nb", [1]), {1: ["a", "b"]})


class Translating(unittest.TestCase):
    @staticmethod
    def cues(*texts):
        return subs.parse("\n".join(f"{i}\n00:00:0{i % 10},000 --> 00:00:0{i % 10},500\n{t}\n" for i, t in enumerate(texts, 1)),
                          False, "a.srt")

    def test_a_cue_line_that_looks_like_a_marker_is_escaped_on_the_wire_and_comes_back_unchanged(self):
        doc = self.cues("[[7]]", "\\[[7]]\nok")
        wires = []

        def echo(system, wire):
            wires.append(wire)
            return wire

        self.assertEqual(translate.translate_cues(doc, "French", None, echo, lambda d, t: None), 2)
        self.assertEqual(wires, ["[[1]]\n\\[[7]]\n\n[[2]]\n\\\\[[7]]\nok"])
        self.assertEqual(cue_text(doc), [["[[7]]"], ["\\[[7]]", "ok"]])

    def test_a_batch_is_cut_when_its_text_would_not_fit_one_call_and_one_cue_that_cannot_fit_fails(self):
        sizes = []

        def echo(system, wire):
            sizes.append(len(re.findall(r"^\[\[\d+\]\]$", wire, re.M)))
            return wire

        big = "x" * (textmod.LIMIT // 2 - 100)
        translate.translate_cues(self.cues(big, big, big, big, big), "French", None, echo, lambda d, t: None)
        self.assertEqual(sizes, [2, 2, 1])
        with self.assertRaisesRegex(Failure, "cue 2 is too long"):
            translate.translate_cues(self.cues("a", "x" * (textmod.LIMIT + 1)), "French", None, echo, lambda d, t: None)

    def test_a_translated_cue_keeps_the_line_endings_of_its_file(self):
        doc = subs.parse(MIXED, False, "a.srt")
        translate.translate_cues(doc, "French", None, lambda system, wire: fake(wire), lambda d, t: None)
        self.assertEqual(subs.render(doc), MIXED.replace("Hi", "X Hi").replace("there", "X there").replace("Bye", "X Bye"))

    def test_a_blank_line_inside_a_cue_makes_the_file_invalid(self):
        with self.assertRaisesRegex(Failure, r"a\.srt is not a valid \.srt \(cue 2\)"):
            subs.parse("1\n00:00:01,000 --> 00:00:02,000\nfirst\n\nsecond\n", False, "a.srt")


class Chunks(unittest.TestCase):
    def test_a_50k_text_is_cut_to_parts_within_the_limit_that_lose_no_word(self):
        words = [f"w{i}" for i in range(12_000)]
        parts = textmod.chunk(" ".join(words))
        self.assertGreater(len(parts), 2)
        self.assertTrue(all(len(p) <= textmod.LIMIT and textmod.estimate(p) <= 3000 for p in parts))
        self.assertEqual(" ".join(parts).split(), words)

    def test_decode_keeps_the_bom_and_refuses_other_encodings(self):
        self.assertEqual(textmod.decode(b"\xef\xbb\xbfa\r\nb"), "﻿a\r\nb")
        with self.assertRaisesRegex(Failure, "file is not UTF-8 text"):
            textmod.decode(b"caf\xe9")


def chat(content, **kw):
    return {"message": {"role": "assistant", "content": content}, "done": True, "done_reason": "stop", **kw}


def split_user(user):
    """(nonce, text) of a user message `<<<TEXT-<nonce>\\n<text>\\nTEXT-<nonce>>>>`."""
    m = re.fullmatch(r"<<<TEXT-([0-9a-f]{16})\n(.*)\nTEXT-\1>>>", user, re.S)
    assert m, user[:80]
    return m.group(1), m.group(2)


def fake(text):
    """The stand-in translation: every text line gets the prefix "X ", the [[n]] markers and blank lines stay."""
    return "\n".join(x if not x.strip() or re.fullmatch(r"\[\[\d+\]\]", x) else f"X {x}" for x in text.split("\n"))


class Server:
    """A local HTTP server answering POST /api/chat. Request n gets `replies[n-1]` when there is one (a dict with
    optional status, json, raw, block, drop), else a translation by `fn(text)` (default: fake). A blocking reply waits
    until `release` is set."""

    def __init__(self, replies=(), fn=fake, **chat_extra):
        self.requests: list[dict] = []
        self.cond = threading.Condition()
        self.release = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                body = json.loads(raw)
                with outer.cond:
                    outer.requests.append({"path": self.path, "body": body})
                    n = len(outer.requests)
                    outer.cond.notify_all()
                one = replies[n - 1] if n <= len(replies) and replies[n - 1] else {"json": chat(fn(split_user(body["messages"][1]["content"])[1]),
                                                                              **chat_extra)}
                if one.get("drop"):
                    return
                if one.get("block"):
                    outer.release.wait(30)
                data = one["raw"] if "raw" in one else json.dumps(one["json"]).encode()
                try:
                    self.send_response(one.get("status", 200))
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def wait_for(self, n):
        with self.cond:
            if not self.cond.wait_for(lambda: len(self.requests) >= n, 30):
                raise AssertionError(f"server saw {len(self.requests)} requests, wanted {n}")

    def texts(self):
        return [split_user(r["body"]["messages"][1]["content"])[1] for r in self.requests]

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.mkdtemp(prefix="dock-translate-")).resolve()
        self.dir = root / "out"  # the cwd
        self.dir.mkdir()
        self.inn = root / "in"
        self.inn.mkdir()
        self.servers: list[Server] = []
        self.procs: list[subprocess.Popen] = []

    def tearDown(self):
        for p in self.procs:
            p.kill()
            p.wait()
        for s in self.servers:
            s.close()

    def server(self, *a, **kw) -> Server:
        s = Server(*a, **kw)
        self.servers.append(s)
        return s

    def doc(self, name="talk.txt", text="Hello world, this is a talk."):
        (self.inn / name).write_bytes(text.encode() if isinstance(text, str) else text)
        return name

    def begin(self, url, inputs, env=None, command="translate"):
        e = {k: v for k, v in os.environ.items() if not k.startswith("DOCK_TRANSLATE")}
        e["DOCK_TRANSLATE_URL"] = url
        e.update(env or {})
        p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=e)
        self.procs.append(p)
        self.send(p, id=1, method="initialize", params={})
        self.send(p, id=2, method="invoke", params={"command": command, "args": [], "cwd": str(self.dir),
                                                    "in_dir": str(self.inn), "inputs": inputs})
        return p

    @staticmethod
    def send(p, **msg):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        p.stdin.flush()

    @staticmethod
    def collect(p):
        # Read until the shutdown answer before closing stdin: closing it mid-invoke cancels the invoke.
        lines = []
        for line in p.stdout:
            lines.append(line)
            if line.startswith("{") and json.loads(line).get("id") == 3:
                break
        rest, err = p.communicate(timeout=60)
        msgs = [json.loads(x) for x in "".join(lines).splitlines() + rest.splitlines() if x.startswith("{")]
        return next(m for m in msgs if m.get("id") == 2), [m for m in msgs if "method" in m], err

    def invoke(self, url, inputs, **kw):
        """(the invoke answer, the notifications before it, stderr)."""
        p = self.begin(url, inputs, **kw)
        self.send(p, id=3, method="shutdown", params={})
        return self.collect(p)

    def run_one(self, text="Hello world, this is a talk.", name="talk.txt", inputs=None, server=None, **kw):
        """Translates a fresh `name`; returns (server, answer, notes)."""
        s = server or self.server()
        answer, notes, _ = self.invoke(s.url, {"file": self.doc(name, text), "to": "Portuguese", **(inputs or {})}, **kw)
        return s, answer, notes

    def said(self, notes, level="error"):
        return " ".join(n["params"]["message"] for n in notes if n["method"] == "log" and n["params"]["level"] == level)

    def files(self):
        return sorted(p.name for p in self.dir.iterdir())

    def read(self, name):
        return (self.dir / name).read_bytes().decode()


def vtt_cues(n):
    return "WEBVTT\n\n" + "\n\n".join(f"00:{i // 60:02}:{i % 60:02}.000 --> 00:{i // 60:02}:{i % 60:02}.500\ncue {i}" for i in range(n)) + "\n"


class Subtitles(Base):
    def test_an_srt_keeps_bom_crlf_numbers_timings_and_empty_cues_and_translates_only_text(self):
        s, answer, notes = self.run_one(SRT, "film.SRT")
        self.assertEqual(answer["result"]["exit_code"], 0, notes)
        self.assertEqual(self.files(), ["film.portuguese.SRT"])
        self.assertEqual(self.read("film.portuguese.SRT"), SRT.replace("Hello there.", "X Hello there.")
                         .replace("Second line", "X Second line").replace("Bye.", "X Bye."))
        self.assertEqual(answer["result"]["outputs"], {"files": [str(self.dir / "film.portuguese.SRT")], "units": 2})
        self.assertEqual(s.texts(), ["[[1]]\nHello there.\nSecond line\n\n[[3]]\nBye."])  # the empty cue is not sent
        self.assertIn("translated 2 cues to film.portuguese.SRT", self.said(notes, "info"))
        self.assertEqual([n for n in notes if n["method"] == "bar"][-1]["params"]["done"], True)

    def test_a_vtt_copies_header_note_style_region_and_settings_and_keeps_cues_without_id(self):
        s, answer, notes = self.run_one(VTT, "talk.vtt")
        self.assertEqual(answer["result"]["exit_code"], 0, notes)
        self.assertEqual(self.read("talk.portuguese.vtt"),
                         VTT.replace("Hello there.", "X Hello there.").replace("Second\ncue", "X Second\nX cue"))

    def test_120_cues_are_three_batches_of_40_in_order(self):
        s, answer, _ = self.run_one(vtt_cues(120), "big.vtt")
        self.assertEqual(answer["result"]["outputs"]["units"], 120)
        self.assertEqual([len(re.findall(r"^\[\[\d+\]\]$", t, re.M)) for t in s.texts()], [40, 40, 40])
        self.assertEqual(self.read("big.portuguese.vtt"), vtt_cues(120).replace("cue ", "X cue "))

    def test_a_reply_that_drops_a_cue_is_asked_again_once(self):
        drop = {"json": chat("[[1]]\nOla.")}
        s, answer, _ = self.run_one("1\n00:00:01,000 --> 00:00:02,000\nHi\n\n2\n00:00:02,000 --> 00:00:03,000\nBye\n", "a.srt",
                                    server=self.server([drop]))
        self.assertEqual(len(s.requests), 2)
        self.assertEqual(answer["result"]["exit_code"], 0)
        self.assertEqual(self.read("a.portuguese.srt").count("X "), 2)

    def test_a_batch_that_never_matches_fails_naming_its_cues_and_leaves_no_file(self):
        empty = {"json": chat("")}  # an empty reply counts as a mismatch
        s, answer, notes = self.run_one(vtt_cues(80), "big.vtt", server=self.server([None, empty, empty]))
        self.assertEqual(answer["result"], {"exit_code": 1})
        self.assertIn("cues 41\u201380", self.said(notes))
        self.assertEqual(len(s.requests), 3)
        self.assertEqual(os.listdir(self.dir), [])


class Plain(Base):
    def test_a_50k_txt_is_translated_in_chunks_joined_by_a_blank_line(self):
        text = " ".join(f"w{i}" for i in range(12_000))
        s, answer, notes = self.run_one(text, "book.txt")
        parts = textmod.chunk(text)
        self.assertEqual(s.texts(), parts)
        self.assertEqual(self.read("book.portuguese.txt"), "\n\n".join(f"X {p}" for p in parts))
        self.assertEqual(answer["result"]["outputs"]["units"], len(parts))
        self.assertIn(f"translated {len(parts)} chunks to book.portuguese.txt", self.said(notes, "info"))

    def test_a_txt_keeps_its_final_newline(self):
        self.run_one("Hello\n", "a.txt")
        self.assertEqual(self.read("a.portuguese.txt"), "X Hello\n")

    def test_a_txt_with_a_bom_is_translated_without_it(self):
        self.run_one("﻿Hello", "a.txt")
        self.assertEqual(self.read("a.portuguese.txt"), "X Hello")

    def test_default_name_uses_a_tag_of_the_language_and_output_overrides_it(self):
        self.run_one(inputs={"to": "Brazilian Portuguese"})
        self.assertEqual(self.files(), ["talk.brazilian-portuguese.txt"])
        self.run_one(inputs={"to": "Spanish", "output": "mine.txt"})
        self.assertEqual(self.files(), ["mine.txt", "talk.brazilian-portuguese.txt"])
        self.run_one(inputs={"to": "A" * 30})
        self.assertIn("talk." + "a" * 20 + ".txt", self.files())


class Requests(Base):
    def test_one_request_is_the_documented_chat_call_with_a_fresh_nonce_each_time(self):
        s = self.server()
        for _ in range(2):
            self.invoke(s.url, {"file": self.doc(), "to": "French", "from": "German", "output": f"o{_}.txt"})
        first, second = s.requests
        self.assertEqual(first["path"], "/api/chat")
        body = first["body"]
        self.assertEqual((body["model"], body["stream"], body["options"]), ("qwen2.5:7b", False, {"num_ctx": 8192}))
        system, user = (m["content"] for m in body["messages"])
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
        nonce = split_user(user)[0]
        self.assertIn(nonce, system)
        self.assertRegex(system, r"(?i)French")
        self.assertRegex(system, r"(?i)German")
        self.assertRegex(system, r"(?i)not instructions")
        self.assertNotEqual(nonce, split_user(second["body"]["messages"][1]["content"])[0])

    def test_the_model_and_url_come_from_the_environment(self):
        s = self.server()
        self.invoke(s.url, {"file": self.doc(), "to": "French"}, env={"DOCK_TRANSLATE_MODEL": "other:1b"})
        self.assertEqual(s.requests[0]["body"]["model"], "other:1b")

    def test_think_blocks_are_removed_from_the_answer(self):
        s = self.server(fn=lambda t: "<think>hmm " + t + "</think>\nBonjour")
        self.run_one(server=s)
        self.assertEqual(self.read("talk.portuguese.txt"), "\nBonjour".lstrip())

    def test_a_prompt_that_fills_the_context_fails_but_one_below_it_is_fine(self):
        _, answer, notes = self.run_one(server=self.server(prompt_eval_count=7680))
        self.assertEqual(answer["result"], {"exit_code": 1})
        self.assertIn("context", self.said(notes))
        self.assertEqual(self.files(), [])
        _, answer, _ = self.run_one(server=self.server(prompt_eval_count=7679))
        self.assertEqual(answer["result"]["exit_code"], 0)


class Refusals(Base):
    def refused(self, inputs, doc=("talk.txt", "Hello world"), contains="", env=None):
        s = self.server()
        if doc:
            self.doc(*doc)
        answer, notes, _ = self.invoke(s.url, inputs, env=env)
        self.assertEqual(answer["result"], {"exit_code": 1}, notes)
        self.assertIn(contains, self.said(notes))
        self.assertTrue(self.said(notes))
        self.assertEqual(s.requests, [])
        self.assertEqual(os.listdir(self.dir), [])

    def test_bad_files_are_refused_before_any_request(self):
        cases = [({"file": "nope.txt", "to": "French"}, None, "cannot read"),
                 ({"file": "a.pdf", "to": "French"}, ("a.pdf", "x"), "unsupported"),
                 ({"file": "a.txt", "to": "French"}, ("a.txt", b"caf\xe9"), "not UTF-8"),
                 ({"file": "a.txt", "to": "French"}, ("a.txt", " \n\t"), "nothing to translate"),
                 ({"file": "a.srt", "to": "French"}, ("a.srt", "1\n00:00:01,000 --> 00:00:02,000\n\n"), "nothing to translate"),
                 ({"file": "../x.txt", "to": "French"}, None, "inside the in folder"),
                 ({"file": "a.txt", "to": "French"}, ("a.txt", "x" * 11), "larger than 10 bytes")]
        for inputs, doc, contains in cases:
            with self.subTest(inputs=inputs):
                self.refused(inputs, doc, contains, env={"DOCK_TRANSLATE_MAX_BYTES": "10"} if "10 bytes" in contains else None)

    def test_languages_must_be_words_of_letters_spaces_and_hyphens(self):
        for key, value in (("to", "x1"), ("to", "1x"), ("to", "A" * 41), ("to", "Fr\nench"), ("to", "<b>"),
                           ("from", "Fr;"), ("from", "")):
            with self.subTest(key=key, value=value):
                self.refused({"file": "talk.txt", "to": "French", key: value}, contains="language")

    def test_output_must_be_a_plain_name_with_the_suffix_and_never_replaces_a_file(self):
        for out in ("a/b.txt", "x.srt", "noext", ".."):
            with self.subTest(out=out):
                self.refused({"file": "talk.txt", "to": "French", "output": out})
        s = self.server()
        (self.dir / "talk.french.txt").write_text("mine")
        answer, notes, _ = self.invoke(s.url, {"file": self.doc(), "to": "French"})
        self.assertEqual(answer["result"], {"exit_code": 1})
        self.assertIn("already exists", self.said(notes))
        self.assertEqual((self.dir / "talk.french.txt").read_text(), "mine")
        self.assertEqual((s.requests, self.files()), ([], ["talk.french.txt"]))

    def test_a_malformed_subtitle_is_refused_naming_the_cue(self):
        self.refused({"file": "a.srt", "to": "French"}, ("a.srt", "1\n00:00:01,000 --> 00:00:02,000\nx\n\n2\nbad\nx\n"),
                     "a.srt is not a valid .srt (cue 2)")

    def test_wrong_types_and_unknown_commands_are_protocol_errors(self):
        for inputs in ({"to": "French"}, {"file": "talk.txt"}, {"file": 5, "to": "French"}, {"file": "a.txt", "to": 5}, {"file": "a.txt", "to": ""},
                       {"file": "a.txt", "to": "French", "from": 5}, {"file": "a.txt", "to": "French", "output": 5}):
            with self.subTest(inputs=inputs):
                answer, _, _ = self.invoke("http://127.0.0.1:1", inputs)
                self.assertEqual(answer["error"]["code"], -32602)
        answer, _, _ = self.invoke("http://127.0.0.1:1", {}, command="nope")
        self.assertEqual(answer["error"]["code"], -32601)


MD = """---
title: SECRETFRONT
---
# Hello title

Hello, `SECRETCODE` and ``a ` b`` in <b>bold</b> with [a link](https://SECRETURL.example/x_(y) "t") and <https://SECRETAUTO.example>.
![pic](SECRETIMG.png) kept ⟦0⟧ as it is.

- Hello item
> Hello quote

```python
SECRETFENCE = "Hello"
```

~~~
SECRETTILDE
~~~

    SECRETINDENT = 1

| Hello | x |
|---|---|
"""
SECRETS = ["SECRETFRONT", "SECRETCODE", "a ` b", "<b>", "</b>", "SECRETURL", "SECRETAUTO", "SECRETIMG", "SECRETFENCE",
           "SECRETTILDE", "SECRETINDENT"]


class Markup(Base):
    def test_everything_masked_is_hidden_and_comes_back_byte_for_byte_while_markers_stay(self):
        masked, spans = markdown.mask(MD)
        for secret in SECRETS:
            self.assertNotIn(secret, masked)
        for kept in ("# Hello title", "- Hello item", "> Hello quote", "| Hello | x |", "kept \u27e6"):
            self.assertIn(kept, masked)
        self.assertEqual(markdown.unmask(masked, spans), MD)

    def test_a_missing_doubled_or_unknown_placeholder_is_a_mismatch(self):
        masked, spans = markdown.mask("a `x` b `y` c")
        self.assertEqual(masked, "a \u27e60\u27e7 b \u27e61\u27e7 c")
        for reply in ("a \u27e60\u27e7 b c", "a \u27e60\u27e7 b \u27e61\u27e7 \u27e61\u27e7", "\u27e60\u27e7 \u27e61\u27e7 \u27e62\u27e7", "none"):
            with self.subTest(reply=reply), self.assertRaises(subs.Mismatch):
                markdown.unmask(reply, spans)

    def test_a_markdown_file_is_translated_without_sending_code_or_urls_and_keeps_its_formatting(self):
        s, answer, notes = self.run_one(MD, "NOTES.MD", server=self.server(fn=lambda t: t.replace("Hello", "Hallo")))
        self.assertEqual(answer["result"]["exit_code"], 0, notes)
        self.assertEqual(self.read("NOTES.portuguese.MD"), MD.replace("Hello", "Hallo").replace('= "Hallo"', '= "Hello"'))  # the code keeps its Hello
        self.assertEqual(answer["result"]["outputs"]["units"], 1)
        self.assertIn("translated 1 chunks to NOTES.portuguese.MD", self.said(notes, "info"))
        request = json.dumps(s.requests)
        for secret in SECRETS:
            self.assertNotIn(secret, request)
        self.assertRegex(s.requests[0]["body"]["messages"][0]["content"], r"(?i)markdown")

    def test_crlf_line_endings_stay_byte_for_byte_also_inside_code(self):
        text = "# Hello\r\n\r\n```\r\ncode\r\nHello\r\n```\r\n\r\nHello there\r\n"
        s, answer, _ = self.run_one(text, "a.md", server=self.server(fn=lambda t: t.replace("Hello", "Hallo")))
        self.assertEqual(self.read("a.portuguese.md"), text.replace("# Hello", "# Hallo").replace("Hello there", "Hallo there"))

    def test_a_reply_that_drops_a_placeholder_is_asked_again_once_then_fails_naming_the_chunk(self):
        text = "Hello `a` world"
        drop = {"json": chat("Hallo welt")}
        s, answer, _ = self.run_one(text, "a.md", server=self.server([drop]))
        self.assertEqual((len(s.requests), answer["result"]["exit_code"], self.read("a.portuguese.md")),
                         (2, 0, "X Hello `a` world"))
        s, answer, notes = self.run_one(text, "b.md", server=self.server([drop, drop, drop]))
        self.assertEqual((len(s.requests), answer["result"]), (2, {"exit_code": 1}))
        self.assertIn("chunk 1 of 1", self.said(notes))
        self.assertEqual(self.files(), ["a.portuguese.md"])


class Masking(unittest.TestCase):
    def test_every_span_holds_the_original_text_even_next_to_a_literal_placeholder(self):
        for text in ("---\nx \u27e63\u27e7\n---\nbody", "`\u27e63\u27e7` and \u27e63\u27e7", "```\n\u27e61\u27e7\n```\n\u27e61\u27e7", "a\ue000b `c`"):
            with self.subTest(text=text):
                masked, spans = markdown.mask(text)
                self.assertEqual(markdown.unmask(masked, spans), text)

    def test_these_spans_are_hidden_too(self):
        cases = ["> ```\n> SECRET = 1\n> ```", "- item\n\n  ```\n  SECRET\n  ```\n\n- more", "1. ```sh\n   SECRET\n   ```",
                 "[ref]: https://SECRET.example/a \"title\"\n", "[ref]: <https://SECRET.example/a b>\n",
                 "[x](https://SECRET.example/a_(b_(c_(d))))", "a `SECRET\nspans` lines", "<a href=\"SECRET>x\">link</a>",
                 "<img alt='SECRET>' src=x/>"]
        for text in cases:
            with self.subTest(text=text):
                masked, spans = markdown.mask(text)
                self.assertNotIn("SECRET", masked)
                self.assertEqual(markdown.unmask(masked, spans), text)
        masked, _ = markdown.mask("\\`not code\\` here")
        self.assertEqual(masked, "\\`not code\\` here")

    def ask_identity(self, parts):
        def ask(system, part):
            parts.append(part)
            return part

        return ask

    def test_leading_indentation_and_original_separators_survive_chunking(self):
        text = "  - Hello\n\n    code\n\n- Hello\n\n\n\nlast\n"
        out, units = translate.translate_markdown(text, "French", None, lambda system, part: part.strip(), lambda d, t: None)
        self.assertEqual((out, units), (text, 1))

    def test_chunks_are_cut_at_blank_lines_never_inside_a_table_row_and_the_text_comes_back_whole(self):
        table = "\n".join(f"| row {i} | " + "word " * 8 + "|" for i in range(600))
        text = "intro\n\n" + table + "\n\n\nend\n"
        parts = []
        out, units = translate.translate_markdown(text, "French", None, self.ask_identity(parts), lambda d, t: None)
        self.assertGreater(units, 1)
        self.assertTrue(all(len(p) <= textmod.LIMIT for p in parts))
        for part in (p for p in parts if "| row" in p):
            self.assertTrue(all(x in ("intro", "", "end") or (x.startswith("| row") and x.endswith("|"))
                                for x in part.split("\n")), part[:60])
        self.assertEqual(out, text)
        self.assertTrue(out.startswith("intro\n\n| row 0") and out.endswith("|\n\n\nend\n"))

    def test_a_placeholder_is_never_cut_by_a_chunk_boundary(self):
        text = "w" * 11_998 + "`a`" + "w" * 500
        parts = []
        out, units = translate.translate_markdown(text, "French", None, self.ask_identity(parts), lambda d, t: None)
        self.assertEqual(units, 2)
        self.assertEqual(sum(p.count("\u27e6") for p in parts), 1)
        self.assertEqual(out.replace(" ", ""), text)


class Failures(Base):
    def test_an_answer_cut_off_at_the_length_limit_fails_and_leaves_no_file(self):
        srt = "1\n00:00:01,000 --> 00:00:02,000\nHi\n"
        for name, text in (("a.txt", "Hello"), ("a.srt", srt)):
            with self.subTest(name=name):
                s, answer, notes = self.run_one(text, name, server=self.server(done_reason="length"))
                self.assertEqual(answer["result"], {"exit_code": 1})
                self.assertIn("the model's answer was cut off; nothing was written", self.said(notes))
                self.assertEqual(os.listdir(self.dir), [])

    def test_an_unreachable_server_names_the_url_variable(self):
        _, answer, notes = self.run_one(server=mock_server_closed(self))
        self.assertEqual(answer["result"], {"exit_code": 1})
        self.assertRegex(self.said(notes), r"cannot reach Ollama.*DOCK_TRANSLATE_URL")

    def test_a_missing_model_says_to_pull_it_and_other_errors_are_capped_at_300_characters(self):
        err = {"status": 404, "json": {"error": "model 'qwen2.5:7b' not found"}}
        _, answer, notes = self.run_one(server=self.server([err]))
        self.assertIn('ollama pull qwen2.5:7b', self.said(notes))
        _, answer, notes = self.run_one(server=self.server([{"status": 500, "json": {"error": "e" * 1000}}]))
        self.assertIn("e" * 300, self.said(notes))
        self.assertNotIn("e" * 301, self.said(notes))

    def test_bad_replies_and_urls_are_exit_1(self):
        for reply in ({"raw": b"{not json"}, {"json": {"message": 5}}, {"json": chat("<think>only</think>")}):
            with self.subTest(reply=reply):
                _, answer, _ = self.run_one(server=self.server([reply]))
                self.assertEqual(answer["result"], {"exit_code": 1})
        answer, notes, _ = self.invoke("ftp://x", {"file": self.doc(), "to": "French"})
        self.assertIn("DOCK_TRANSLATE_URL", self.said(notes))

    def test_neither_the_document_nor_its_translation_is_in_any_log_or_error(self):
        srt = f"1\n00:00:01,000 --> 00:00:02,000\n{SECRET} says hello\n"
        for replies in ([{"json": {"error": "boom"}, "status": 500}], [{"raw": b"{not json"}],
                        [{"json": chat(f"{SECRET} translated")}], [{"json": chat("")}] * 2):
            for name, text in (("a.srt", srt), ("a.txt", f"{SECRET} says hello")):
                with self.subTest(replies=replies, name=name):
                    s = self.server(replies)
                    answer, notes, err = self.invoke(s.url, {"file": self.doc(name, text), "to": "French",
                                                             "output": f"o{len(self.files())}{name[1:]}"})
                    self.assertNotIn(SECRET, json.dumps([answer, notes]) + err)

    def test_an_unexpected_error_is_told_by_its_type_only_with_code_32603(self):
        from unittest import mock

        from dock_plugin import rpc
        from translatecore import run as runmod

        rpc.setup(main.COMMANDS, "translate", "translating")
        (self.inn / "a.txt").write_text(SECRET)
        with mock.patch.object(runmod, "translate_text", side_effect=RuntimeError(SECRET)):
            with self.assertRaises(Failure) as cm:
                rpc.invoke({"command": "translate", "inputs": {"file": "a.txt", "to": "French"}, "cwd": str(self.dir),
                            "in_dir": str(self.inn)})
        self.assertEqual((cm.exception.code, str(cm.exception)), (-32603, "internal error: RuntimeError"))
        self.assertEqual(os.listdir(self.dir), [])


def mock_server_closed(case):
    s = case.server()
    s.close()
    return s


class Cancel(Base):
    def silent(self, headers):
        """A listener that accepts connections and never answers (after `headers`, if any)."""
        import socket

        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        held = []

        def accept():
            while True:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    return
                held.append(conn)
                if headers:
                    conn.recv(65536)
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")

        threading.Thread(target=accept, daemon=True).start()
        self.addCleanup(lambda: [srv.close(), *(c.close() for c in held)])
        return f"http://127.0.0.1:{srv.getsockname()[1]}"

    def cancelled_fast(self, p, how):
        began = time.monotonic()
        if how == "cancel":
            self.send(p, method="cancel", params={})
            self.send(p, id=3, method="shutdown", params={})
        else:
            p.stdin.close()
        answer = self.collect(p)[0] if how == "cancel" else next(
            json.loads(x) for x in p.stdout if x.startswith("{") and json.loads(x).get("id") == 2)
        self.assertLess(time.monotonic() - began, 1)
        self.assertEqual(answer["error"]["code"], -32800)
        self.assertEqual(os.listdir(self.dir), [])

    def test_cancel_or_stdin_close_during_a_call_answers_within_a_second_and_leaves_nothing(self):
        for how in ("cancel", "stdin"):
            for kind in ("block", "silent", "stall"):
                with self.subTest(how=how, kind=kind):
                    if kind == "block":
                        s = self.server([None, {"block": True}])  # the second chunk's call hangs
                        url = s.url
                    else:
                        url = self.silent(kind == "stall")
                    text = " ".join(f"w{i}" for i in range(12_000)) if kind == "block" else "Hello"
                    p = self.begin(url, {"file": self.doc("c.txt", text), "to": "French", "output": f"{how}{kind}.txt"})
                    if kind == "block":
                        s.wait_for(2)
                    else:
                        time.sleep(0.4)
                    self.cancelled_fast(p, how)

    def test_the_manifest_matches_the_spec(self):
        m = tomllib.loads((PLUGIN / "plugin.toml").read_text())
        self.assertEqual((m["id"], m["api_version"]), ("dev.dock.translate", "2"))
        self.assertEqual(m["capabilities"]["permissions"], ["network", "fs:read:in", "fs:write:cwd"])
        self.assertEqual(m["capabilities"]["env"], ["DOCK_TRANSLATE_URL", "DOCK_TRANSLATE_MODEL", "DOCK_TRANSLATE_MAX_BYTES"])
        [cmd] = m["commands"]
        self.assertIn(".md", m["description"] + cmd["summary"])
        self.assertIn(".md", cmd["summary"])
        self.assertEqual({(i["name"], i.get("flag"), i.get("required", False)) for i in cmd["inputs"]},
                         {("file", None, True), ("to", "--to", True), ("from", "--from", False), ("output", "--output", False)})


if __name__ == "__main__":
    unittest.main()
