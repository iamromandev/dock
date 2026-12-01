"""radio plugin for dock: searches internet radio stations and plays them through a local player server on the host
(stdlib only). JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"radio": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "radio", "radio")
