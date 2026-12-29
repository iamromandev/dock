"""The ocr plugin driven over its stdio protocol, against a local stand-in for the OCR server."""

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from typing import Any
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
OCR = PLUGIN / "src" / "main.py"

from clients import client
from commands import check as checker
from plugkit.cancel import Failure

PNG = b"\x89PNG\r\n\x1a\n" + b"fake png body"
JPEG = b"\xff\xd8\xff\xe0" + b"fake jpeg body"
WEBP = b"RIFF\x04\x00\x00\x00WEBPVP8 "
TIFF = b"II*\x00" + b"fake tiff"

from PIL import Image
import io
import shutil


class Server:
    """A local HTTP server answering POST /ocr. `replies` is one reply per request (the last repeats):
    a dict with optional status, json, raw, delay."""

    def __init__(self, replies: list[dict[str, Any]] | None = None):
        self.requests: list[dict] = []
        replies = replies or [{"json": {"markdown": "# Hello"}}]
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                size = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(size))
                outer.requests.append({"path": self.path, "body": body, "headers": dict(self.headers)})
                reply = replies[min(len(outer.requests), len(replies)) - 1]
                time.sleep(reply.get("delay", 0))
                data = reply.get("raw")
                if data is None:
                    data = json.dumps(reply.get("json", {"markdown": "# Hello"})).encode()
                try:
                    self.send_response(reply.get("status", 200))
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

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        root = Path(tempfile.mkdtemp(prefix="dock-ocr-")).resolve()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        self.dir = root / "out"  # the cwd
        self.dir.mkdir()
        self.inn = root / "in"
        self.inn.mkdir()
        self.servers: list[Server] = []

    def tearDown(self):
        for s in self.servers:
            s.close()

    def server(self, *a, **kw) -> Server:
        s = Server(*a, **kw)
        self.servers.append(s)
        return s

    def image(self, data=PNG, name="img.png"):
        (self.inn / name).write_bytes(data)
        return name

    def begin(self, url, inputs):
        env = {**os.environ, "DOCK_OCR_URL": url}
        p = subprocess.Popen([sys.executable, str(OCR)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=env)
        params = {"command": "ocr", "args": [], "cwd": str(self.dir), "inputs": inputs, "in_dir": str(self.inn)}
        self.send(p, id=1, method="initialize", params={})
        self.send(p, id=2, method="invoke", params=params)
        return p

    @staticmethod
    def send(p, **msg):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        p.stdin.flush()

    @staticmethod
    def collect(p):
        lines = []
        for line in p.stdout:
            lines.append(line)
            if line.startswith("{") and json.loads(line).get("id") == 3:
                break
        rest, _ = p.communicate(timeout=30)
        msgs = [json.loads(x) for x in "".join(lines).splitlines() + rest.splitlines() if x.startswith("{")]
        return next(m for m in msgs if m.get("id") == 2), [m for m in msgs if "method" in m]

    def invoke(self, url, inputs):
        p = self.begin(url, inputs)
        self.send(p, id=3, method="shutdown", params={})
        return self.collect(p)

    def ocr(self, data=PNG, server=None, name="img.png", **inputs):
        s = server or self.server()
        answer, notes = self.invoke(s.url, {"file": self.image(data, name), **inputs})
        return s, answer, notes

    def said(self, notes, level="error"):
        return " ".join(n["params"]["message"] for n in notes if n["method"] == "log" and n["params"]["level"] == level)

    def files(self):
        return sorted(p.name for p in self.dir.iterdir())

    def assertRefused(self, answer, notes, s=None, contains=""):
        self.assertEqual(answer["result"], {"exit_code": 1})
        self.assertIn(contains, self.said(notes))
        self.assertTrue(self.said(notes))
        if s is not None:
            self.assertEqual(s.requests, [])
        self.assertEqual(self.files(), [])


class Manifest(unittest.TestCase):
    def test_the_manifest_matches_the_spec(self):
        m = tomllib.loads((PLUGIN / "plugin.toml").read_text(encoding="utf-8"))
        self.assertEqual((m["id"], m["version"], m["api_version"]), ("dev.dock.ocr", "0.1.0", "2"))
        self.assertEqual(m["capabilities"]["permissions"], ["network", "fs:read:in", "fs:write:cwd"])
        (cmd,) = m["commands"]
        self.assertEqual(cmd["name"], "ocr")
        shown = " ".join([m["description"], cmd["summary"], *cmd["keywords"]]).lower()
        for word in ("pdf", "webp", "tiff", "txt"):
            self.assertIn(word, shown)
        self.assertEqual(cmd["inputs"], [
            {"name": "file", "type": "string", "required": True},
            {"name": "format", "type": "string", "flag": "--format"},
            {"name": "output", "type": "string", "flag": "--output", "short": "-o"},
        ])


class Reply(unittest.TestCase):
    def test_parse_reply_cases(self):
        where = "http://h:1"
        self.assertEqual(client.parse_reply(200, b'{"markdown": "x"}', where), "x")
        for status, data, text in [
            (200, b"nope", "broken answer"), (200, b"[1]", "broken answer"), (200, b'{"markdown": 5}', "broken answer"),
            (503, b'{"error": "zzz"}', "busy"), (503, b"<html>", "busy"), (500, b'{"error": "zzz"}', "answered HTTP 500"),
            (500, b"<html>oops", "answered HTTP 500"), (413, b'{"error": "zzz"}', "20 MB"), (413, b"", "HTTP 413"),
            (400, b'{"error": "too big: ' + b"x" * 500 + b'"}', "too big"),
        ]:
            with self.subTest(status=status, data=data[:20]), self.assertRaises(Failure) as cm:
                client.parse_reply(status, data, where)
            self.assertIn(text, str(cm.exception))
            self.assertNotIn("zzz", str(cm.exception))
        with self.assertRaises(Failure) as cm:
            client.parse_reply(400, b'{"error": "' + b"x" * 500 + b'"}', where)
        self.assertLess(len(str(cm.exception)), 400)


class Output(unittest.TestCase):
    def test_output_names(self):
        self.assertEqual(checker.check({"file": "a.png"}, "/c")[1], "/c/a.md")
        self.assertEqual(checker.check({"file": "a.png", "output": "notes"}, "/c")[1], "/c/notes.md")
        self.assertEqual(checker.check({"file": "a.png", "output": "n.markdown"}, "/c")[1], "/c/n.markdown")
        for bad in ("", ".", "..", "a/b", "..\\x"):
            with self.subTest(bad), self.assertRaises(Failure):
                checker.check({"file": "a.png", "output": bad}, "/c")


def png_bytes(color="white"):
    out = io.BytesIO()
    Image.new("RGB", (8, 8), color).save(out, "PNG")
    return out.getvalue()


def minimal_pdf(pages=2):
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % (3 + i) for i in range(pages)), pages)]
    objs += [b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] >>"] * pages
    out = b"%PDF-1.4\n"
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, o)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)


class Ocr(Base):
    def test_webp_is_one_png_request(self):
        out = io.BytesIO()
        Image.new("RGB", (8, 8), "red").save(out, "WEBP")
        s, _, _ = self.ocr(out.getvalue(), name="a.webp")
        (req,) = s.requests
        self.assertTrue(base64.b64decode(req["body"]["image"]).startswith(b"\x89PNG"))

    def test_a_two_frame_tiff_is_two_png_requests_joined_in_order(self):
        out = io.BytesIO()
        Image.new("RGB", (8, 8), "red").save(out, "TIFF", save_all=True, append_images=[Image.new("L", (8, 8))])
        s = self.server([{"json": {"markdown": "one"}}, {"json": {"markdown": "two"}}])
        self.ocr(out.getvalue(), server=s, name="a.tif")
        self.assertEqual(len(s.requests), 2)
        for req in s.requests:
            self.assertTrue(base64.b64decode(req["body"]["image"]).startswith(b"\x89PNG"))
        self.assertEqual((self.dir / "a.md").read_text(), "one\n\ntwo\n")

    @unittest.skipUnless(shutil.which("pdftoppm") and shutil.which("pdfinfo"), "poppler is not installed")
    def test_a_two_page_pdf_is_two_png_requests(self):
        s = self.server([{"json": {"markdown": "p1"}}, {"json": {"markdown": "p2"}}])
        self.ocr(minimal_pdf(2), server=s, name="a.pdf")
        self.assertEqual(len(s.requests), 2)
        for req in s.requests:
            self.assertTrue(base64.b64decode(req["body"]["image"]).startswith(b"\x89PNG"))
        self.assertEqual((self.dir / "a.md").read_text(), "p1\n\np2\n")

    def test_txt_format_writes_plain_text(self):
        s = self.server([{"json": {"markdown": "# Title\n**bold** [x](u)"}}])
        self.ocr(server=s, format="txt")
        self.assertEqual(self.files(), ["img.txt"])
        self.assertEqual((self.dir / "img.txt").read_text(), "Title\nbold x\n")

    def test_txt_output_name_gets_txt_added(self):
        self.ocr(format="txt", output="notes")
        self.assertEqual(self.files(), ["notes.txt"])

    def test_blank_text_on_every_page_fails_and_writes_nothing(self):
        s = self.server([{"json": {"markdown": " \n"}}])
        answer, notes = self.invoke(s.url, {"file": self.image()})
        self.assertEqual(answer["result"], {"exit_code": 1})
        self.assertIn("no text found in img.png", self.said(notes))
        self.assertEqual(self.files(), [])

    def test_text_that_is_only_markup_fails_as_no_text_in_txt_format(self):
        s = self.server([{"json": {"markdown": "![](u)\n|---|---|\n```\n"}}])
        answer, notes = self.invoke(s.url, {"file": self.image(), "format": "txt"})
        self.assertEqual(answer["result"], {"exit_code": 1})
        self.assertIn("no text found in img.png", self.said(notes))
        self.assertEqual(self.files(), [])

    def test_a_png_becomes_a_markdown_file_with_the_servers_text(self):
        s, answer, notes = self.ocr()
        self.assertEqual(self.files(), ["img.md"])
        self.assertEqual((self.dir / "img.md").read_text(), "# Hello\n")
        self.assertEqual(answer["result"]["outputs"]["files"], [str(self.dir / "img.md")])
        self.assertIn("saved img.md (1 page(s))", self.said(notes, "info"))

    def test_the_request_is_json_with_the_exact_file_bytes(self):
        for data, name in ((PNG, "a.png"), (JPEG, "b.jpg")):
            s, _, _ = self.ocr(data, name=name)
            (req,) = s.requests
            self.assertEqual(req["path"], "/ocr")
            self.assertEqual(base64.b64decode(req["body"]["image"]), data)
            self.assertEqual(req["headers"]["Content-Type"], "application/json")

    def test_progress_runs_from_unknown_to_done(self):
        _, _, notes = self.ocr()
        bars = [n["params"] for n in notes if n["method"] == "bar"]
        self.assertEqual([b["percent"] for b in bars], [None, 100])
        self.assertTrue(all(b["id"] == "ocr" for b in bars))

    def test_an_existing_output_is_never_replaced(self):
        (self.dir / "img.md").write_text("mine")
        s, answer, notes = self.ocr()
        self.assertEqual(answer["result"], {"exit_code": 1})
        self.assertIn("already exists", self.said(notes))
        self.assertEqual((self.dir / "img.md").read_text(), "mine")
        self.assertEqual(s.requests, [])

    def test_the_output_name_gets_md_added(self):
        _, _, _ = self.ocr(output="notes")
        self.assertEqual(self.files(), ["notes.md"])

    def test_bad_output_and_format_are_refused_before_any_request(self):
        for inputs, text in (({"output": "a/b"}, "output"), ({"output": ".."}, "output"),
                             ({"format": "html"}, "format")):
            with self.subTest(inputs):
                s, answer, notes = self.ocr(**inputs)
                self.assertRefused(answer, notes, s, text)

    def test_unsupported_files_are_refused_with_the_reason_before_any_request(self):
        for data, name, text in ((b"hello text", "a.txt", "png, jpg, webp, tiff, pdf"), (b"", "e.png", "png, jpg"),
                                 (WEBP, "a.webp", "cannot be decoded"), (TIFF, "a.tif", "cannot be decoded")):
            with self.subTest(name):
                s, answer, notes = self.ocr(data, name=name)
                self.assertRefused(answer, notes, s, text)

    def test_a_file_over_the_limit_is_refused_before_any_request(self):
        s = self.server()
        with open(self.inn / "big.png", "wb") as fh:
            fh.write(PNG)
            fh.truncate(checker.MAX_IMAGE + 1)
        answer, notes = self.invoke(s.url, {"file": "big.png"})
        self.assertRefused(answer, notes, s, "big.png is 21 MB; the ocr server accepts images up to 20 MB")
        self.assertEqual(s.requests, [])

    def test_a_missing_file_is_refused(self):
        s = self.server()
        answer, notes = self.invoke(s.url, {"file": "nope.png"})
        self.assertRefused(answer, notes, s, "nope.png")

    def test_a_server_that_is_down_names_the_variable_and_the_start_command(self):
        s = self.server()
        url = s.url
        s.close()
        self.servers.remove(s)
        answer, notes = self.invoke(url, {"file": self.image()})
        self.assertRefused(answer, notes, None, "DOCK_OCR_URL")
        self.assertIn(client.START_SERVER, self.said(notes))

    def test_server_failures_are_shown_and_leave_no_file(self):
        for reply, text in (({"status": 503, "json": {"error": "zzz"}}, "busy"),
                            ({"status": 400, "json": {"error": "image too large"}}, "image too large"),
                            ({"raw": b"not json"}, "broken answer"),
                            ({"json": {"markdown": 3}}, "broken answer")):
            with self.subTest(text):
                answer, notes = self.invoke(self.server([reply]).url, {"file": self.image()})
                self.assertRefused(answer, notes, None, text)

    def test_cancel_before_the_reply_leaves_no_file(self):
        s = self.server([{"delay": 3}])
        p = self.begin(s.url, {"file": self.image()})
        for _ in range(200):
            if s.requests:
                break
            time.sleep(0.05)
        self.send(p, method="cancel", params={})
        self.send(p, id=3, method="shutdown", params={})
        answer, _ = self.collect(p)
        self.assertEqual(answer["error"]["code"], -32800)
        self.assertEqual(self.files(), [])

    def test_wrong_input_types_are_jsonrpc_errors(self):
        s = self.server()
        for inputs in ({}, {"file": 5}, {"file": ""}, {"file": "a.png", "format": 3}, {"file": "a.png", "output": 7}):
            with self.subTest(inputs):
                answer, _ = self.invoke(s.url, inputs)
                self.assertEqual(answer["error"]["code"], -32602)
        self.assertEqual(s.requests, [])

    def test_an_invalid_url_is_told(self):
        answer, notes = self.invoke("ftp://x", {"file": self.image()})
        self.assertRefused(answer, notes, None, "DOCK_OCR_URL")
