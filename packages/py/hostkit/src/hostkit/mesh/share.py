"""What this machine shares with its paired peers besides servers: `dock mesh share weights|jobs on|off`.

Stored in <home>/mesh/share.json (0600, written atomically) as {"weights": true|false, "jobs": true|false}; an
absent file or key means off. It is read again on every request, so turning a setting off takes effect without
restarting the gateway."""

from __future__ import annotations

import json
from pathlib import Path

from hostkit.mesh import identity as ident
from hostkit.mesh.wire import MeshError

KEYS = ("weights", "jobs")


class ShareSettings:
    def __init__(self, store):
        self.path: Path = Path(store.home) / "mesh" / "share.json"
        self._store = store

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            raise MeshError(f"{self.path} is damaged ({type(e).__name__}); fix or delete it") from e
        if not isinstance(data, dict) or not all(isinstance(data.get(k, False), bool) for k in KEYS):
            raise MeshError(f"{self.path} is damaged (unexpected content); fix or delete it")
        return data

    def _set(self, key: str, on: bool) -> None:
        ident.mesh_dir(self._store)
        try:
            data = {k: v for k, v in self._read().items() if k in KEYS}
        except MeshError:  # a damaged file is replaced by setting something
            data = {}
        data[key] = bool(on)
        ident.write_atomic(self.path, json.dumps(data).encode("utf-8"), 0o600)

    def weights(self) -> bool:
        return self._read().get("weights", False)

    def set_weights(self, on: bool) -> None:
        self._set("weights", on)

    def jobs(self) -> bool:
        return self._read().get("jobs", False)

    def set_jobs(self, on: bool) -> None:
        self._set("jobs", on)
