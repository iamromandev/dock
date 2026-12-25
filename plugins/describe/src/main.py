"""describe plugin for dock: has a local vision model describe images, into one Markdown file that find can search.
JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"describe": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "describe", "working")
