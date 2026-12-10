"""Decide how to run a folder: dependency tool, entry point and server. The user's code is only parsed, never run."""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path

from hostkit.host.errors import HostError

CONTAINER_PORT = 8000
ASGI = {"FastAPI", "Starlette"}  # served by uvicorn
WSGI = {"Flask"}  # served by gunicorn
_APP = re.compile(r"[A-Za-z_][\w.]*:[A-Za-z_]\w*")


@dataclass(frozen=True)
class Plan:
    kind: str  # "uv" (pyproject.toml), "pip" (requirements.txt) or "dockerfile" (the folder's own)
    entry: str | None  # "module:object"; None with --cmd
    server: str | None  # "uvicorn" | "gunicorn"; None with --cmd
    container_port: int = CONTAINER_PORT
    deps_files: tuple[str, ...] = ()
    lock: bool = False  # uv.lock is present
    env: dict[str, str] = field(default_factory=dict)  # set in the image (Django settings, a src layout)
    cmd: str | None = None
    notes: tuple[str, ...] = ()  # for the user: what detection skipped


def plan(folder, app: str | None = None, cmd: str | None = None) -> Plan:
    root = Path(folder)
    if not root.is_dir():
        raise HostError(f"{folder}: not a folder")
    if (root / "Dockerfile").is_file():
        if app is not None:
            raise HostError(
                "--app cannot be used with a folder that has its own Dockerfile (--cmd may override its CMD)"
            )
        return Plan("dockerfile", None, None, cmd=cmd)
    if (root / "pyproject.toml").is_file():
        lock = (root / "uv.lock").is_file()
        kind, deps = "uv", ("pyproject.toml", *(("uv.lock",) if lock else ()))
    elif (root / "requirements.txt").is_file():
        kind, deps, lock = "pip", ("requirements.txt",), False
    else:
        raise HostError(f"{folder}: no pyproject.toml or requirements.txt")
    if cmd is not None:
        return Plan(kind, None, None, deps_files=deps, lock=lock, cmd=cmd)
    if app is not None:
        entry, server, env = _given(root, app)
        notes: list[str] = []
    else:
        entry, server, env, notes = _detect(root)
    return Plan(kind, entry, server, deps_files=deps, lock=lock, env=env, notes=tuple(notes))


def _constructor(tree: ast.Module, obj: str) -> str | None:
    """The framework class a module-level `obj = X(...)` calls, or None."""
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        if not any(isinstance(t, ast.Name) and t.id == obj for t in targets) or not isinstance(
            value, ast.Call
        ):
            continue
        f = value.func
        return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
    return None


def _tree(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except OSError, SyntaxError, ValueError, RecursionError, MemoryError:
        return None


def _assigned(tree: ast.Module, name: str) -> bool:
    return any(
        isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)
        for n in tree.body
    )


def _module_objects(tree: ast.Module):
    """(object name, framework class) for each module-level `X = Framework(...)`."""
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            f = node.value.func
            cls = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            if cls in ASGI | WSGI:
                for t in node.targets:
                    if isinstance(t, ast.Name):
                        yield t.id, cls


def _identifier(name: str) -> bool:
    return name.isascii() and name.isidentifier()


def _detect(root: Path) -> tuple[str, str, dict[str, str], list[str]]:
    notes: list[str] = []
    found: list[tuple[str, str, dict[str, str]]] = []
    files = [
        (root / "main.py", "main", {}),
        (root / "app.py", "app", {}),
        (root / "app" / "main.py", "app.main", {}),
    ]
    for p in sorted(root.glob("src/*/main.py")):
        if _identifier(p.parent.name):
            files.append((p, f"{p.parent.name}.main", {"PYTHONPATH": "/app/src"}))
        else:
            notes.append(
                f"skipped src/{p.parent.name}/main.py: '{p.parent.name}' is not a Python package name"
            )
    for path, module, env in files:
        tree = _tree(path) if path.is_file() else None
        for obj, cls in _module_objects(tree) if tree else ():
            found.append((f"{module}:{obj}", "uvicorn" if cls in ASGI else "gunicorn", env))
    for path in sorted(root.glob("*/wsgi.py")):
        tree = _tree(path)
        if tree and _assigned(tree, "application"):
            pkg = path.parent.name
            if not _identifier(pkg):
                notes.append(f"skipped {pkg}/wsgi.py: '{pkg}' is not a Python package name")
                continue
            found.append(
                (f"{pkg}.wsgi:application", "gunicorn", {"DJANGO_SETTINGS_MODULE": f"{pkg}.settings"})
            )
    if len(found) == 1:
        return (*found[0], notes)
    if not found:
        raise HostError(
            "no app found (looked in main.py, app.py, app/main.py, src/*/main.py and */wsgi.py); "
            "name it with --app module:object, or run a command with --cmd"
            + "".join(f" ({n})" for n in notes)
        )
    listing = ", ".join(e for e, _, _ in found)
    raise HostError(f"several apps found: {listing}; pick one with --app module:object")


def _given(root: Path, app: str) -> tuple[str, str, dict[str, str]]:
    if not _APP.fullmatch(app):
        raise HostError(f"invalid --app '{app}': use mod:obj, e.g. main:app")
    module, obj = app.split(":")
    if module.endswith(".wsgi"):
        return app, "gunicorn", {}
    rel = Path(*module.split("."))
    for base, env in ((root, {}), (root / "src", {"PYTHONPATH": "/app/src"})):
        for path in (base / rel.with_suffix(".py"), base / rel / "__init__.py"):
            tree = _tree(path) if path.is_file() else None
            if tree:
                cls = _constructor(tree, obj)
                if cls in WSGI:
                    return app, "gunicorn", env
                if cls in ASGI:
                    return app, "uvicorn", env
    return app, "uvicorn", {}
