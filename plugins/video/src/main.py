"""video plugin for dock: turns a scene file into a narrated slideshow MP4 with the local image and narrate servers
and ffmpeg. JSON-RPC 2.0, one JSON object line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"video": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "video", "making the video")
