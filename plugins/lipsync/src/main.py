"""lipsync plugin for dock: redraws one speaker's mouth to match new audio. ffmpeg decodes and encodes inside the
container; chunks of frames (10 s or less) with their audio go to a local MuseTalk server on the host (stdlib HTTP),
which answers the same frames with the mouth redrawn. The result always carries an AI-altered metadata tag.
JSON-RPC 2.0, one JSON object line on stdin/stdout. See protocol/PROTOCOL.md.

    lipsync <video> --audio <file> [-o name]
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"lipsync": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "lipsync", "syncing lips")
