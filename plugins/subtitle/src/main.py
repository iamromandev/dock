"""subtitle plugin for dock: adds one subtitle file to a video with ffmpeg inside the container.
JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.

    subtitle <video> <subs> [--burn] [--lang xx] [-o name]
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"subtitle": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "subtitle", "adding subtitles")
