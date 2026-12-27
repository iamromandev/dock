"""The changes of the installed plugins that a client may ask for: install (or update), approve and remove."""

from __future__ import annotations

import logging

from hostkit import manage
from hostkit.manifest import ManifestError
from hostkit.uimsg import sanitize

from src.client.hide import hide
from src.wire import protocol
from src.wire.protocol import ProtocolError

log = logging.getLogger("dock.server")

KINDS = ("install", "approve", "remove")
OFF = "installing is off; start the server with --allow-install"
FAILED = "the server failed to make this change"


def check(msg: dict) -> None:
    """ProtocolError unless the message has the fields of its type, each of the right type."""
    kind = msg["type"]
    if not isinstance(msg.get("plugin"), str):
        raise ProtocolError("bad_message", f"{kind} needs a string plugin")
    if kind == "install":
        grants = msg.get("grants")
        if not isinstance(msg.get("version"), str):
            raise ProtocolError("bad_message", "install needs a string version")
        if not isinstance(grants, list) or not all(isinstance(g, str) for g in grants):
            raise ProtocolError("bad_message", "install needs grants, a list of strings")
    if kind == "approve" or (kind == "install" and "program" in msg):
        program = msg.get("program")
        if (
            not isinstance(program, dict)
            or not isinstance(program.get("command"), str)
            or type(program.get("port")) is not int  # not isinstance: true is an int
        ):
            raise ProtocolError("bad_message", "program must be an object with a string command and an int port")


def carry_out(msg: dict, cfg, store) -> dict:
    """Make the change that a checked message asks for; the `changed` or `error` message to answer. Never raises."""
    kind, req, plugin = msg["type"], msg["id"], msg["plugin"]
    try:
        manifest, done = _change(msg, store)
    except Exception as e:
        code, reason = _reason(e, cfg, store)
        if code == "internal":
            log.exception("%s of %s failed", kind, sanitize(plugin))
        else:
            log.warning("%s of %s was refused: %s", kind, sanitize(plugin), sanitize(str(e)))
        return protocol.error(code, reason, id=req)
    try:
        log.info("%s; grants: %s; own program: %s", done, *_given(manifest, store))
    except Exception:  # the change is made: the client must not hear of a failure
        log.exception("%s, but its grants could not be read", done)
    return protocol.changed(req, plugin, manifest.version)


def _change(msg: dict, store) -> tuple[manage.Manifest, str]:
    """Make the change; the installed manifest and what was done, for the log."""
    plugin = msg["plugin"]
    program = manage.Program(msg["program"]["command"], msg["program"]["port"]) if "program" in msg else None
    if msg["type"] == "approve":
        assert program is not None  # see check
        manifest = manage.approve(store, plugin, program)
        return manifest, f"approved the own program of {plugin} {manifest.version}"
    if msg["type"] == "install":
        old, manifest = manage.install(
            store, plugin, msg["version"], msg["grants"], program, lambda text: log.warning("%s", text)
        )
        if old is None:
            return manifest, f"installed {plugin} {manifest.version}"
        return manifest, f"updated {plugin} {sanitize(old)} to {manifest.version}"
    raise ManifestError("removing is not supported yet; use dock plugin remove in a terminal")


def _given(manifest: manage.Manifest, store) -> tuple[str, str]:
    grants = ", ".join(manage.asks(manifest, None, store)) or "none"
    if manifest.server is None:
        return grants, "none"
    return grants, "approved" if store.server_granted(manifest) else "not approved"


def _reason(e: Exception, cfg, store) -> tuple[str, str]:
    """The error code and the text for the client, without a host folder."""
    if isinstance(e, manage.Unknown):
        code = "unknown_plugin"
    elif isinstance(e, manage.Stale):
        code = "stale"
    elif isinstance(e, ManifestError):
        code = "change_failed"
    elif isinstance(e, OSError):  # shutil.Error too, whose text is a list of paths
        return "change_failed", e.strerror or "could not be copied"
    else:
        return "internal", FAILED
    try:
        return code, sanitize(hide(str(e), cfg, store))
    except Exception:  # the folders to hide could not be found out
        log.exception("a reason could not be cleaned")
        return code, FAILED
