"""llm plugin for dock: the only plugin that talks to Ollama (stdlib only). One chat call per invoke.
JSON-RPC 2.0, one JSON object line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from dock_plugin import rpc
from llmcore.run import run

COMMANDS = {"chat": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "llm", "thinking")
