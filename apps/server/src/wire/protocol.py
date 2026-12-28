"""Wire format v2: one JSON object per WebSocket text message, with a "type". See docs/SERVER_PROTOCOL.md."""

from __future__ import annotations

import json

VERSIONS = [2]
SERVER_VERSION = "0.1.0"

CLIENT_TYPES = {"hello", "list", "run", "answer", "cancel", "install", "approve", "remove"}
CODES = (
    "auth",
    "version",
    "unknown_plugin",
    "bad_inputs",
    "busy",
    "capacity",
    "bad_message",
    "not_allowed",
    "stale",
    "in_use",
    "change_failed",
    "internal",
)


class ProtocolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def parse(text) -> dict:
    """A client message as a dict with a known "type"; ProtocolError(bad_message) otherwise."""
    try:
        msg = json.loads(text)
    except (ValueError, TypeError):
        raise ProtocolError("bad_message", "not valid JSON") from None
    if not isinstance(msg, dict):
        raise ProtocolError("bad_message", "a message must be a JSON object")
    kind = msg.get("type")
    if kind not in CLIENT_TYPES:
        raise ProtocolError("bad_message", f"unknown message type {kind!r}")
    return msg


def welcome(pick_files: bool = False, allow_install: bool = False) -> dict:
    msg = {"type": "welcome", "version": VERSIONS[-1], "server": SERVER_VERSION}
    if pick_files:
        msg["pick_files"] = True
    if allow_install:
        msg["allow_install"] = True
    return msg


def plugins(
    id, items: list[dict], available: list[dict] | None = None, installed: list[str] | None = None
) -> dict:
    msg = {"type": "plugins", "id": id, "plugins": items}
    if available is not None:
        msg["available"] = available
    if installed is not None:
        msg["installed"] = installed
    return msg


def ui(run: str, method: str, params: dict) -> dict:
    return {"type": "ui", "run": run, "method": method, "params": params}


def ask(run: str, ask_id: str, method: str, params: dict) -> dict:
    return {"type": "ask", "run": run, "ask": ask_id, "method": method, "params": params}


def done(run: str, code: int, error: str | None = None, files=(), more: bool = False) -> dict:
    msg = {"type": "done", "run": run, "code": code}
    if error is not None:
        msg["error"] = error
    if files:
        msg["files"] = list(files)
    if more:
        msg["more"] = True
    return msg


def changed(id: str, plugin: str, version: str | None = None) -> dict:
    msg = {"type": "changed", "id": id, "plugin": plugin}
    if version is not None:
        msg["version"] = version
    return msg


def error(code: str, message: str, id=None) -> dict:
    msg = {"type": "error", "code": code, "message": message}
    if id is not None:
        msg = {"type": "error", "id": id, "code": code, "message": message}
    return msg
