"""dock-server entry point: dock-server [--port N] [--max-runs N] [--in DIR] [--out DIR] [--pick-files] [--allow-install]"""

from __future__ import annotations

import logging
import os
import sys

from hostkit.store import Store

from src import server
from src.config import config


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="dock-server: %(message)s")
    logging.getLogger("websockets").setLevel(logging.WARNING)  # its DEBUG level logs frame payloads (the token)
    store = Store()
    try:
        cfg = config.load(store, sys.argv[1:] if argv is None else argv)
    except config.ConfigError as e:
        print(f"dock-server: {e}", file=sys.stderr)
        return 1
    store.dirs = cfg.dirs
    os.chdir(cfg.dirs.out_dir)  # the folder plugins mount, as in the CLI
    try:
        srv = server.serve(cfg, store)
    except OSError as e:
        print(f"dock-server: cannot listen on {cfg.host}:{cfg.port}: {e.strerror or e}", file=sys.stderr)
        return 1
    logging.info("listening on ws://%s:%s", cfg.host, srv.socket.getsockname()[1])
    if cfg.pick_files:
        logging.info("--pick-files is on: a client with the token can have a plugin read any file you can read")
    if cfg.allow_install:
        logging.info(
            "--allow-install is on: a client with the token can install plugins of the catalog, approve the "
            "programs they start on this Mac, and remove plugins"
        )
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()
    return 0
