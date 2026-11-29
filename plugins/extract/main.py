"""extract plugin for dock: unpacks an archive (zip, tar, tar.gz/bz2/xz/zst, or a single .gz/.bz2/.xz/.zst file)
safely into a new folder (stdlib only). JSON-RPC 2.0, one JSON object per line on stdin/stdout. See protocol/PROTOCOL.md.

--list shows what an unpack would do (one table, nothing written); --only keeps entries matching glob patterns; a zip
encrypted with the old ZipCrypto scheme asks the host for its password through a `form` request.
"""

from dock_plugin import rpc
from extractcore.run import run

COMMANDS = {"extract": run}

if __name__ == "__main__":
    rpc.run(COMMANDS, "extract", "extracting")
