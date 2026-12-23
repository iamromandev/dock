"""`[server] local_only`: the words said about such a plugin, and the mark a paired machine's job carries.

`JobRunner` puts `PEER_JOB_ENV` in the environment of every job's child process, and the child's session refuses a
`local_only` plugin when it is set. The job's own check comes first and is only for a clear answer: a plugin can change
between that check and the moment a flow reaches the step that runs it."""

from __future__ import annotations

import os

PEER_JOB_ENV = "DOCK_PEER_JOB"


def in_peer_job() -> bool:
    """Whether this process runs a job a paired machine sent."""
    return bool(os.environ.get(PEER_JOB_ENV))


def is_local_only(manifest) -> bool:
    return manifest.server is not None and manifest.server.local_only


def not_for_peers(plugin_id: str, used_by: str | None = None) -> str:
    """Why a paired machine's job may not run `plugin_id`, or `used_by`, which uses its server."""
    if used_by is not None:
        return f"plugin {used_by} uses {plugin_id}, which only runs on its own machine"
    return f"plugin {plugin_id} only runs on its own machine"


def stays_here(name: str) -> str:
    """Why the server called `name` may not be shared or routed."""
    return f"'{name}' only works on this machine (its plugin sets local_only)"
