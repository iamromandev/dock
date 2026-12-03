"""music plugin for dock: makes a WAV from a prompt with the host music server (stdlib only).
JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"music": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "music", "composing")
