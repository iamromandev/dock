"""llm plugin for dock: the only plugin that talks to Ollama (stdlib only). One chat call per invoke.
JSON-RPC 2.0, one JSON object line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"chat": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "llm", "thinking")
