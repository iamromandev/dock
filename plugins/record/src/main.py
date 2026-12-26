"""record plugin for dock: records the Mac's microphone. This container asks the questions, shows the clock and saves the
file; a helper on the host (server/) records, over HTTP with a token. JSON-RPC 2.0, one JSON object line on stdin/stdout.
See protocol/PROTOCOL.md."""

from commands.run import run
from plugkit import rpc

COMMANDS = {"record": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "record")
