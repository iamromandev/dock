"""Which folders the user allowed `dock host` to build: {absolute folder: iso time} in <home>/host/consent.json."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from hostkit.approve import Approver
from hostkit.host.errors import HostError
from hostkit.mesh.identity import write_atomic


def _load(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def ensure(home: Path, folder, approver: Approver) -> None:
    """Return when the folder is allowed (asking the first time); raise HostError when it is not."""
    key = str(Path(folder).resolve())
    path = Path(home) / "host" / "consent.json"
    known = _load(path)
    if key in known:
        return
    answer = approver.host_build(key)
    if answer == "refused":
        raise HostError("the first build of a folder needs your consent: run it in a terminal, or pass --yes")
    if answer != "yes":
        raise HostError(f"building {key} declined")
    known[key] = datetime.now(UTC).isoformat(timespec="seconds")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    write_atomic(path, json.dumps(known, indent=2).encode(), 0o600)
