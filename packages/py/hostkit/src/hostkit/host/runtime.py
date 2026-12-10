"""The container runtime for hosted apps: the `run` command line and the one place the runtime is called.

Every call goes through a Runner, so tests can record the argv instead of starting a container."""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from hostkit import isolation
from hostkit.host.errors import HostError
from hostkit.manifest import ManifestError

LABEL = "dev.dock.host"  # value: the app's name
LABEL_FOLDER = "dev.dock.host.folder"
LABEL_PORT = "dev.dock.host.port"
PREFIX = "dock-host-"
USER = "10001:10001"
CALL_TIMEOUT = 600  # the longest single call (a build that pulls its base)


@dataclass
class Result:
    code: int
    out: str  # stdout and stderr together


class Runner(Protocol):
    def run(self, args: list[str]) -> Result: ...
    def stream(self, args: list[str]) -> int: ...


class SubprocessRunner:
    """Calls the runtime found at first use (so a command that fails before it needs one does not need Docker)."""

    def __init__(self, resolve: Callable[[], str]):
        self._resolve = resolve
        self._path: str | None = None

    @property
    def path(self) -> str:
        if self._path is None:
            try:
                self._path = self._resolve()
            except ManifestError as e:
                raise HostError(str(e)) from e
        return self._path

    def run(self, args: list[str]) -> Result:
        try:
            r = subprocess.run(
                [self.path, *args], capture_output=True, text=True, timeout=CALL_TIMEOUT, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as e:
            raise HostError(f"container runtime '{self.path}' failed: {e}") from e
        return Result(r.returncode, r.stdout + r.stderr)

    def stream(self, args: list[str]) -> int:
        try:
            return subprocess.run([self.path, *args], check=False).returncode
        except OSError as e:
            raise HostError(f"container runtime '{self.path}' failed: {e}") from e
        except KeyboardInterrupt:
            return 130


def for_store(store) -> SubprocessRunner:
    return SubprocessRunner(lambda: isolation.resolve_runtime(isolation.config(store), store))


def container_name(name: str) -> str:
    return f"{PREFIX}{name}"


def run_argv(
    name: str,
    folder: Path,
    port: int,
    tag: str,
    env: Mapping[str, str],
    container_port: int = 8000,
    user: str | None = USER,
    command: list[str] | None = None,
) -> list[str]:
    """`run` arguments (without the runtime): detached, published on loopback only, no capabilities, read-only
    filesystem, no restart policy, and only the env values given. `user` None keeps the image's USER."""
    return [
        "run",
        "-d",
        "--name",
        container_name(name),
        "--label",
        f"{LABEL}={name}",
        "--label",
        f"{LABEL_FOLDER}={folder}",
        "--label",
        f"{LABEL_PORT}={port}",
        "-p",
        f"127.0.0.1:{port}:{container_port}",
        *(["--user", user] if user else []),
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--read-only",
        "--tmpfs",
        "/tmp",
        *[x for k, v in env.items() for x in ("-e", f"{k}={v}")],
        tag,
        *(command or []),
    ]
