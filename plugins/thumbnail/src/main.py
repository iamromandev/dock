"""thumbnail plugin for dock: a title and a picture from the image server, made into a thumbnail PNG. JSON-RPC 2.0,
one JSON object line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"thumbnail": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "thumbnail", "making the thumbnail")
