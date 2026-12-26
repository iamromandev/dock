"""similar plugin for dock: finds photos that show nearly the same picture and writes them, group by group, to one HTML
page. JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"similar": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "similar", "working")
