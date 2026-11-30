"""image plugin for dock: makes a PNG from a prompt with the host image server (stdlib only).
JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"image": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "image", "generating")
