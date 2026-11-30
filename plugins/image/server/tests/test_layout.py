"""The server's code lives in src/, which is the import root."""

from pathlib import Path

import serve

SRC = Path(__file__).resolve().parent.parent / "src"


def test_serve_resolves_under_src():
    assert Path(serve.__file__).resolve() == SRC / "serve.py"
