"""convert plugin for dock: converts an audio or video file to another format with ffmpeg inside the container.
JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.

    convert <file> <to> [--start T] [--end T] [--size <height>p] [--quality low|medium|high] [-o name]
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"convert": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "convert", "converting")
