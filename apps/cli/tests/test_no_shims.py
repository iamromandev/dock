"""apps/cli/src keeps no copy or re-export of what moved to the host (packages/py/hostkit/src/hostkit)."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
TESTS = SRC.parent / "tests"
HOST_SRC = SRC.parents[2] / "packages" / "py" / "hostkit" / "src" / "hostkit"

HOST = {p.stem for p in HOST_SRC.glob("*.py")} - {"__init__"}
# The CLI's own modules that happen to share a name with a host module: they hold real code (and are
# imported as `src.commands.flow` / `src.ui`); anything else with a host name is a copy or a shim.
OWN = {"src/commands/flow.py", "src/ui/ui.py"}
OWN_DOTTED = {"src.commands.flow", "src.ui", "src.ui.ui"}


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


def test_no_src_module_reexports_the_host():
    # bug: a leftover shim (`from hostkit.store import *` or a module of only host imports) hides the move
    assert _shims(SRC) == []


def test_no_moved_module_is_back_in_src():
    # bug: a moved module is copied back into src (with real code), and parts of the CLI use the stale copy
    assert _moved_back(SRC) == []


def test_own_modules_are_not_copies_of_the_host():
    # bug: the host's flow.py / ui.py pasted over the CLI's own file passes the path-only exemption
    assert _own_copies(SRC, HOST_SRC) == []


def _plant(tmp_path: Path, files: dict[str, str]) -> Path:
    src = tmp_path / "src"
    for rel, text in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text, encoding="utf-8")
    return src


def test_planted_copy_of_a_host_module_over_an_own_module_is_flagged(tmp_path):
    # bug: byte copy of the host's flow.py at src/commands/flow.py is accepted
    host = tmp_path / "host"
    host.mkdir()
    (host / "flow.py").write_text('"""doc"""\n\ndef run():\n    return 1\n', encoding="utf-8")
    (host / "ui.py").write_text("class UI: ...\n", encoding="utf-8")
    src = _plant(tmp_path, {"commands/flow.py": '"""other doc"""\n\ndef run():\n    return 1\n', "ui/ui.py": "class UI: ...\n"})
    assert len(_own_copies(src, host)) == 2


def test_planted_package_named_like_a_host_module_is_flagged(tmp_path):
    # bug: src/store/__init__.py (a moved-back package) is not flagged, as p.stem is __init__
    src = _plant(tmp_path, {"store/__init__.py": "X = 1\n", "ui/__init__.py": ""})
    assert _moved_back(src) == ["src/store"]


def test_planted_nested_star_import_of_a_host_module_is_flagged(tmp_path):
    # bug: `try: from store import *` / inside `if` escapes a top-level-only scan
    src = _plant(tmp_path, {"a.py": "try:\n    from hostkit.store import *\nexcept ImportError:\n    pass\n"})
    assert any("star import" in x for x in _shims(src))


def test_nothing_imports_a_moved_module_from_src():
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
    assert problems == []


def test_no_src_module_reexports_through_all():
    # bug: `from hostkit.store import Store` plus `__all__ = ["Store"]` turns a CLI module into a shim
    problems = []
    for path in _py(SRC):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        imported = {a.asname or a.name for n in tree.body if _host_import(n) for a in getattr(n, "names", [])}
        for n in tree.body:
            if isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in n.targets):
                exported = {e.value for e in getattr(n.value, "elts", []) if isinstance(e, ast.Constant)}
                problems += [f"{_name(path)}: __all__ re-exports {x}" for x in sorted(exported & imported)]
    assert problems == []
