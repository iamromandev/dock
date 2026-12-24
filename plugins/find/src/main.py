"""find plugin for dock: shows the passages of the documents in a folder that match a query, and where each one is
(stdlib only, no model). JSON-RPC 2.0, one JSON object line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"find": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "find", "searching")
