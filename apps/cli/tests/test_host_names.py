"""Every host module name resolves to the host's file in this env, never to a same-named file of the CLI."""

import importlib
import sys
from pathlib import Path

HOST_SRC = Path(__file__).resolve().parents[3] / "packages" / "py" / "host" / "src"


def test_host_module_names_resolve_to_the_host_src():
    # bug: a CLI-side folder or file named like a host module (tests/ui, a src copy) shadows the host's module
    problems = []
    for stem in sorted(p.stem for p in HOST_SRC.glob("*.py")):
        file = Path(str(importlib.import_module(stem).__file__)).resolve()
        if file.parent != HOST_SRC:
            problems.append(f"{stem} -> {file}")
    assert problems == []


def test_cli_src_is_not_on_sys_path():
    # bug: with apps/cli/src on sys.path, `import flow` / `from ui import UI` in the CLI import the CLI's own file
    cli_src = HOST_SRC.parents[3] / "apps" / "cli" / "src"
    assert [p for p in sys.path if p and Path(p).resolve() == cli_src.resolve()] == []
