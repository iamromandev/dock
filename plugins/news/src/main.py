"""news plugin for dock: searches recent news on the plugin's own local SearXNG server and has the local model
write a Markdown digest. JSON-RPC 2.0, one JSON object line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"news": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "news", "searching the news")
