"""denoise plugin for dock: removes noise from speech in an audio file. ffmpeg decodes and encodes inside the container;
chunks of audio go to a local DeepFilterNet server on the host (stdlib only), then ffmpeg levels the loudness.
JSON-RPC 2.0, one JSON object line on stdin/stdout. See protocol/PROTOCOL.md.

    denoise <file> [--lufs N] [--no-normalize] [-o name]
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"denoise": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "denoise", "removing noise")
