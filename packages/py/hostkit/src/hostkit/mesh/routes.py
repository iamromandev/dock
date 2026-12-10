"""Which paired machine runs which server, and which plugins may use it: <home>/mesh/routes.json (0600, atomic).

  {"routes": {"<server>": {"peer": "<name>", "fp": "<fingerprint>"}},
   "consents": {"<plugin id>": [{"peer": "<name>", "server": "<server>", "fp": "<fingerprint>"}, ...]}}

A server name is a plugin's short name or `llm`; it has at most one route (one peer). A consent is the user's yes to
one plugin using one server on one peer; it is asked the first time and kept here. Both record the fingerprint of the
peer they were made for: a peer paired again under the same name is another machine, so they no longer count.
Forgetting a peer drops both.
"""

from __future__ import annotations

import builtins
import json
from pathlib import Path
from typing import Literal

from hostkit.mesh import identity
from hostkit.mesh.wire import MeshError

_KEYS = ("peer", "server", "fp")
LLM = "llm"  # the built-in llm's route name: no plugin is shared (or routed) under it


def server_name(plugin_id: str) -> str | None:
    """The name a plugin's server is shared and routed by: the last part of its id; None for `llm`, which is the
    built-in's (a plugin id ending in .llm would collide with it)."""
    short = plugin_id.rsplit(".", 1)[-1]
    return None if short == LLM else short


def _strs(d: object, keys: tuple[str, ...]) -> bool:
    return isinstance(d, dict) and all(isinstance(d.get(k), str) for k in keys)


class Routes:
    def __init__(self, store):
        self.store = store
        self.path = Path(store.home) / "mesh" / "routes.json"  # reading makes no folder: every run looks here

    def _load(self) -> tuple[dict[str, dict[str, str]], dict[str, builtins.list[dict[str, str]]]]:
        if not self.path.exists():
            return {}, {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            routes, consents = data["routes"], data["consents"]
            if not (isinstance(routes, dict) and all(_strs(v, ("peer", "fp")) for v in routes.values())):
                raise TypeError("routes")
            if not (
                isinstance(consents, dict)
                and all(isinstance(v, list) and all(_strs(c, _KEYS) for c in v) for v in consents.values())
            ):
                raise TypeError("consents")
            return routes, consents
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise MeshError(
                f"{self.path} is damaged ({type(e).__name__}): repair it, or delete it and set the routes "
                "again with 'dock mesh use'"
            ) from e

    def _save(self, routes: dict, consents: dict) -> None:
        raw = json.dumps({"routes": routes, "consents": consents}, indent=2)
        identity.write_atomic(self.path, raw.encode("utf-8"), 0o600)

    def all(self) -> dict[str, str]:
        return {s: r["peer"] for s, r in self._load()[0].items()}

    def get(self, server: str) -> str | None:
        route = self._load()[0].get(server)
        return route["peer"] if route else None

    def fingerprint(self, server: str) -> str | None:
        """The fingerprint of the peer the route was set for."""
        route = self._load()[0].get(server)
        return route["fp"] if route else None

    def set(self, server: str, peer: str, fp: str) -> None:
        with identity.locked(identity.mesh_dir(self.store)):
            routes, consents = self._load()
            routes[server] = {"peer": peer, "fp": fp}
            auto = AutoRoutes(self.store)
            servers = auto._load()
            self._save(routes, consents)
            if server in servers:  # a server has one kind of route
                auto._save([s for s in servers if s != server])

    def unset(self, server: str) -> str | None:
        """Remove the route; the peer it pointed to, or None when there was none."""
        with identity.locked(identity.mesh_dir(self.store)):
            routes, consents = self._load()
            route = routes.pop(server, None)
            if route is not None:
                self._save(routes, consents)
            return route["peer"] if route else None

    def consented(self, plugin_id: str, peer: str, server: str, fp: str) -> bool:
        return {"peer": peer, "server": server, "fp": fp} in self._load()[1].get(plugin_id, [])

    def allow(self, plugin_id: str, peer: str, server: str, fp: str) -> None:
        entry = {"peer": peer, "server": server, "fp": fp}
        with identity.locked(identity.mesh_dir(self.store)):
            routes, consents = self._load()
            if entry not in consents.setdefault(plugin_id, []):
                consents[plugin_id].append(entry)
            self._save(routes, consents)

    def forget_peer(self, peer: str) -> builtins.list[str]:
        """Drop the routes to `peer` and every plugin's consent for it; the server names that were routed there."""
        with identity.locked(identity.mesh_dir(self.store)):
            routes, consents = self._load()
            gone = sorted(s for s, r in routes.items() if r["peer"] == peer)
            kept = {pid: [c for c in entries if c["peer"] != peer] for pid, entries in consents.items()}
            kept = {pid: entries for pid, entries in kept.items() if entries}
            if gone or kept != consents:
                self._save({s: r for s, r in routes.items() if r["peer"] != peer}, kept)
            return gone


class AutoRoutes:
    """Servers that run on whichever paired peer is best at the time: <home>/mesh/auto.json = {"servers": [...]}.
    A file of its own: an older dock's strict routes.json check never sees a shape it does not know."""

    def __init__(self, store):
        self.store = store
        self.path = Path(store.home) / "mesh" / "auto.json"

    def _load(self) -> builtins.list[str]:
        if not self.path.exists():
            return []
        try:
            servers = json.loads(self.path.read_text(encoding="utf-8"))["servers"]
            if not (isinstance(servers, list) and all(isinstance(s, str) for s in servers)):
                raise TypeError("servers")
            return servers
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise MeshError(
                f"{self.path} is damaged ({type(e).__name__}): repair it, or delete it and set the routes "
                "again with 'dock mesh use'"
            ) from e

    def _save(self, servers: builtins.list[str]) -> None:
        identity.write_atomic(self.path, json.dumps({"servers": servers}, indent=2).encode("utf-8"), 0o600)

    def all(self) -> builtins.list[str]:
        return sorted(self._load())

    def has(self, server: str) -> bool:
        return server in self._load()

    def set(self, server: str) -> None:
        """Route `server` automatically (replacing its fixed route, if any)."""
        with identity.locked(identity.mesh_dir(self.store)):
            servers = self._load()
            routes = Routes(self.store)
            fixed, consents = (
                routes._load()
            )  # both files read before either is written: a damaged one changes nothing
            if (
                server not in servers
            ):  # the new route first: a crash between the writes leaves both, and fixed wins
                self._save([*servers, server])
            if fixed.pop(server, None) is not None:
                routes._save(fixed, consents)

    def unset(self, server: str) -> bool:
        with identity.locked(identity.mesh_dir(self.store)):
            servers = self._load()
            if server not in servers:
                return False
            self._save([s for s in servers if s != server])
            return True


def routed(store, server: str) -> Literal["fixed", "auto"] | None:
    """How `server` is routed to a paired machine, or None when it runs here."""
    if Routes(store).get(server) is not None:
        return "fixed"
    return "auto" if AutoRoutes(store).has(server) else None
