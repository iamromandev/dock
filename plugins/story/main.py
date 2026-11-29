"""story plugin for dock: streams a text story from a local Ollama model into a Markdown file (stdlib only).
JSON-RPC 2.0, one JSON object line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from dock_plugin import rpc
from storycore.run import run

COMMANDS = {"write": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "story", "writing")
