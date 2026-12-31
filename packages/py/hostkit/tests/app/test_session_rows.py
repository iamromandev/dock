"""`rows` in a run of a host whose UI does not draw them: silent, also in the plugin's log. No runtime needed."""

import io
from unittest import mock

import pytest

from hostkit import process
from hostkit.lifecycle import Session
from hostkit.store import Store

ROWS = {"id": "t", "columns": ["a"], "rows": [["x"]]}


class PlainUI:
    def __init__(self, handlers: dict):
        self._handlers = handlers
        self.warnings: list[str] = []

    def handlers(self) -> dict:
        return self._handlers

    def warn(self, message: str) -> None:
        self.warnings.append(message)

    def begin(self) -> None:
        pass

    def end(self) -> None:
        pass


class SendsRows:
    """A running plugin that sends `rows` while it is invoked; the message takes PluginProcess's own way in."""

    def __init__(self):
        self.handlers: dict = {}
        self._log = io.StringIO()

    def alive(self) -> bool:
        return True

    def send_request(self, method, params) -> int:
        return 1

    def wait_for(self, invoke_id, method, timeout=None) -> dict:
        process.PluginProcess._handle_incoming(self, {"method": "rows", "params": ROWS})
        return {"exit_code": 0}


# AC6, R7. Bug caught: every run in a terminal, a flow or a mesh job logs "[unknown notification] rows"; or the
# default replaces the handler of a UI that draws rows.
@pytest.mark.parametrize("draws", [False, True], ids=["no handler", "own handler"])
def test_rows_reach_a_handler_or_are_dropped_without_a_line(tmp_path, draws):
    got: list[dict] = []
    ui = PlainUI({"rows": got.append} if draws else {})
    session = Session(Store(tmp_path), lambda _plugin: ui)
    plugin = SendsRows()
    session.commands["p"] = plugin
    manifest = mock.Mock(id="p", permissions=[], uses_servers=(), server=None)
    assert session.invoke_inputs(manifest, "go", {}) == {"exit_code": 0}
    assert plugin._log.getvalue() == ""
    assert got == ([ROWS] if draws else [])
    assert ui.warnings == []
