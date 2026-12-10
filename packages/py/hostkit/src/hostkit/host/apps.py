"""Hosted apps: start, list, logs and stop. Every runtime call goes through the Runner given."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from hostkit.host import build, detect, names, runtime
from hostkit.host.errors import HostError
from hostkit.host.runtime import LABEL, Runner, container_name, run_argv

START_WAIT = 10.0  # seconds an app gets to stay up (and answer) before start returns anyway
POLL = 0.25
START_LOG_LINES = 20


@dataclass(frozen=True)
class App:
    name: str
    port: int | None
    status: str  # "running", "exited N", or the runtime's own word
    folder: str


def _status(text: str) -> str:
    if text.startswith("Up"):
        return "running"
    m = re.match(r"Exited \((-?\d+)\)", text)
    return f"exited {m.group(1)}" if m else text.lower()


PS_FORMAT = (
    '{"name":{{json .Names}},"status":{{json .Status}},"host":{{json (.Label "dev.dock.host")}},'
    '"port":{{json (.Label "dev.dock.host.port")}},"folder":{{json (.Label "dev.dock.host.folder")}}}'
)


def list_apps(runner: Runner) -> list[App]:
    """Each label is a JSON key of its own (a folder named `a,dev.dock.host=x` cannot forge another label)."""
    r = runner.run(["ps", "-a", "--filter", f"label={LABEL}", "--format", PS_FORMAT])
    if r.code != 0:
        raise HostError(
            f"container runtime is not reachable (start Docker or Podman, then retry): {r.out.strip()}"
        )
    found = []
    for line in r.out.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or not isinstance(row.get("host"), str) or not row["host"]:
            continue
        port = str(row.get("port", ""))
        found.append(
            App(
                row["host"],
                int(port) if port.isdigit() else None,
                _status(str(row.get("status", ""))),
                str(row.get("folder", "")),
            )
        )
    return found


def _find(runner: Runner, name: str) -> App | None:
    return next((a for a in list_apps(runner) if a.name == name), None)


def _remove(runner: Runner, name: str) -> None:
    r = runner.run(["rm", "-fv", container_name(name)])
    if r.code != 0:
        raise HostError(f"cannot remove {name}: {r.out.strip()}")


def start(
    runner: Runner,
    name: str | None,
    folder,
    port: int | None = None,
    app: str | None = None,
    cmd: str | None = None,
    env: Mapping[str, str] | None = None,
    replace: bool = False,
    *,
    probe: Callable[[int], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    wait: float = START_WAIT,
    rebuild: bool = False,
    say: Callable[[str], None] | None = None,
    confirm: Callable[[Path], None] | None = None,
    allow_root: bool = False,
) -> tuple[str, str]:
    """Build the folder's image (unless it is cached) and run it detached; returns (name, url). The order is: plan,
    tag, consent, build, then the old app of that name is removed, then run: a refusal or a failed build leaves the
    old app as it was. A failed start leaves nothing running (and no image this call built). `say` gets the notes
    for the user; `confirm` is called before a build and raises to refuse."""
    say = say or (lambda _: None)
    root = Path(folder)
    plan = detect.plan(root, app=app, cmd=cmd)  # before any runtime call: a bad folder needs no Docker
    root = root.resolve()
    for note in plan.notes:
        say(note)
    name = names.valid_name(name) if name else names.clean_name(root.name)
    port = names.check_port(port) if port is not None else names.free_port()
    existing = _find(runner, name)
    if existing is not None and existing.status == "running" and not replace:
        raise HostError(f"'{name}' is already running (on port {existing.port}); stop it, or use --replace")
    if (existing is None or port != existing.port) and names.port_busy(port):
        raise HostError(f"port {port} is busy: pick another with --port")
    if plan.kind == "dockerfile":
        found = build.secret_files(root)
        if found:
            say(
                f"{', '.join(found[:5])}{' and more' if len(found) > 5 else ''}: secret-looking files that your "
                ".dockerignore does not exclude are sent to the build and may end up in the image"
            )
    tag = build.image_tag(name, plan, root)
    built = False
    try:
        if (
            not rebuild
            and runner.run(["image", "inspect", tag]).code == 0
            and build.image_folder(runner, tag) == str(root)
        ):
            say("using cached image; --rebuild forces a build")
        else:
            if confirm is not None:
                confirm(root)
            built = True
            build.build_image(runner, root, plan, tag)
        user, container_port, command = runtime.USER, plan.container_port, None
        if plan.kind == "dockerfile":
            container_port = _dockerfile_port(runner, tag, say)
            image_user = build.image_user(runner, tag)
            if image_user and build.runs_as_root(image_user):
                if not allow_root:
                    raise HostError(
                        f"the image runs as root (USER {image_user}): fix the Dockerfile's USER, "
                        "or pass --allow-root to run it as root anyway"
                    )
                say("warning: running as root inside the container (--allow-root)")
            if image_user:
                user = None  # the image's own USER stays
            else:
                say(f"the image sets no USER: running as {runtime.USER}, which the image might not support")
            command = ["sh", "-c", plan.cmd] if plan.cmd is not None else None
            if vols := build.volumes(runner, tag):
                say(
                    f"the image declares VOLUME {', '.join(vols)}: those paths are writable despite the "
                    "read-only filesystem, and are removed with the app"
                )
        if existing is not None:
            _remove(runner, name)
        r = runner.run(run_argv(name, root, port, tag, env or {}, container_port, user, command))
        if r.code != 0:
            runner.run(["rm", "-fv", container_name(name)])
            raise HostError(f"cannot start '{name}': {r.out.strip()}")
        _wait_up(runner, name, port, probe or _answers, sleep, wait)
    except HostError:
        if built:
            runner.run(["image", "rm", tag])  # best effort: the image this call built is of no use
        raise
    build.prune(runner, name, tag)
    return name, f"http://127.0.0.1:{port}"


def _dockerfile_port(runner: Runner, tag: str, say: Callable[[str], None]) -> int:
    port = build.exposed_port(runner, tag)
    if port is None:
        say(f"the image EXPOSEs no tcp port: publishing container port {detect.CONTAINER_PORT}")
        return detect.CONTAINER_PORT
    say(f"publishing the image's EXPOSEd container port {port} (the lowest, if several)")
    return port


def _answers(port: int) -> bool:
    """Does something answer an HTTP request on the port? (Docker accepts the connection before the app listens,
    so a connect alone proves nothing: the reply is what counts, whatever its status.)"""
    import socket

    try:
        with socket.create_connection(("127.0.0.1", port), 1.0) as s:
            s.sendall(b"GET / HTTP/1.0\r\nHost: localhost\r\n\r\n")
            return bool(s.recv(1))
    except OSError:
        return False


def _wait_up(
    runner: Runner,
    name: str,
    port: int,
    probe: Callable[[int], bool],
    sleep: Callable[[float], None],
    wait: float,
) -> None:
    """Return once the app answers on its port, or after `wait` seconds while it is still up; fail if it exits."""
    deadline = time.monotonic() + wait
    while True:
        now = _find(runner, name)
        if now is None or now.status != "running":
            tail = runner.run(["logs", "--tail", str(START_LOG_LINES), container_name(name)]).out.rstrip()
            _remove(runner, name)
            raise HostError(f"'{name}' exited right after starting:\n{tail}")
        if probe(port) or time.monotonic() >= deadline:
            return
        sleep(POLL)


def logs(runner: Runner, name: str, follow: bool = False, tail: int | None = None) -> int:
    """The app's output, straight to the terminal; returns the runtime's exit code."""
    if _find(runner, name) is None:
        raise HostError(f"no app called '{name}' (see 'dock host list')")
    return runner.stream(
        [
            "logs",
            *(["-f"] if follow else []),
            *(["--tail", str(tail)] if tail is not None else []),
            container_name(name),
        ]
    )


def stop(runner: Runner, name: str | None = None, all_apps: bool = False) -> list[str]:
    """Remove one app (or all of them); returns the names removed."""
    known = [a.name for a in list_apps(runner)]
    if all_apps:
        chosen = known
    elif name in known:
        chosen = [name]
    else:
        raise HostError(f"no app called '{name}' (see 'dock host list')")
    for n in chosen:
        _remove(runner, n)
    return chosen
