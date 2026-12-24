"""Rules a JSON Schema cannot express, checked on messages that already passed their schema."""

import json
from unittest import mock

import pytest

from conformance.rules import Areas, check_form, check_pick
from conformance.session import PluginSession


def _form(*fields):
    return {"fields": list(fields)}


def _text(name):
    return {"name": name, "label": "L", "type": "text"}


def _note(kind, id_):
    return {"jsonrpc": "2.0", "method": kind, "params": {"id": id_}}


def _feed(areas, msgs):
    return [e for m in msgs if (e := areas.see(m))]


def test_form_and_area_rules_hold():
    # Bug caught (form): duplicate names pass (or "A" and "a" are wrongly treated as the same name), or a choice
    # default outside the choices is accepted.
    # Bug caught (areas): the 32-area limit is not enforced or is off by one, clear lowers the count so a plugin
    # cycling areas slips past the limit, ids are counted across kinds (16 bars plus 16 panels fail), or reset leaks
    # between invokes.
    assert check_form(_form(_text("x"), _text("x"))) == ["form field name 'x' repeated"]
    assert check_form(_form(_text("x"), _text("X"))) == []
    bad = {"name": "c", "label": "C", "type": "choice", "choices": ["a", "b"], "default": "z"}
    assert check_form(_form(bad)) == ["choice field 'c': default 'z' not in choices"]
    assert check_form(_form({**bad, "default": "a"})) == []
    areas = Areas()
    assert _feed(areas, [_note("bar", f"b{i}") for i in range(32)]) == []
    assert "32" in str(areas.see(_note("bar", "b32")))
    areas.see({"jsonrpc": "2.0", "method": "clear", "params": {"kind": "bar", "id": "b0"}})
    assert "32" in str(areas.see(_note("bar", "b0")))  # reopening a cleared id creates a new area, so it is the 33rd
    areas = Areas()
    msgs = [_note(k, f"i{i}") for i in range(16) for k in ("bar", "panel")]
    assert _feed(areas, msgs) == []
    assert areas.see(_note("table", "i0")) is not None
    areas.reset()
    assert areas.see(_note("table", "i0")) is None


def test_pick_rules_hold_and_the_session_applies_them():
    # Bug caught: two rows under one key or a row short of a cell passes, or the checker never calls the rule.
    rows = [{"key": "1", "cells": ["a", "b"]}, {"key": "1", "cells": ["a"]}]
    params = {"columns": ["x", "y"], "rows": rows}
    assert check_pick(params) == ["pick row key '1' repeated", "pick row '1': 1 cells for 2 columns"]
    assert check_pick({**params, "rows": rows[:1]}) == []
    odd = [{"key": "a\nb", "cells": ["a", "b"]}, {"key": "2", "cells": ["a", "b"], "size": 5.0}]
    assert check_pick({**params, "rows": odd}) == [
        "pick row key 'a\\nb' has a character the host does not show", "pick row '2': size 5.0 is not a whole number"]
    session = mock.Mock(step="invoke", fail=lambda step, reason, line: AssertionError(reason))
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "pick", "params": params})
    with pytest.raises(AssertionError, match="repeated"):
        PluginSession._parse(session, line)
