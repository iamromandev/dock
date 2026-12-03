"""PDF fixtures generated with pikepdf, and a driver that runs main.py over stdio (no Docker)."""

import json
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import pikepdf
import pytest
from pikepdf import Dictionary, Name

MAIN = Path(__file__).resolve().parent.parent / "src" / "main.py"


def text_pdf(path, labels):
    """One page per label; each page draws its label in Helvetica, so page order can be read back from the text."""
    pdf = pikepdf.new()
    font = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica))
    for label in labels:
        page = pdf.add_blank_page(page_size=(200, 300))
        page.Resources = Dictionary(Font=Dictionary(F1=font))
        page.Contents = pdf.make_stream(f"BT /F1 24 Tf 20 150 Td ({label}) Tj ET".encode())
    pdf.docinfo["/Title"] = "Fixture"
    pdf.docinfo["/Author"] = "Tester"
    pdf.save(path)
    return path


def labels(path):
    """The label of each page of a PDF, in order ("" for a page without text)."""
    out = []
    with pikepdf.open(path) as pdf:
        for page in pdf.pages:
            words = [str(op.operands[0]) for op in pikepdf.parse_content_stream(page) if str(op.operator) == "Tj"]
            out.append("".join(words))
    return out


def rotations(path):
    with pikepdf.open(path) as pdf:
        return [int(p.obj.get("/Rotate", 0)) for p in pdf.pages]


def image_pdf(path):
    pdf = pikepdf.new()
    page = pdf.add_blank_page(page_size=(200, 300))
    image = pdf.make_stream(bytes(range(4)))
    image.Type, image.Subtype, image.Width, image.Height = Name.XObject, Name.Image, 2, 2
    image.ColorSpace, image.BitsPerComponent = Name.DeviceGray, 8
    page.Resources = Dictionary(XObject=Dictionary(Im0=image))
    page.Contents = pdf.make_stream(b"q 100 0 0 100 10 10 cm /Im0 Do Q")
    pdf.save(path)
    return path


@pytest.fixture(scope="session")
def pdfs(tmp_path_factory):
    """The in folder: small PDFs by name."""
    d = tmp_path_factory.mktemp("in")
    text_pdf(d / "a.pdf", ["A1", "A2"])
    text_pdf(d / "b.pdf", ["B1", "B2", "B3"])
    text_pdf(d / "c.pdf", ["C1"])
    text_pdf(d / "five.pdf", [f"P{i}" for i in range(1, 6)])
    image_pdf(d / "image.pdf")
    with pikepdf.open(d / "a.pdf") as pdf:
        pdf.save(d / "enc.pdf", encryption=pikepdf.Encryption(user="secret", owner="owner"))
        pdf.save(d / "owner.pdf", encryption=pikepdf.Encryption(user="", owner="owner"))
    data = (d / "b.pdf").read_bytes()
    (d / "truncated.pdf").write_bytes(data[:60])
    text_pdf(d / "thirty.pdf", [f"T{i}" for i in range(1, 31)])
    data = (d / "thirty.pdf").read_bytes()
    (d / "cut.pdf").write_bytes(data[: len(data) // 2])  # 30 pages cut at half its bytes
    (d / "random.pdf").write_bytes(os.urandom(2000))
    (d / "mixed.pdf").write_bytes(b"")
    with pikepdf.open(d / "a.pdf") as pdf, pikepdf.open(d / "image.pdf") as img:
        pdf.pages.extend(img.pages)
        pdf.save(d / "mixed.pdf")
    return d


@dataclass
class Result:
    answer: dict
    logs: list = field(default_factory=list)
    tables: list = field(default_factory=list)
    seconds: float = 0.0
    forms: list = field(default_factory=list)  # the params of every form request the plugin sent
    raw: str = ""  # every line the plugin wrote to stdout

    @property
    def code(self):
        return self.answer.get("result", {}).get("exit_code")

    @property
    def error_code(self):
        return self.answer.get("error", {}).get("code")

    @property
    def outputs(self):
        return self.answer.get("result", {}).get("outputs")

    def said(self, level=None):
        return [m for lv, m in self.logs if level in (None, lv)]


class Session:
    """One main.py process: start an invoke, optionally cancel it, then read the answer."""

    def __init__(self, inputs, in_dir, out_dir, env=None, answers=()):
        self.answers = list(answers)  # one per form request: a password, or None for "the user cancelled"
        self.forms = []
        self.raw = []
        full_env = {**os.environ, **(env or {})}
        self.p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  env=full_env, cwd=str(out_dir))
        self.started = time.monotonic()
        self.lines = []
        self.timer = threading.Timer(120, self.p.kill)
        self.timer.start()
        self.send(id=1, method="initialize", params={})
        self.send(id=2, method="invoke", params={"command": "pdf", "inputs": inputs, "cwd": str(out_dir), "in_dir": str(in_dir)})

    def send(self, **msg):
        assert self.p.stdin
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        self.p.stdin.flush()

    def wait_for_log(self, text):
        assert self.p.stdout
        while True:
            line = self.p.stdout.readline()
            assert line, f"plugin ended before the log line {text!r}"
            self.lines.append(json.loads(line))
            if text in str(self.lines[-1].get("params", {}).get("message", "")):
                return

    def cancel(self):
        self.send(method="cancel", params={"id": 2})

    def finish(self):
        assert self.p.stdout
        self.send(id=3, method="shutdown", params={})
        for line in self.p.stdout:
            self.raw.append(line)
            msg = json.loads(line)
            self.lines.append(msg)
            if msg.get("method") == "form":
                self.forms.append(msg["params"])
                answer = self.answers.pop(0) if self.answers else None
                names = [f["name"] for f in msg["params"]["fields"]]
                reply = {"eof": True} if answer is None else {"values": {n: answer for n in names}}
                if isinstance(answer, dict):
                    reply = {"values": answer}
                self.send(id=msg["id"], result=reply)
        self.p.wait()
        self.timer.cancel()
        by_id = {m.get("id"): m for m in self.lines if "id" in m and "method" not in m}
        notes = [m for m in self.lines if "method" in m]
        return Result(by_id[2], [(m["params"]["level"], m["params"]["message"]) for m in notes if m["method"] == "log"],
                      [m["params"] for m in notes if m["method"] == "table"], time.monotonic() - self.started,
                      self.forms, "".join(self.raw))


class Pdf:
    """pdf(inputs, env=None, in_dir=pdfs, out_dir=out) -> Result. The out folder is tmp_path/out."""

    def __init__(self, pdfs, out):
        self.pdfs, self.out = pdfs, out

    def __call__(self, inputs, env=None, in_dir=None, out_dir=None, answers=()):
        return Session(inputs, in_dir or self.pdfs, out_dir or self.out, env, answers).finish()

    def start(self, inputs, env=None, in_dir=None):
        return Session(inputs, in_dir or self.pdfs, self.out, env)


@pytest.fixture
def pdf(pdfs, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    return Pdf(pdfs, out)
