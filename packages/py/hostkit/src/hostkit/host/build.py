"""The image of a hosted app: a generated Dockerfile (or the folder's own, as it is) and the build call.

The build context is the folder. For a generated Dockerfile, a `<Dockerfile>.dockerignore` next to it (BuildKit
reads it in preference to the folder's own) holds the folder's .dockerignore plus .venv, __pycache__, .git and
secret-looking files (.env, keys); a runtime that does not read it (the classic builder) sends those along, and
only the image grows. A folder's own Dockerfile keeps its own .dockerignore.

The image tag hashes the generator, the Dockerfile, the dependency files, the folder's path and a fingerprint of
the context (path, size and mtime of each file), so code changes and a second folder of the same name rebuild."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from hostkit.host.detect import Plan
from hostkit.host.errors import HostError
from hostkit.host.runtime import LABEL_FOLDER, Runner

BASE = "python:3.15.2-slim"
UV_VERSION = "0.13.10"
UV_IMAGE = f"ghcr.io/astral-sh/uv:{UV_VERSION}"
UID = 10001
SECRETS = ("**/.env", "**/.env.*", "**/*.pem", "**/*.key", "**/.netrc", "**/.git*")
ALWAYS_IGNORED = (".venv", "__pycache__", ".git", *SECRETS)
LOG_LINES = 40
# bump the number when the generated Dockerfile's meaning changes without its text changing
GENERATOR_VERSION = f"2-uv{UV_VERSION}"
NOISE_DIRS = (".venv", "node_modules", "__pycache__")  # not searched for secret files
DEPS_FILES = ("pyproject.toml", "uv.lock", "requirements.txt")


def repository(name: str) -> str:
    return f"dock-host/{name}"


def _regex(pattern: str) -> re.Pattern[str]:
    """A .dockerignore pattern as a regex over a relative path with `/` separators."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def _matcher(text: str):
    """`ignored(relative path)` for the patterns of a .dockerignore (last match wins, `!` re-includes); a pattern
    that matches a folder excludes what is below it. Best effort: the rules of Docker, not all of its corners."""
    rules = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        line = line.lstrip("!").strip().lstrip("/").rstrip("/")
        if line:
            rules.append((negate, _regex(line)))

    def ignored(rel: str) -> bool:
        parts = rel.split("/")
        state = False
        for negate, rx in rules:
            if any(rx.fullmatch("/".join(parts[:n])) for n in range(1, len(parts) + 1)):
                state = not negate
        return state

    return ignored


def _own_ignore(folder: Path) -> str:
    try:
        return (folder / ".dockerignore").read_text(encoding="utf-8")
    except OSError, ValueError:
        return ""


def _files(folder: Path, ignored, skip=()):
    """(relative path, stat result) of each file of the context that is not ignored (ignored folders are not entered)."""
    for top, dirs, names in os.walk(folder):
        here = Path(top).relative_to(folder)
        dirs[:] = sorted(d for d in dirs if d not in skip and not ignored((here / d).as_posix()))
        for n in sorted(names):
            rel = (here / n).as_posix()
            if not ignored(rel):
                try:
                    yield rel, os.lstat(folder / rel)
                except OSError:
                    pass


def _fingerprint(folder: Path, plan: Plan) -> bytes:
    ignored = _matcher(_own_ignore(folder) if plan.kind == "dockerfile" else _ignore(folder))
    h = hashlib.sha256()
    for rel, st in _files(folder, ignored):
        h.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return h.digest()


def image_tag(name: str, plan: Plan, folder) -> str:
    """`dock-host/<name>:<12 hex>` of the generator version, the Dockerfile text, the dependency files' bytes, the
    folder's resolved path and the fingerprint of the context."""
    folder = Path(folder).resolve()
    own = plan.kind == "dockerfile"
    text = (folder / "Dockerfile").read_bytes() if own else dockerfile(plan, folder).encode()
    h = hashlib.sha256()
    for part in (GENERATOR_VERSION.encode(), text, str(folder).encode(), _fingerprint(folder, plan)):
        h.update(len(part).to_bytes(8, "big") + part)
    for dep in DEPS_FILES:
        try:
            data = (folder / dep).read_bytes()
        except OSError:
            data = b""
        h.update(dep.encode() + b"\0" + len(data).to_bytes(8, "big") + data)
    return f"{repository(name)}:{h.hexdigest()[:12]}"


def secret_files(folder) -> list[str]:
    """Secret-looking files (and .git) of the folder that its .dockerignore does not exclude: they would travel
    into the build context of a folder's own Dockerfile. Best effort."""
    folder = Path(folder)
    ignored = _matcher(_own_ignore(folder))
    secret = _matcher("\n".join(SECRETS))
    found = []
    for top, dirs, names in os.walk(folder):
        here = Path(top).relative_to(folder)
        for d in sorted(dirs):
            if d == ".git" and not ignored((here / d).as_posix()):
                found.append((here / d).as_posix())
        dirs[:] = sorted(
            d for d in dirs if d not in NOISE_DIRS and d != ".git" and not ignored((here / d).as_posix())
        )
        found += [r for n in sorted(names) if secret(r := (here / n).as_posix()) and not ignored(r)]
    return found


def _mentions(folder: Path, plan: Plan, server: str) -> bool:
    for name in plan.deps_files:
        try:
            if server in (folder / name).read_text(encoding="utf-8", errors="replace").lower():
                return True
        except OSError:
            pass
    return False


def _cmd(plan: Plan) -> list[str]:
    if plan.cmd is not None:
        return ["sh", "-c", plan.cmd]
    if plan.server == "gunicorn":
        return ["gunicorn", "-b", f"0.0.0.0:{plan.container_port}", plan.entry or ""]
    return ["uvicorn", plan.entry or "", "--host", "0.0.0.0", "--port", str(plan.container_port)]


def _quote(value: str) -> str:
    """A Dockerfile ENV value as one double-quoted word: no newline, no `$` expansion."""
    body = json.dumps(value, ensure_ascii=False)[1:-1]
    return '"' + body.replace("$", "\\$") + '"'


def dockerfile(plan: Plan, folder) -> str:
    folder = Path(folder)
    uv = plan.kind == "uv"
    out = [
        f"FROM {BASE}",
        f"COPY --from={UV_IMAGE} /uv /usr/local/bin/uv",
        f"RUN useradd --uid {UID} --user-group --no-create-home --shell /usr/sbin/nologin app",
        "ENV PYTHONUNBUFFERED=1 UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never",
    ]
    if uv:
        out.append("ENV UV_PROJECT_ENVIRONMENT=/venv PATH=/venv/bin:$PATH")
    out += ["WORKDIR /app", "COPY . /app", "RUN chmod -R a+rX /app"]
    if uv:
        out.append("RUN uv sync --frozen --no-dev" if plan.lock else "RUN uv sync --no-dev")
    else:
        out.append("RUN uv pip install --system -r requirements.txt")
    if plan.server and not _mentions(folder, plan, plan.server):
        out.append(
            f"RUN uv pip install --python /venv/bin/python {plan.server}"
            if uv
            else f"RUN uv pip install --system {plan.server}"
        )
    out += [f"ENV {k}={_quote(v)}" for k, v in plan.env.items()]
    out += [f"EXPOSE {plan.container_port}", f"USER {UID}", f"CMD {json.dumps(_cmd(plan))}", ""]
    return "\n".join(out)


def _ignore(folder: Path) -> str:
    own = folder / ".dockerignore"
    try:
        text = own.read_text(encoding="utf-8") if own.is_file() else ""
    except OSError:
        text = ""
    return text.rstrip("\n") + ("\n" if text else "") + "\n".join(ALWAYS_IGNORED) + "\n"


def build_image(runner: Runner, folder, plan: Plan, tag: str) -> None:
    """Build `tag`; a failure is a HostError with the last 40 lines of output."""
    folder = Path(folder).resolve()
    label = ["--label", f"{LABEL_FOLDER}={folder}"]
    if plan.kind == "dockerfile":  # the folder's own Dockerfile and .dockerignore, as they are
        result = runner.run(["build", "-t", tag, *label, str(folder)])
    else:
        with tempfile.TemporaryDirectory(prefix="dock-host-") as tmp:
            df = Path(tmp) / "Dockerfile"
            df.write_text(dockerfile(plan, folder), encoding="utf-8")
            Path(f"{df}.dockerignore").write_text(_ignore(folder), encoding="utf-8")
            result = runner.run(["build", "-t", tag, *label, "-f", str(df), str(folder)])
    if result.code != 0:
        tail = "\n".join(result.out.splitlines()[-LOG_LINES:])
        raise HostError(f"image build failed:\n{tail}")


def exposed_port(runner: Runner, tag: str) -> int | None:
    """The lowest tcp port the image EXPOSEs, or None."""
    r = runner.run(["image", "inspect", "--format", "{{json .Config.ExposedPorts}}", tag])
    try:
        ports = json.loads(r.out.strip() or "null") if r.code == 0 else None
    except ValueError:
        ports = None
    found = [int(p.split("/")[0]) for p in (ports or {}) if p.endswith("/tcp") or "/" not in p]
    return min(found) if found else None


def image_user(runner: Runner, tag: str) -> str:
    r = runner.run(["image", "inspect", "--format", "{{.Config.User}}", tag])
    return r.out.strip() if r.code == 0 else ""


def runs_as_root(user: str) -> bool:
    """Does an image's non-empty USER (name or id, optionally `:group`) mean root?"""
    return user.partition(":")[0] in ("", "root", "0")


def image_folder(runner: Runner, tag: str) -> str | None:
    """The folder the image was built from (its label), or None."""
    r = runner.run(["image", "inspect", "--format", "{{json .Config.Labels}}", tag])
    try:
        labels = json.loads(r.out.strip() or "null") if r.code == 0 else None
    except ValueError:
        labels = None
    value = labels.get(LABEL_FOLDER) if isinstance(labels, dict) else None
    return value if isinstance(value, str) else None


def volumes(runner: Runner, tag: str) -> list[str]:
    """The paths the image declares as VOLUME, sorted."""
    r = runner.run(["image", "inspect", "--format", "{{json .Config.Volumes}}", tag])
    try:
        found = json.loads(r.out.strip() or "null") if r.code == 0 else None
    except ValueError:
        found = None
    return sorted(found) if isinstance(found, dict) else []


def prune(runner: Runner, name: str, keep: str) -> None:
    """Remove the app's older images (best effort)."""
    r = runner.run(
        ["image", "ls", "--filter", f"reference={repository(name)}", "--format", "{{.Repository}}:{{.Tag}}"]
    )
    for tag in r.out.split() if r.code == 0 else ():
        if tag != keep and tag.startswith(repository(name) + ":"):
            runner.run(["image", "rm", tag])
