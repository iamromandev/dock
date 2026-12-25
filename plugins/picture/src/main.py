"""picture plugin for dock: converts, resizes, compresses and cleans up still images; the originals are never changed.
JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"picture": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "picture", "working")
