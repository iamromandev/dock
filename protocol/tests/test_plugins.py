"""Every plugin in plugins/ passes the lifecycle check in its own container."""

from pathlib import Path

from conformance import checks
from conformance.runtime import require_runtime
from conformance.session import PluginSession

PLUGINS = Path(__file__).resolve().parent.parent.parent / "plugins"
DIRS = sorted(p.parent for p in PLUGINS.glob("*/plugin.toml"))


def test_expected_plugins_are_discovered():
    # Bug caught: a wrong PLUGINS path makes the glob empty, so the parametrized lifecycle test silently runs nothing.
    assert {"brain", "describe", "dm", "extract", "find", "image", "llm", "narrate", "picture", "record", "similar", "story", "summarize", "transcribe", "translate"} <= {p.name for p in DIRS}


def test_every_plugin_passes_lifecycle(subtests):
    # Bug caught: a plugin that breaks initialize, unknown-command errors, idle cancel or shutdown.
    for plugin_dir in DIRS:
        with subtests.test(plugin=plugin_dir.name), PluginSession(plugin_dir, require_runtime()) as s:
            checks.run_lifecycle(s)


def test_a_callers_llm_chat_through_dev_dock_llm_answers_its_error():
    # Bug caught: plugins/llm answers a failed chat without the error log the host turns into the caller's error,
    # or an llm.chat request from a plugin is refused by the checker.
    rt = require_runtime()
    caller = Path(__file__).resolve().parent / "fixtures" / "llmcaller"
    with PluginSession(PLUGINS / "llm", rt) as llm, PluginSession(caller, rt) as s:
        checks.initialize(llm)
        s.llm = checks.llm_chat_through(llm)  # no network in the checker's containers: Ollama can't be reached
        checks.initialize(s)
        reply = checks.run_invoke(s, caller / "conformance.json")["result"]["outputs"]["reply"]
        assert reply["error"]["code"] == -32000
        assert "DOCK_LLM_URL" in reply["error"]["message"]
        assert "Hello" not in reply["error"]["message"] and "Be brief." not in reply["error"]["message"]
        checks.shutdown(s)
        checks.shutdown(llm)
