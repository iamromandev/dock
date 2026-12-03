"""scene plugin for dock: turns a story into a checked JSON scene file with a local Ollama model (stdlib only).
The code splits the story into sentences and keeps the narration; the model only groups them and describes them.
JSON-RPC 2.0, one JSON object line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"scene": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "scene", "splitting into scenes")
