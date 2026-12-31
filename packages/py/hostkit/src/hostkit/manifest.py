"""Reading plugin.toml. The host learns everything about a plugin from here,
without running any plugin code."""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from hostkit import API_VERSION
from hostkit.appspec import app_from_toml
from hostkit.inputs import InputSpec, specs_from_toml
from hostkit.uispec import ui_from_toml


class ManifestError(Exception):
    pass


class NotAContainerPlugin(ManifestError):
    """A `[run]` table with no `container` entry, or with an entry for something other than a container."""


REMOVED_TABLES = {  # config.toml tables of features dock no longer has: no plugin may be started with one
    "isolation": '[isolation] was replaced by [container] runtime = "docker" (or podman, or a path)',
    "wasm": "[wasm] is no longer supported: dock runs plugins only in a container",
    "http": "[http] is no longer supported: HTTP through dock was removed",
    "providers": "[providers] is no longer supported: capabilities were removed",
    "serve": "[serve] is no longer supported: dock serve was removed",
}


def check_removed_tables(data: dict, path) -> None:
    for table, message in REMOVED_TABLES.items():
        if table in data:
            raise ManifestError(f"{path}: {message}")


@dataclass
class Command:
    name: str
    summary: str = ""
    inputs: list[InputSpec] | None = None  # None = undeclared; [] = declares none
    keywords: list[str] = field(default_factory=list)  # extra words `dock search` matches
    ui: dict | None = None  # [commands.ui], checked and cleaned (see uispec)


_PLUGIN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")  # one path component: it names folders under the store
_COMMAND_NAME = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]*"
)  # typed at a prompt, completed, listed: no ':' (plugin:command)
_TAG_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
KNOWN_PERMISSIONS = ("network", "fs:write:cwd", "fs:read:in", "llm")
ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")
RESERVED_ENV = {"HOME", "PATH", "LANG", "TZ", "DOCK_PLUGIN_ID", "DOCK_API_VERSION"}  # dock sets these itself


def _env_names(path: Path, caps: dict) -> list[str]:
    """[capabilities].env: host variables a plugin asks to receive in its container, de-duplicated in order."""
    names = caps.get("env", [])
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        raise ManifestError(f"{path}: [capabilities].env must be a list of names")
    for n in names:
        if not ENV_NAME.fullmatch(n):
            raise ManifestError(
                f"{path}: env entry '{n}' must look like an environment variable name (A-Z, 0-9, _)"
            )
        if n in RESERVED_ENV:
            raise ManifestError(f"{path}: env entry '{n}' is set by dock already")
    return list(dict.fromkeys(names))


@dataclass
class ContainerRun:
    """How to run the plugin inside the image built from its Dockerfile."""

    cmd: str
    args: list[str] = field(default_factory=list)
    dockerfile: str = "Dockerfile"  # relative to the plugin root, must stay inside it


def _container_run(path: Path, root: Path, spec) -> ContainerRun:
    where = f"{path}: [run].container"
    if not isinstance(spec, dict):
        raise ManifestError(f'{where} must be a table like {{ cmd = "..." }}')
    cmd = spec.get("cmd")
    if not isinstance(cmd, str) or not cmd:
        raise ManifestError(f"{where} needs a 'cmd'")
    args = spec.get("args", [])
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise ManifestError(f"{where} 'args' must be a list of strings")
    dockerfile = spec.get("dockerfile", "Dockerfile")
    if not isinstance(dockerfile, str) or not dockerfile:
        raise ManifestError(f"{where} 'dockerfile' must be a path")
    if not (root / dockerfile).resolve().is_relative_to(root):
        raise ManifestError(f"{where} 'dockerfile' must stay inside the plugin folder: {dockerfile}")
    return ContainerRun(cmd, list(args), dockerfile)


_BARE_CMD = re.compile(r"[A-Za-z0-9._+-]+")
_SERVER_KEYS = ("cmd", "args", "port", "health", "start_timeout", "local_only")


@dataclass(frozen=True)
class ServerSpec:
    """[server]: a program on the host that dock keeps answering before it runs the plugin's commands."""

    cmd: str
    args: tuple[str, ...]
    port: int
    health: str = "/health"
    start_timeout: int = 60
    local_only: bool = False  # never shared over the mesh, and jobs from paired machines may not run the plugin

    def key(self) -> str:
        """What the user approves: the command line and the port. A change to either is a new grant."""
        return shlex.join([self.cmd, *self.args]) + f" :{self.port}"


def _int_in(where: str, name: str, value, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ManifestError(f"{where} '{name}' must be an integer from {low} to {high}")
    return value


def _server_spec(path: Path, root: Path, spec) -> ServerSpec:
    where = f"{path}: [server]"
    if not isinstance(spec, dict):
        raise ManifestError(f"{where} must be a table")
    for key in spec:
        if key not in _SERVER_KEYS:
            raise ManifestError(f"{where} {key!r}: unknown key (known: {', '.join(_SERVER_KEYS)})")
    cmd = spec.get("cmd")
    if not isinstance(cmd, str) or not cmd:
        raise ManifestError(f"{where} needs a 'cmd'")
    if "/" in cmd:  # a path: relative, and it must stay under the plugin folder
        if cmd.startswith("/") or ".." in Path(cmd).parts or not (root / cmd).resolve().is_relative_to(root):
            raise ManifestError(
                f"{where} 'cmd' must be a bare name or a relative path inside the plugin folder: {cmd!r}"
            )
    elif not _BARE_CMD.fullmatch(cmd) or cmd in (".", ".."):
        raise ManifestError(
            f"{where} 'cmd' must be a bare program name (letters, digits, . _ + -) or a relative path: {cmd!r}"
        )
    args = spec.get("args", [])
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise ManifestError(f"{where} 'args' must be a list of strings")
    if "port" not in spec:
        raise ManifestError(f"{where} needs a 'port'")
    port = _int_in(where, "port", spec["port"], 1024, 65535)
    health = spec.get("health", "/health")
    if (
        not isinstance(health, str)
        or not health.startswith("/")
        or any(c in health for c in "?#")
        or any(c.isspace() for c in health)
        or not health.isascii()
        or not health.isprintable()
    ):
        raise ManifestError(
            f"{where} 'health' must be a path starting with '/', ascii, without ?, # or spaces"
        )
    timeout = _int_in(where, "start_timeout", spec.get("start_timeout", 60), 1, 1800)
    local_only = spec.get("local_only", False)
    if not isinstance(local_only, bool):
        raise ManifestError(f"{where} 'local_only' must be true or false")
    return ServerSpec(cmd, tuple(args), port, health, timeout, local_only)


_WEIGHTS_KEYS = ("hf", "roots", "files")
_HF_REPO = re.compile(r"[A-Za-z0-9][\w.-]*/[\w.-]+")
_ROOT_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_HEX40 = re.compile(r"[0-9a-f]{40}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
LOCK_NAME = "weights.lock.json"
MAX_WEIGHT_SIZE = 2**40


@dataclass(frozen=True)
class HfRepo:
    repo: str
    revision: str
    include: tuple[str, ...] = ()


@dataclass(frozen=True)
class Root:
    name: str
    env: str | None
    default: str


@dataclass(frozen=True)
class WeightFile:
    root: str
    path: str
    sha256: str
    size: int


@dataclass(frozen=True)
class LockEntry:
    kind: str  # "hf" or "file"
    repo_or_root: str
    revision: str | None
    path: str
    size: int
    sha256: str | None = None
    git_sha1: str | None = None


@dataclass(frozen=True)
class WeightsSpec:
    """[weights]: the model files a plugin's server needs, and the lock that lists every one with its hash."""

    hf: tuple[HfRepo, ...]
    roots: tuple[Root, ...]
    files: tuple[WeightFile, ...]
    lock: tuple[LockEntry, ...] = ()
    lock_digest: str = ""


def _weights_path(where: str, path) -> str:
    if (
        not isinstance(path, str)
        or not path
        or path.startswith("/")
        or "\\" in path
        or ".." in path.split("/")
        or "" in path.split("/")
        or "." in path.split("/")
        or "\0" in path
    ):
        raise ManifestError(f"{where} 'path' must be a relative path without '..' or backslashes: {path!r}")
    return path


def _hex(where: str, name: str, value, pattern: re.Pattern, digits: int) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ManifestError(f"{where} '{name}' must be {digits} lowercase hex characters")
    return value


def _weights_table(path: Path, table, env: list[str]) -> WeightsSpec:
    """[weights] without its lock; `env` is [capabilities].env."""
    where = f"{path}: [weights]"
    if not isinstance(table, dict):
        raise ManifestError(f"{where} must be a table")
    for key in table:
        if key not in _WEIGHTS_KEYS:
            raise ManifestError(f"{where} {key!r}: unknown key (known: {', '.join(_WEIGHTS_KEYS)})")
    hf, roots, files = [], [], []
    for key in ("hf", "files"):
        if not isinstance(table.get(key, []), list):
            raise ManifestError(f"{where} '{key}' must be a list")
    for i, item in enumerate(table.get("hf", [])):
        w = f"{where} hf[{i}]"
        if not isinstance(item, dict):
            raise ManifestError(f"{w} must be a table")
        for key in item:
            if key not in ("repo", "revision", "include"):
                raise ManifestError(f"{w} {key!r}: unknown key (known: repo, revision, include)")
        repo = item.get("repo")
        if not isinstance(repo, str) or not _HF_REPO.fullmatch(repo):
            raise ManifestError(f"{w} 'repo' must look like org/name: {repo!r}")
        revision = _hex(w, "revision", item.get("revision"), _HEX40, 40)
        include = item.get("include", [])
        if not isinstance(include, list) or not all(isinstance(p, str) and p for p in include):
            raise ManifestError(f"{w} 'include' must be a list of non-empty strings")
        for other in hf:
            if other.repo == repo:
                same = "repeats" if other.revision == revision else "declares two revisions of"
                raise ManifestError(f"{w} {same} {repo} (hf[{hf.index(other)}]); one revision per repo")
        hf.append(HfRepo(repo, revision, tuple(include)))
    raw_roots = table.get("roots", {})
    if not isinstance(raw_roots, dict):
        raise ManifestError(f"{where} 'roots' must be a table")
    for name, spec in raw_roots.items():
        w = f"{where} roots.{name}"
        if not _ROOT_NAME.fullmatch(name):
            raise ManifestError(f"{w}: root names are lowercase letters, digits, '_' and '-'")
        if not isinstance(spec, dict):
            raise ManifestError(f"{w} must be a table")
        for key in spec:
            if key not in ("env", "default"):
                raise ManifestError(f"{w} {key!r}: unknown key (known: env, default)")
        var = spec.get("env")
        if var is not None and (not isinstance(var, str) or not var.startswith("DOCK_") or var not in env):
            raise ManifestError(f"{w} 'env' must start with DOCK_ and be listed in [capabilities].env")
        default = spec.get("default")
        if not isinstance(default, str) or not default.startswith("~/.cache/") or ".." in default.split("/"):
            raise ManifestError(f"{w} 'default' must be a path under ~/.cache/")
        roots.append(Root(name, var, default))
    for i, item in enumerate(table.get("files", [])):
        w = f"{where} files[{i}]"
        if not isinstance(item, dict):
            raise ManifestError(f"{w} must be a table")
        for key in item:
            if key not in ("root", "path", "sha256", "size"):
                raise ManifestError(f"{w} {key!r}: unknown key (known: root, path, sha256, size)")
        root = item.get("root")
        if not isinstance(root, str) or root not in raw_roots:
            raise ManifestError(f"{w} 'root' must be a declared root: {root!r}")
        if "sha256" not in item:
            raise ManifestError(f"{w} needs a 'sha256'")
        sha = _hex(w, "sha256", item["sha256"], _HEX64, 64)
        size = _int_in(w, "size", item.get("size"), 0, MAX_WEIGHT_SIZE)
        rel = _weights_path(w, item.get("path"))
        if any(f.root == root and f.path == rel for f in files):
            raise ManifestError(f"{w} repeats {rel} (root {root!r})")
        files.append(WeightFile(root, rel, sha, size))
    return WeightsSpec(tuple(hf), tuple(roots), tuple(files))


def _lock_entry(where: str, raw) -> LockEntry:
    if not isinstance(raw, dict):
        raise ManifestError(f"{where} must be an object")
    kind = raw.get("kind")
    if kind not in ("hf", "file"):
        raise ManifestError(f"{where} 'kind' must be hf or file")
    owner = raw.get("repo" if kind == "hf" else "root")
    if not isinstance(owner, str) or not owner:
        raise ManifestError(f"{where} needs a '{'repo' if kind == 'hf' else 'root'}'")
    revision = _hex(where, "revision", raw.get("revision"), _HEX40, 40) if kind == "hf" else None
    size = _int_in(where, "size", raw.get("size"), 0, MAX_WEIGHT_SIZE)
    sha = raw.get("sha256")
    sha1 = raw.get("git_sha1")
    if (sha is None) == (sha1 is None) or (kind == "file" and sha is None):
        raise ManifestError(f"{where} needs exactly one of 'sha256' or 'git_sha1' (files: 'sha256')")
    if sha is not None:
        _hex(where, "sha256", sha, _HEX64, 64)
    if sha1 is not None:
        _hex(where, "git_sha1", sha1, _HEX40, 40)
    return LockEntry(kind, owner, revision, _weights_path(where, raw.get("path")), size, sha, sha1)


def _load_lock(path: Path, root: Path, spec: WeightsSpec) -> WeightsSpec:
    """Attach the entries of weights.lock.json, checked against what [weights] declares."""
    where = f"{path}: [weights] {LOCK_NAME}"
    lock_path = root / LOCK_NAME
    if not lock_path.is_file():
        if spec.hf:
            raise ManifestError(f"{where}: missing, [weights].hf needs it (python -m hostkit.weights lock)")
        entries = sorted(
            (LockEntry("file", f.root, None, f.path, f.size, f.sha256) for f in spec.files),
            key=lambda e: (e.repo_or_root, e.path),
        )
        plain = [
            {"kind": e.kind, "root": e.repo_or_root, "path": e.path, "size": e.size, "sha256": e.sha256}
            for e in entries
        ]
        canonical = json.dumps(plain, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        return WeightsSpec(spec.hf, spec.roots, spec.files, tuple(entries), digest)
    try:
        data = lock_path.read_bytes()
    except OSError as e:
        raise ManifestError(f"{where}: cannot read: {e}") from e
    return _parse_lock(where, data, spec)


def _parse_lock(where: str, data: bytes, spec: WeightsSpec) -> WeightsSpec:
    """The lock file's bytes checked against what [weights] declares."""
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise ManifestError(f"{where}: {e}") from e
    if not isinstance(doc, dict) or doc.get("version") != 1 or not isinstance(doc.get("entries"), list):
        raise ManifestError(f"{where} must be an object with version 1 and an 'entries' list")
    entries = [_lock_entry(f"{where} entries[{i}]", raw) for i, raw in enumerate(doc["entries"])]
    seen = set()
    declared = {(h.repo, h.revision) for h in spec.hf}
    for e in entries:
        key = (e.kind, e.repo_or_root, e.path)
        if key in seen:
            raise ManifestError(f"{where}: {e.path} is listed twice")
        seen.add(key)
        if e.kind == "hf" and (e.repo_or_root, e.revision) not in declared:
            raise ManifestError(f"{where}: {e.repo_or_root}@{e.revision} is not declared in [weights].hf")
    have = {(e.repo_or_root, e.path): e for e in entries if e.kind == "file"}
    if len(have) != sum(e.kind == "file" for e in entries) or {k for k in have} != {
        (f.root, f.path) for f in spec.files
    }:
        raise ManifestError(f"{where}: its file entries must be exactly the [weights].files entries")
    for f in spec.files:
        e = have[(f.root, f.path)]
        if (e.sha256, e.size) != (f.sha256, f.size):
            raise ManifestError(f"{where}: {f.path} differs from [weights].files")
    return WeightsSpec(spec.hf, spec.roots, spec.files, tuple(entries), hashlib.sha256(data).hexdigest())


def _weights_spec(path: Path, root: Path, table, env: list[str]) -> WeightsSpec:
    return _load_lock(path, root, _weights_table(path, table, env))


def _uses_servers(path: Path, own_id: str, ids) -> tuple[str, ...]:
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ManifestError(f"{path}: uses_servers must be a list of plugin ids")
    for i in ids:
        if not _PLUGIN_ID.fullmatch(i):
            raise ManifestError(f"{path}: uses_servers entry {i!r} is not a valid plugin id")
        if i == own_id:
            raise ManifestError(f"{path}: uses_servers must not list the plugin itself")
    if len(set(ids)) != len(ids):
        raise ManifestError(f"{path}: uses_servers lists a plugin id twice")
    return tuple(ids)


@dataclass
class Manifest:
    id: str
    version: str
    api_version: str
    description: str
    root: Path
    container: ContainerRun  # [run].container: how to run it in the container built from its Dockerfile
    commands: list[Command] = field(default_factory=list)
    permissions: list[str] = field(default_factory=list)
    env: list[str] = field(default_factory=list)  # host variables passed into the container, by name
    kit: str | None = None  # "plugkit": dock adds the kit to the plugin when it installs it
    server: ServerSpec | None = (
        None  # [server]: a host program dock starts (once approved) before a command runs
    )
    uses_servers: tuple[
        str, ...
    ] = ()  # ids of plugins whose granted servers dock starts before this one runs
    weights: WeightsSpec | None = None  # [weights] and its lock: model files a peer may copy over
    app: dict | None = None  # [app], the list screen of a client, checked and cleaned (see appspec)

    @classmethod
    def load(cls, root: Path, any_api: bool = False) -> Manifest:
        """any_api: skip the protocol check, to read an old install (to compare permissions, or to remove it)."""
        try:
            return cls._load(root, any_api)
        except (AttributeError, KeyError, RecursionError, TypeError, ValueError) as e:  # not UTF-8, wrong type, too deep
            raise ManifestError(f"{Path(root).resolve() / 'plugin.toml'} is not a valid manifest: {e}") from e

    @classmethod
    def _load(cls, root: Path, any_api: bool) -> Manifest:
        root = Path(root).resolve()
        path = root / "plugin.toml"
        if not path.is_file():
            raise ManifestError(f"no plugin.toml in {root}")
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as e:
            raise ManifestError(f"{path}: {e}") from e

        for key in ("id", "version", "api_version", "run"):
            if key not in data:
                raise ManifestError(f"{path}: missing '{key}'")
        if not any_api and str(data["api_version"]) != API_VERSION:
            raise ManifestError(
                f"{data['id']} needs protocol v{data['api_version']}, this dock speaks v{API_VERSION}"
            )
        if not isinstance(data["id"], str) or "." not in data["id"]:
            raise ManifestError(f"{path}: id must be namespaced, like 'vendor.name'")
        if not _PLUGIN_ID.fullmatch(data["id"]):
            raise ManifestError(
                f"{path}: id '{data['id']}' may only hold letters, digits, '.', '_' and '-', "
                "and must start with a letter or digit (it names folders in the store)"
            )

        kit = data.get("kit")
        if "kit" in data and kit != "plugkit":
            raise ManifestError(f'{path}: kit must be the string "plugkit"')

        run = data["run"]
        if not isinstance(run, dict):
            raise ManifestError(f"{path}: [run] must be a table")
        only = "dock runs plugins only in a container ([run].container)"
        if "wasm" in run:
            raise NotAContainerPlugin(
                f"{data['id']}: [run].wasm: WASM plugins are no longer supported; {only}"
            )
        for (
            key
        ) in run:  # before `container` is read: `any` next to `container` is refused, not quietly accepted
            if key != "container":
                raise NotAContainerPlugin(
                    f"{data['id']}: [run].{key}: native plugins are no longer supported; {only}"
                )
        if "container" not in run:
            raise NotAContainerPlugin(
                f"{data['id']}: [run].container is required: dock runs plugins only in a container"
            )

        caps = data.get("capabilities", {})
        if "provision" in data.get("lifecycle", {}):
            raise ManifestError(f"{data['id']}: [lifecycle].provision is no longer supported")
        for key in ("provides", "requires"):
            if key in caps:
                raise ManifestError(
                    f"{data['id']}: [capabilities].{key}: capabilities are no longer supported"
                )
        if not data.get("commands"):
            raise ManifestError(f"{path}: a plugin needs at least one command")

        env = _env_names(path, caps)
        if "http" in caps:
            raise ManifestError(
                f"{data['id']}: [capabilities].http: HTTP through dock is no longer supported"
            )

        declared = caps.get("permissions")  # checked below, after the commands
        reads_files = isinstance(declared, list) and "fs:read:in" in declared
        commands = []
        for c in data.get("commands", []):
            if not isinstance(c.get("name"), str) or not _COMMAND_NAME.fullmatch(c["name"]):
                raise ManifestError(  # repr: the name is not trusted to be printable
                    f"{path}: command name {c.get('name')!r} may only hold letters, digits, '.', '_' and '-', "
                    "and must start with a letter or digit"
                )
            if "requires_permission" in c:
                raise ManifestError(f"{data['id']}: {c['name']}: requires_permission is no longer supported")
            inputs = None
            if "inputs" in c:
                try:
                    inputs = specs_from_toml(c["name"], c["inputs"])
                except ValueError as e:
                    raise ManifestError(f"{path}: {e}") from e
            keywords = c.get("keywords", [])
            if not isinstance(keywords, list) or not all(isinstance(k, str) and k.strip() for k in keywords):
                raise ManifestError(f"{path}: {c['name']}: keywords must be a list of non-empty strings")
            ui = None
            if "ui" in c:
                try:
                    ui = ui_from_toml(c["name"], c["ui"], inputs, reads_files=reads_files)
                except ValueError as e:
                    raise ManifestError(f"{path}: {e}") from e
            commands.append(Command(c["name"], c.get("summary", ""), inputs, list(keywords), ui))

        app = None
        if "app" in data:
            try:
                app = app_from_toml(data["app"], commands)
            except ValueError as e:
                raise ManifestError(f"{path}: {e}") from e

        container = _container_run(path, root, run["container"])
        for part in ("id", "version"):  # they become the image tag dock/<id>:<version>
            if not _TAG_PART.fullmatch(str(data[part])):
                raise ManifestError(
                    f"{path}: {part} '{data[part]}' cannot be used with [run].container: "
                    "only letters, digits, '.', '_' and '-', not starting with '.' or '-'"
                )

        permissions = caps.get("permissions", [])
        if not isinstance(permissions, list) or not all(isinstance(p, str) for p in permissions):
            raise ManifestError(f"{path}: [capabilities].permissions must be a list of strings")
        if "network:listen" in permissions:
            raise ManifestError(f"{data['id']}: permission 'network:listen' is no longer supported")
        for p in permissions:
            if p not in KNOWN_PERMISSIONS:
                raise ManifestError(
                    f"{path}: unknown permission {p!r} (known: {', '.join(KNOWN_PERMISSIONS)})"
                )

        server = _server_spec(path, root, data["server"]) if "server" in data else None
        uses_servers = _uses_servers(path, data["id"], data.get("uses_servers", []))

        weights = _weights_spec(path, root, data["weights"], env) if "weights" in data else None

        return cls(
            app=app,
            id=data["id"],
            version=str(data["version"]),
            api_version=str(data["api_version"]),
            description=data.get("description", ""),
            root=root,
            container=container,
            commands=commands,
            permissions=list(permissions),
            env=env,
            kit=kit,
            server=server,
            uses_servers=uses_servers,
            weights=weights,
        )

    def command(self, name: str) -> Command | None:
        return next((c for c in self.commands if c.name == name), None)
