"""bgremove plugin for dock: cuts the subject out of an image. The image is read and checked inside the container;
a downscaled copy goes to a local BiRefNet server on the host (stdlib HTTP), which answers a mask that becomes the
alpha of a transparent PNG. JSON-RPC 2.0, one JSON object line on stdin/stdout. See protocol/PROTOCOL.md.

    bgremove <image> [--bg COLOR|IMAGE] [--blur N] [-o name]      (--bg and --blur are not supported yet)
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"bgremove": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "bgremove", "removing the background")
