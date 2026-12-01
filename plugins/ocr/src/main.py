"""ocr plugin for dock: reads the text of an image or scanned PDF into a Markdown file through a local
Unlimited-OCR server (stdlib only). JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.
"""

from commands.run import run
from plugkit import rpc

COMMANDS = {"ocr": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "ocr", "reading")
