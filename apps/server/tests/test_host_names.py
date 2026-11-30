"""Every host module name resolves to the host's file in this env, never to a same-named file of the server."""

import importlib
from pathlib import Path

HOST_SRC = Path(__file__).resolve().parents[3] / "packages" / "py" / "host" / "src"


def test_host_module_names_resolve_to_the_host_src():
    # bug: a server-side folder or file named like a host module (tests/ui, a src copy) shadows the host's module
    problems = []
    for stem in sorted(p.stem for p in HOST_SRC.glob("*.py")):
        file = Path(str(importlib.import_module(stem).__file__)).resolve()
        if file.parent != HOST_SRC:
            problems.append(f"{stem} -> {file}")
    assert problems == []
