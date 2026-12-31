"""The find command, driven over stdio as dock does it."""

import contextlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import main  # the loop only runs under __main__
from commands import run
from files import load
from plugkit import cancel, rpc
from test_docx import docx, p
from test_pdf import LOCKED, pdf
from text import show

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"
SECRET = "SECRETWORD"

rpc.setup(main.COMMANDS, "find", "searching")  # so rpc.invoke can run the command in this process


class Result:
    def __init__(self, messages, stderr):
        notes = [m["params"] for m in messages if m.get("method") == "output"]
        self.stdout = "".join(n["text"] for n in notes)
        logs = [m["params"] for m in messages if m.get("method") == "log"]
        self.stderr = "".join(f"{x['level']}: {x['message']}\n" for x in logs) + stderr
        answer = next(m for m in messages if m.get("id") == 2)
        self.rows = [m["params"] for m in messages if m.get("method") == "rows"]
        self.exit_code = answer.get("result", {}).get("exit_code")
        self.outputs = answer.get("result", {}).get("outputs")


class Base(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp(prefix="dock-find-")).resolve()
        self.addCleanup(shutil.rmtree, base)
        self.inn, self.out, self.work = base / "in", base / "out", base / "work"
        for folder in (self.inn, self.out, self.work):
            folder.mkdir()

    def put(self, name, content, root=None):
        path = (root or self.inn) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode() if isinstance(content, str) else content)
        return str(path)

    def params(self, inputs):
        return {"command": "find", "inputs": inputs, "cwd": str(self.out), "in_dir": str(self.inn),
                "work": str(self.work)}

    def find(self, query, env=None, **inputs):
        clean = {k: v for k, v in os.environ.items() if not k.startswith("DOCK_FIND")}
        proc = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env={**clean, **(env or {})})
        guard = threading.Timer(30, proc.kill)  # a hung plugin fails the test instead of blocking it
        guard.start()
        try:
            assert proc.stdin and proc.stdout
            for msg in ({"id": 1, "method": "initialize", "params": {}},
                        {"id": 2, "method": "invoke", "params": self.params({"query": query, **inputs})}):
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
            proc.stdin.flush()
            messages = []
            for line in proc.stdout:
                messages.append(json.loads(line))
                if messages[-1].get("id") == 2:
                    break
            _, stderr = proc.communicate()
        finally:
            guard.cancel()
            proc.kill()
        return Result(messages, stderr)


class FindTest(Base):
    def test_the_results_go_to_stdout_and_skipped_files_to_stderr(self):  # AC13, AC16
        a = self.put("a.md", "# Plan\nbeta ships in May\n\n# Later\nthe beta is over")
        b = self.put("sub/b.txt", "a beta")
        self.put("bad.txt", b"caf\xe9")
        result = self.find("beta ships")
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertTrue(result.stdout.startswith('1. a.md, "Plan"\n   beta ships in May\n'), result.stdout)
        self.assertNotIn("bad.txt", result.stdout)
        self.assertIn("warn: skipped bad.txt: not UTF-8 text", result.stderr)
        self.assertEqual(result.outputs, {"found": True, "files": [a, b]})

    def test_nothing_found_is_said_and_is_a_success(self):  # AC12
        self.put("a.md", "beta ships")
        result = self.find("gamma")
        self.assertEqual((result.exit_code, result.outputs), (0, {"found": False, "files": []}))
        self.assertEqual(result.stdout, show.NOTHING + "\n")

    def test_a_bad_query_or_max_fails_before_any_file_is_read(self):  # AC5
        self.put("bad.txt", b"caf\xe9")  # reading it would be reported
        for query, inputs, why in ((" ", {}, "letter or digit"), ("?!", {}, "letter or digit"),
                                   ("x" * 2001, {}, "2000 characters"), ("x", {"max": 0}, "from 1 to 20"),
                                   ("x", {"max": 21}, "from 1 to 20"), ("x", {"output": "a/b"}, "plain name"),
                                   ("x", {"path": ""}, "path must not be empty")):
            with self.subTest(query=query[:5], inputs=inputs):
                result = self.find(query, **inputs)
                self.assertEqual(result.exit_code, 1)
                self.assertIn(why, result.stderr)
                self.assertNotIn("bad.txt", result.stderr)

    def test_max_sets_how_many_are_shown(self):  # AC5
        for i in range(5):
            self.put(f"{i}.md", f"beta number {i}")
        result = self.find("beta", max=3)
        self.assertEqual(len(result.outputs["files"]), 3)
        self.assertNotIn("4. ", result.stdout)

    def test_ten_skipped_files_are_listed_then_the_rest_and_other_types_are_counted(self):  # AC9
        for i in range(12):
            self.put(f"bad{i:02}.txt", b"caf\xe9")
        self.put("photo.png", "x")
        self.put("good.md", "beta ships")
        result = self.find("beta")
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertIn("beta ships", result.stdout)
        self.assertEqual(result.stderr.count("not UTF-8 text"), 10)
        self.assertIn("and 2 more", result.stderr)
        self.assertIn("1 file of another type", result.stderr)

    def test_without_a_usable_file_the_run_fails_naming_the_types(self):  # AC9
        self.put("bad.txt", b"caf\xe9")
        result = self.find("beta")
        self.assertEqual((result.exit_code, result.stdout), (1, ""))
        self.assertIn(".txt, .md, .srt, .vtt, .pdf and .docx", result.stderr)
        self.assertIn("bad.txt", result.stderr)

    def test_path_limits_the_run_also_in_the_flows_work_folder(self):  # AC7
        self.put("top.md", "beta top")
        sub = self.put("sub/a.md", "beta sub")
        flow = self.put("s1/hits.txt", "beta flow", root=self.work)
        self.assertEqual(self.find("beta", path="sub").outputs["files"], [sub])
        self.assertEqual(self.find("beta", path=flow).outputs["files"], [flow])
        self.assertEqual(self.find("beta", path="../work").outputs["files"], [flow])
        self.assertEqual(self.find("beta", path="..").exit_code, 1)

    def test_output_saves_the_query_and_results_and_never_replaces_a_file(self):  # AC14, AC16
        self.put("a.md", "beta ships")
        result = self.find("beta", output="hits")
        saved = self.out / "hits.md"
        self.assertEqual(result.outputs["file"], str(saved), result.stderr)
        text = saved.read_text()
        self.assertIn("Query: beta", text)
        self.assertIn("beta ships", text)
        self.put("bad.txt", b"caf\xe9")
        again = self.find("beta", output="hits.md")
        self.assertEqual(again.exit_code, 1)
        self.assertIn("hits.md already exists", again.stderr)
        self.assertNotIn("bad.txt", again.stderr)  # refused before any file is read
        self.assertEqual(saved.read_text(), text)
        self.assertEqual(sorted(os.listdir(self.out)), ["hits.md"])

    def test_a_saved_result_is_not_searched_again(self):  # AC15
        a = self.put("a.md", "beta ships")
        self.out = self.inn  # saved into the folder searched, as with no --in
        self.assertEqual(self.find("beta", output="hits").exit_code, 0)
        result = self.find("beta")
        self.assertEqual(result.outputs["files"], [a], result.stdout)
        self.assertIn("info: 1 file saved by find not searched", result.stderr)
        self.assertNotIn("skipped", result.stderr)
        os.remove(a)
        only_saved = self.find("beta")
        self.assertEqual(only_saved.exit_code, 1)
        self.assertIn("no file could be searched", only_saved.stderr)

    def test_the_two_variables_change_their_limits(self):  # AC10
        self.put("a.md", "beta")
        self.put("b.md", "beta ships a lot")
        many = self.find("beta", env={"DOCK_FIND_MAX_FILES": "1"})
        self.assertEqual(many.exit_code, 1)
        self.assertIn("more than 1 files", many.stderr)
        large = self.find("beta", env={"DOCK_FIND_MAX_BYTES": "5"})
        self.assertIn("skipped b.md: too large", large.stderr)

    def test_no_query_or_file_text_reaches_stderr_also_when_the_run_fails(self):  # AC17
        self.put("a.md", f"{SECRET}FILE beta")
        self.put("bad.txt", f"{SECRET}BYTES ".encode() + b"\xe9")
        query = f"{SECRET}QUERY beta"
        for inputs in ({}, {"path": "gone"}, {"max": 99}):
            with self.subTest(inputs):
                self.assertNotIn(SECRET, self.find(query, **inputs).stderr)
        out = io.StringIO()
        with mock.patch.object(load, "load", side_effect=ValueError(f"{SECRET}ERROR")), \
                contextlib.redirect_stdout(out):
            self.assertEqual(rpc.invoke(self.params({"query": query}))["exit_code"], 1)
        self.assertIn("find failed: ValueError", out.getvalue())
        self.assertNotIn(SECRET, out.getvalue())

    def test_more_passages_or_text_than_one_run_holds_is_a_failure_suggesting_path(self):
        self.put("a.md", "# h\n" * 3)
        self.put("b.md", "# h\n" * 3)
        for name, limit in (("MAX_PASSAGES", 5), ("MAX_TEXT", 5)):
            out = io.StringIO()
            with self.subTest(name), mock.patch.object(run, name, limit), contextlib.redirect_stdout(out):
                self.assertEqual(rpc.invoke(self.params({"query": "h"}))["exit_code"], 1)
                self.assertIn("--path", out.getvalue())

    def test_a_cancel_during_reading_stops_the_run_and_saves_nothing(self):  # AC20
        self.put("a.md", "beta")
        reading, release, raised = threading.Event(), threading.Event(), []
        self.addCleanup(cancel.cancelled.clear)
        self.addCleanup(release.set)

        def blocked(found, call):
            reading.set()
            release.wait(30)
            return []

        def invoke():
            try:
                rpc.invoke(self.params({"query": "beta", "output": "hits"}))
            except cancel.Cancelled:
                raised.append(True)

        with mock.patch.object(load, "load", blocked), contextlib.redirect_stdout(io.StringIO()):
            thread = threading.Thread(target=invoke, daemon=True)
            thread.start()
            self.assertTrue(reading.wait(10), "no file was being read")
            cancel.cancelled.set()
            thread.join(2)
        self.assertEqual((thread.is_alive(), raised), (False, [True]))
        self.assertEqual(os.listdir(self.out), [])

    def test_pdf_and_word_matches_say_where_they_are_and_unusable_ones_why(self):  # AC21, AC22, AC24
        self.put("note.md", "the beta note")
        self.put("report.pdf", pdf("the cover", "beta ships in March", "the end"))
        cell = f"<w:tbl><w:tr><w:tc>{p('beta rent')}</w:tc></w:tr></w:tbl>"
        self.put("plan.docx", docx(p("Costs", "H1") + cell))
        self.put("scan.pdf", pdf(""))
        self.put("locked.pdf", LOCKED.read_bytes())
        self.put("cut.pdf", pdf("beta")[:120])
        result = self.find("beta")
        self.assertEqual(result.exit_code, 0, result.stderr)
        for shown in ("note.md, no heading", "report.pdf, page 2", 'plan.docx, "Costs"\n   beta rent'):
            self.assertIn(shown, result.stdout)
        for name, why in (("scan.pdf", "no text, run ocr on it first"), ("locked.pdf", "needs a password"),
                          ("cut.pdf", "damaged")):
            self.assertIn(f"warn: skipped {name}: {why}", result.stderr)

    def test_a_hostile_word_file_is_skipped_and_the_run_goes_on(self):  # AC25
        secret = Path(self.put("secret.bin", f"beta {SECRET}", root=self.work))
        entity = f'<!DOCTYPE w:document [<!ENTITY x SYSTEM "{secret.as_uri()}">]>'
        self.put("evil.docx", docx(p("beta &x;"), prolog=entity))
        self.put("good.md", "beta ships")
        result = self.find("beta")
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertIn("good.md", result.stdout)
        self.assertIn("warn: skipped evil.docx: damaged", result.stderr)
        self.assertNotIn(SECRET, result.stdout + result.stderr)

    def test_a_cancel_while_a_pdf_is_read_ends_the_run_and_its_child(self):  # AC20
        self.put("a.pdf", pdf("beta"))
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        server.settimeout(10)
        stand_in = self.work.parent / "stand_in.py"  # says it has started, then never answers
        stand_in.write_text("import os, socket\n"
                            f"s = socket.create_connection(('127.0.0.1', {server.getsockname()[1]}))\n"
                            "r, w = os.pipe()\nos.read(r, 1)\n")
        start = (f"import runpy, sys\nsys.path.insert(0, {str(MAIN.parent)!r})\nfrom work import child\n"
                 f"child.EXTRACT = {str(stand_in)!r}\nrunpy.run_path({str(MAIN)!r}, run_name='__main__')")
        proc = subprocess.Popen([sys.executable, "-c", start], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                text=True)
        guard = threading.Timer(20, proc.kill)
        guard.start()
        try:
            assert proc.stdin and proc.stdout

            def send(**msg):
                assert proc.stdin
                proc.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
                proc.stdin.flush()

            send(id=2, method="invoke", params=self.params({"query": "beta", "output": "hits"}))
            reading, _ = server.accept()
            self.addCleanup(reading.close)
            cancelled_at = time.monotonic()
            send(method="cancel")
            answer = next(m for line in proc.stdout if (m := json.loads(line)).get("id") == 2)
            self.assertEqual(answer["error"]["code"], -32800)
            self.assertLess(time.monotonic() - cancelled_at, 2)
            reading.settimeout(2)
            self.assertEqual(reading.recv(1), b"")  # the child is gone while the plugin still runs
            self.assertIsNone(proc.poll())
        finally:
            guard.cancel()
            proc.kill()
            proc.communicate()
        self.assertEqual(os.listdir(self.out), [])


if __name__ == "__main__":
    unittest.main()
