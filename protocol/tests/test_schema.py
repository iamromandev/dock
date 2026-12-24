"""AC1: every message has a schema, a valid fixture, and the invalid fixtures are rejected. No container runtime."""

import json
from pathlib import Path

import pytest

from conformance.schema import MESSAGES, validate

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def _names(kind: str) -> list[str]:
    return [d.name for d in sorted((FIXTURES / kind).iterdir()) if any(d.glob("*.json"))]


def _fixtures(kind: str, name: str) -> list[tuple[str, object]]:
    return [(f.name, json.loads(f.read_text())) for f in sorted((FIXTURES / kind / name).glob("*.json"))]


def test_every_message_has_a_valid_fixture():
    # Bug caught: a schema added without a fixture, so nothing proves it accepts a real message.
    assert set(_names("valid")) == set(MESSAGES)


@pytest.mark.parametrize("name", _names("valid"))
def test_valid_fixtures_pass(name):
    # Bug caught: a schema too strict for a message the protocol allows.
    for file, msg in _fixtures("valid", name):
        assert validate(msg, expect=name) == [], file


@pytest.mark.parametrize("name", _names("invalid"))
def test_invalid_fixtures_fail_with_a_path(name):
    # Bug caught: a schema too loose (missing required field, limit not enforced); errors must name a json path.
    for file, msg in _fixtures("invalid", name):
        errors = validate(msg, expect=name)
        assert errors, file
        assert all(e.startswith("$") and ": " in e for e in errors), file


def test_validate_infers_notification_from_method():
    # Bug caught: dispatch by method broken, so an incoming bar is checked against nothing.
    bad = {"jsonrpc": "2.0", "method": "bar", "params": {"percent": 5}}
    assert any("id" in e for e in validate(bad))


@pytest.mark.parametrize("method", ["initialize", "invoke", "shutdown", "cancel", "bogus"])
def test_host_only_method_from_plugin_is_rejected(method):
    # Bug caught: a plugin sending a host-to-plugin method passes because every schema is looked up by method.
    errors = validate({"jsonrpc": "2.0", "method": method, "params": {}})
    assert any("unexpected method from plugin" in e for e in errors)


@pytest.mark.parametrize("name", ["prompt_user_result", "form_result", "pick_result"])
def test_eof_reply_passes_both_result_schemas(name):
    # Bug caught: a reply schema that forgets {eof: true}, so the checker's own reply to a prompt is rejected.
    assert validate({"jsonrpc": "2.0", "id": 1, "result": {"eof": True}}, expect=name) == []
