"""mac plugin for dock: finds and removes caches on a Mac. This container only talks to the user; a helper on the host
(server/) does all file work, over HTTP with a token. JSON-RPC 2.0, one JSON object line on stdin/stdout. See
protocol/PROTOCOL.md."""

from commands.run import run
from plugkit import rpc

COMMANDS = {"mac": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "mac")
