"""story plugin for dock: writes a text story with a local Ollama model into a Markdown file (stdlib only).
JSON-RPC 2.0, one JSON object line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"write": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "story", "writing")
