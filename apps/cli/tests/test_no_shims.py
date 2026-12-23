"""apps/cli/src keeps no copy or re-export of what moved to the host (packages/py/hostkit/src/hostkit)."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
TESTS = SRC.parent / "tests"
HOST_SRC = SRC.parents[2] / "packages" / "py" / "hostkit" / "src" / "hostkit"

HOST = {p.stem for p in HOST_SRC.glob("*.py")} - {"__init__"}
# The CLI's own modules that happen to share a name with a host module: they hold real code (and are
# imported as `src.commands.flow` / `src.ui`); anything else with a host name is a copy or a shim.
OWN = {
    "src/commands/flow.py", "src/commands/queue.py", "src/commands/schedule.py", "src/ui/ui.py", "src/util/threads.py",
}
OWN_DOTTED = {
    "src.commands.flow", "src.commands.queue", "src.commands.schedule", "src.ui", "src.ui.ui", "src.util.threads",
}


def _py(root: Path) -> list[Path]:
    return sorted(root.rglob("*.py"))


def _name(path: Path) -> str:
    root = next(p for p in path.parents if p.name == "src")  # the real src, or a planted one in a test
    return str(path.relative_to(root.parent))


def _host_import(n: ast.AST) -> bool:
    """An import of the host package (`from hostkit.store import X`, `from hostkit import store`, `import hostkit.store`)."""
    if isinstance(n, ast.ImportFrom):
        return n.level == 0 and (n.module or "").split(".")[0] == "hostkit"
    return isinstance(n, ast.Import) and any(a.name.split(".")[0] == "hostkit" for a in n.names)


def _shims(src: Path) -> list[str]:
    problems = []
    for path in _py(src):
        body = [
            n
            for n in ast.parse(path.read_text(encoding="utf-8")).body
            if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))  # docstring
        ]
        hosts = [n for n in body if _host_import(n)]
        problems += [  # anywhere in the tree: inside try / if / a function too
            f"{_name(path)}: star import of {n.module}"
            for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(n, ast.ImportFrom) and _host_import(n) and any(a.name == "*" for a in n.names)
        ]
        if body and hosts and all(isinstance(n, ast.Import | ast.ImportFrom) for n in body):
            problems.append(f"{_name(path)}: only imports")
    return problems


def _moved_back(src: Path) -> list[str]:
    files = [_name(p) for p in _py(src) if p.stem in HOST and _name(p) not in OWN]
    # a package (src/store/__init__.py) counts too; src/ui is the CLI's real package
    dirs = [_name(d) for d in sorted(src.rglob("*")) if d.is_dir() and d.name in HOST and _name(d) != "src/ui"]
    return files + dirs


def _shape(path: Path) -> tuple[str, frozenset[str]]:
    """The module's AST without docstrings, and its top-level function / class names."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for n in ast.walk(tree):
        if isinstance(n, ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) and (
            n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)
        ):
            n.body = n.body[1:] or [ast.Pass()]
    names = frozenset(n.name for n in tree.body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef))
    return ast.dump(tree), names


def _own_copies(src: Path, host_src: Path) -> list[str]:
    problems = []
    for rel in sorted(OWN):
        own, host = src.parent / rel, host_src / Path(rel).name
        (own_dump, own_names), (host_dump, host_names) = _shape(own), _shape(host)
        if own_dump == host_dump:
            problems.append(f"{rel}: same code as the host's {host.name}")
        elif own_names == host_names:
            problems.append(f"{rel}: same top-level names as the host's {host.name}")
    return problems


def test_the_real_src_tree_has_no_shims_moved_modules_copies_or_reexports():
    # bug: a leftover shim (`from hostkit.store import *` or a module of only host imports) hides the move;
    # a moved module is copied back into src; the host's flow.py / ui.py is pasted over an own file
    assert _shims(SRC) == []
    assert _moved_back(SRC) == []
    assert _own_copies(SRC, HOST_SRC) == []
    assert _stale_imports() == []
    assert _all_reexports() == []


def _plant(tmp_path: Path, files: dict[str, str]) -> Path:
    src = tmp_path / "src"
    for rel, text in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text, encoding="utf-8")
    return src


def test_planted_violations_are_flagged(tmp_path):
    # bug: byte copy of the host's flow.py at src/commands/flow.py is accepted;
    # src/store/__init__.py (a moved-back package) is not flagged, as p.stem is __init__;
    # `try: from store import *` / inside `if` escapes a top-level-only scan
    host = tmp_path / "host"
    host.mkdir()
    (host / "flow.py").write_text('"""doc"""\n\ndef run():\n    return 1\n', encoding="utf-8")
    (host / "ui.py").write_text("class UI: ...\n", encoding="utf-8")
    (host / "queue.py").write_text("class Q: ...\n", encoding="utf-8")
    (host / "schedule.py").write_text("class S: ...\n", encoding="utf-8")
    (host / "threads.py").write_text("class T: ...\n", encoding="utf-8")
    src = _plant(tmp_path / "a", {"commands/flow.py": '"""other doc"""\n\ndef run():\n    return 1\n', "commands/queue.py": "class Q: ...\n", "commands/schedule.py": "class S: ...\n", "ui/ui.py": "class UI: ...\n", "util/threads.py": "class T: ...\n"})
    assert len(_own_copies(src, host)) == 5
    src = _plant(tmp_path / "b", {"store/__init__.py": "X = 1\n", "ui/__init__.py": ""})
    assert _moved_back(src) == ["src/store"]
    src = _plant(tmp_path / "c", {"a.py": "try:\n    from hostkit.store import *\nexcept ImportError:\n    pass\n"})
    assert any("star import" in x for x in _shims(src))


def _stale_imports() -> list[str]:
    # bug: an import of src.<moved> survives and only fails at run time, or a copy hides behind it
    problems = []
    for path in [*_py(SRC), *_py(TESTS)]:
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in n.names] if isinstance(n, ast.Import) else []
            if isinstance(n, ast.ImportFrom):
                mod = n.module or ""
                names = [mod] + ([f"{mod}.{a.name}" for a in n.names] if mod.split(".")[0] == "src" else [])
            problems += [
                f"{_name(path)}: {x}"
                for x in names
                if x.startswith("src.") and x.split(".")[-1] in HOST and x not in OWN_DOTTED
            ]
    return problems


def _all_reexports() -> list[str]:
    # bug: `from hostkit.store import Store` plus `__all__ = ["Store"]` turns a CLI module into a shim
    problems = []
    for path in _py(SRC):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = {a.asname or a.name for n in tree.body if _host_import(n) for a in getattr(n, "names", [])}
        for n in tree.body:
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in n.targets):
                exported = {e.value for e in getattr(n.value, "elts", []) if isinstance(e, ast.Constant)}
                problems += [f"{_name(path)}: __all__ re-exports {x}" for x in sorted(exported & imported)]
    return problems
