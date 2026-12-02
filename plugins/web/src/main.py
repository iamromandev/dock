"""web plugin for dock: fetches one web page and saves its main content as readable Markdown.
JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.

    web <url> [-o name] [--no-links] [--no-images]
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"web": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "web", "fetching")
