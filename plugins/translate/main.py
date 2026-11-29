"""translate plugin for dock: translates a text or subtitle file with a local Ollama model (stdlib only).
Subtitle cues keep their numbers and timings. JSON-RPC 2.0, one JSON object line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from dock_plugin import rpc
from translatecore.run import run

COMMANDS = {"translate": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "translate", "translating")
