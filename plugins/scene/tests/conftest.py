"""A fake ctx whose llm.chat answers come from a script, and a plain call object."""

import json
import threading

import pytest

from plugkit import cancel
from plugkit.rpc import Context


class FakeCtx(Context):
    """ctx.ask answers llm.chat from `script`: each item is a str (the content), a dict (sent as JSON) or a
    callable run for its answer. `requests` records the params of each call."""

    def __init__(self, script, cwd="/nonexistent", in_dir=None):
        super().__init__(cwd=cwd, in_dir=in_dir, work=None, call=cancel.Call())
        self.script = list(script)
        self.requests = []

    def ask(self, method, params=None):
        assert method == "llm.chat"
        self.requests.append(params)
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if callable(item):
            item = item()
        if isinstance(item, dict):
            item = json.dumps(item)
        return {"content": item, "done_reason": "stop"}


@pytest.fixture
def fake():
    return FakeCtx


@pytest.fixture(autouse=True)
def reset_cancel():
    cancel.cancelled.clear()
    yield
    cancel.cancelled.clear()


@pytest.fixture
def blocker():
    """A script item that blocks until the test ends."""
    gate = threading.Event()
    yield lambda: (gate.wait(5), "{}")[1]
    gate.set()
