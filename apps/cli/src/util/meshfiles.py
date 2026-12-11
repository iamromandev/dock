"""Read-only readers of the mesh files, shared by status and doctor: Peers() and Sent() would chmod <home>/mesh."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

from hostkit.mesh.peers import Peer
from hostkit.mesh.wire import MeshError


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except OSError as e:
        raise MeshError(f"can't read {path}: {e.strerror or e}") from e
    except ValueError:
        raise MeshError(f"{path} is damaged; fix or delete it") from None


def read_peers(path: Path) -> list[Peer]:
    """peers.json read as it is: Peers() would chmod <home>/mesh."""
    data = read_json(path)
    if data is None:
        return []
    names = {f.name for f in dataclasses.fields(Peer)}
    try:
        peers = [Peer(**{k: v for k, v in p.items() if k in names}) for p in data["peers"]]
    except KeyError, TypeError, AttributeError:
        raise MeshError(f"{path} is damaged; fix or delete it") from None
    if not all(_usable(p) for p in peers):  # an empty fingerprint would make a probe pin nothing
        raise MeshError(f"{path} is damaged; fix or delete it")
    return peers


def _usable(p: Peer) -> bool:
    def text(v) -> bool:
        return isinstance(v, str) and bool(v)

    return (
        text(p.name)
        and text(p.fingerprint)
        and text(p.address)
        and type(p.port) is int
        and 1 <= p.port <= 65535
        and type(p.proto) is int
    )
