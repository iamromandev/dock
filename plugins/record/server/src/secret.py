"""The token the helper shares with the plugin's container: a file in the plugin's data folder, which dock mounts in
this plugin's container and in no other. (Not named token.py: that would hide a standard module.)"""

import os
import secrets
import tomllib
from pathlib import Path

NAME = "token"


def data_folder(plugin_root: Path) -> Path:
    """<dock home>/data/<id> for a plugin installed in <dock home>/plugin/<id>/<version>; ValueError for any other
    folder, such as a checkout, so that the token never lands in a guessed place."""
    version, plugin_id, store = plugin_root.name, plugin_root.parent.name, plugin_root.parent.parent
    manifest = tomllib.loads((plugin_root / "plugin.toml").read_text(encoding="utf-8"))
    if store.name != "plugin" or (manifest.get("id"), manifest.get("version")) != (plugin_id, version):
        raise ValueError(f"{plugin_root} is not an installed plugin: name the data folder with --data-dir")
    return store.parent / "data" / plugin_id


def write(folder: Path) -> str:
    """Puts a new token in <folder>/token, readable by this user only, and returns it. The rename makes it appear
    whole, and replaces a link instead of following it."""
    token = secrets.token_hex(32)
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / f".{NAME}-{secrets.token_hex(8)}"
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(token)
        os.replace(part, folder / NAME)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return token
