"""pdf plugin for dock: inspects, merges, splits, extracts pages from and rotates PDF files.
JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.

    pdf info <file> | merge <file>... | split <file> [--every N] | pages <file> <range> | rotate <file> <angle> [--pages range]
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"pdf": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "pdf", "working")
