"""clip plugin for dock: picks the best moments of a video with the local model and cuts them with ffmpeg inside the
container. JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.

    clip <video> [--count N] [--no-captions]
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"clip": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "clip", "clipping the video")
