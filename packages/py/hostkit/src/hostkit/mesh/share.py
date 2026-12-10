"""What this machine shares with its paired peers besides servers: `dock mesh share weights on|off`.

Stored in <home>/mesh/share.json (0600, written atomically) as {"weights": true|false}; absent means off. It is read
again on every request, so turning it off takes effect without restarting the gateway."""

from __future__ import annotations

import json
from pathlib import Path

from hostkit.mesh import identity as ident
from hostkit.mesh.wire import MeshError


class ShareSettings:
    def __init__(self, store):
        self.path: Path = Path(store.home) / "mesh" / "share.json"
        self._store = store

    def weights(self) -> bool:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return False
        except (OSError, ValueError) as e:
            raise MeshError(f"{self.path} is damaged ({type(e).__name__}); fix or delete it") from e
        if not isinstance(data, dict) or not isinstance(data.get("weights", False), bool):
            raise MeshError(f"{self.path} is damaged (unexpected content); fix or delete it")
        return data.get("weights", False)

    def set_weights(self, on: bool) -> None:
        ident.mesh_dir(self._store)
        ident.write_atomic(self.path, json.dumps({"weights": bool(on)}).encode("utf-8"), 0o600)
