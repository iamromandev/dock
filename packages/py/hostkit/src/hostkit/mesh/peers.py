"""The paired machines, in <home>/mesh/peers.json (0600, written atomically, one writer at a time)."""

from __future__ import annotations

import builtins
import dataclasses
import json
import time
from dataclasses import dataclass

from hostkit import uimsg
from hostkit.mesh import identity
from hostkit.mesh.wire import MAX_NAME, MeshError


@dataclass
class Peer:
    name: str
    fingerprint: str
    address: str
    port: int
    proto: int
    added: float = dataclasses.field(default_factory=time.time)
    cert_pem: str = (
        ""  # the peer's cert, so the gateway can accept its client cert; the pin is still the fingerprint
    )


_FIELDS = {f.name for f in dataclasses.fields(Peer)}


def check_name(name: object) -> str:
    if (
        not isinstance(name, str)
        or not name
        or len(name) > MAX_NAME
        or not name.isprintable()
        or name != name.strip()
    ):
        shown = uimsg.sanitize(str(name))[: MAX_NAME + 1]  # what a remote machine sent is not trusted text
        raise MeshError(f"'{shown}' is not a usable machine name (1-{MAX_NAME} printable characters)")
    return name


class Peers:
    def __init__(self, store):
        self.dir = identity.mesh_dir(store)
        self.path = self.dir / "peers.json"

    def _load(self) -> builtins.list[Peer]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [Peer(**{k: v for k, v in p.items() if k in _FIELDS}) for p in data["peers"]]
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            raise MeshError(f"{self.path} is damaged ({type(e).__name__}); fix or delete it") from e

    def _save(self, peers: builtins.list[Peer]) -> None:
        raw = json.dumps({"peers": [dataclasses.asdict(p) for p in peers]}, indent=2)
        identity.write_atomic(self.path, raw.encode("utf-8"), 0o600)

    def list(self) -> builtins.list[Peer]:
        return self._load()

    def get(self, name: str) -> Peer | None:
        return next((p for p in self._load() if p.name == name), None)

    def by_fingerprint(self, fp: str) -> Peer | None:
        return next((p for p in self._load() if p.fingerprint == fp), None)

    def add(self, peer: Peer) -> None:
        check_name(peer.name)
        with identity.locked(self.dir):
            peers = self._load()
            if any(p.name == peer.name for p in peers):
                raise MeshError(f"a peer called '{peer.name}' already exists")
            if any(p.fingerprint == peer.fingerprint for p in peers):
                raise MeshError(
                    f"this machine is already paired (as '{next(p.name for p in peers if p.fingerprint == peer.fingerprint)}')"
                )
            self._save([*peers, peer])

    def remove(self, name: str) -> Peer | None:
        with identity.locked(self.dir):
            peers = self._load()
            gone = next((p for p in peers if p.name == name), None)
            if gone is not None:
                self._save([p for p in peers if p is not gone])
            return gone
