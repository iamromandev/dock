"""podcast plugin for dock: turns a text, Markdown or subtitle file into a two-host spoken conversation. The local
model (llm.chat through the host) writes the script, the narrate server speaks it in two voices (stdlib only).
JSON-RPC 2.0, one JSON object line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"podcast": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "podcast", "making the podcast")
