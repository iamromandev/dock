"""The server's code lives in src/, which is the import root."""

import importlib
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"


def test_modules_resolve_under_src():
    for name in ["serve", "player", "urls", "meta", "store", "text"]:
        module = importlib.import_module(name)
        assert Path(str(module.__file__)).resolve() == SRC / f"{name}.py"
