"""narrate plugin for dock: reads a text or Markdown file aloud into a WAV file through a local Kokoro server
(stdlib only). JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from dock_plugin import rpc
from narratecore.run import run

COMMANDS = {"narrate": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "narrate", "narrating")
