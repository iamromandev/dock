"""dub plugin for dock: re-voices a video in another language.
JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.

    dub <video> --to <lang> [--from <lang>] [--voice <id>] [-o name]
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"dub": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "dub", "dubbing a video")
