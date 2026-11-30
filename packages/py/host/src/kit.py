"""The dock_plugin kit: bundled with dock and added to plugins that declare `kit = "dock_plugin"`."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from manifest import ManifestError

KIT = "dock_plugin"
# The note keeps the kit's old path on purpose: changing it would make every vendored copy differ from add_kit's output.
NOTE = (
    "dock added this folder from packages/py/plugin-kit/dock_plugin when it installed the plugin.\n"
    "Do not edit it here: edit the kit and install the plugin again.\n"
)


class KitMissing(ManifestError):
    def __init__(self):
        super().__init__("the dock_plugin kit is not available in this dock install")


def kit_path() -> Path:
    """The bundled kit (an installed dock; it must hold __init__.py), else the source tree's (an editable install)."""
    here = Path(__file__).resolve()
    bundled = here.parent / "_kit" / KIT
    if (bundled / "__init__.py").is_file():
        return bundled
    source = here.parents[2] / "plugin-kit" / "src" / KIT
    if source.is_dir():
        return source
    raise KitMissing()


def kit_files(source: Path) -> dict[str, Path]:
    """Relative path (posix) -> file, for every regular .py file under `source`; no links, no __pycache__."""
    found = {}
    for path in sorted(source.rglob("*.py")):
        rel = path.relative_to(source)
        if path.is_file() and not path.is_symlink() and "__pycache__" not in rel.parts:
            found[rel.as_posix()] = path
    return found


def add_kit(dest: Path) -> None:
    """Copy the kit into `dest/dock_plugin`: regular .py files only, plus a VENDORED note."""
    target = Path(dest) / KIT
    if os.path.lexists(target):
        raise ManifestError(f"{target}: already exists")
    source = kit_path()
    target.mkdir()
    for rel, path in kit_files(source).items():
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target / rel)
    (target / "VENDORED").write_text(NOTE, encoding="utf-8")


def is_kit_copy(folder: Path) -> bool:
    """Whether `folder` is exactly what add_kit writes: the same regular files with the same bytes, nothing else."""
    if folder.is_symlink() or not folder.is_dir():
        return False
    want = {rel: path.read_bytes() for rel, path in kit_files(kit_path()).items()}
    want["VENDORED"] = NOTE.encode()
    have = {}
    for path in folder.rglob("*"):
        rel = path.relative_to(folder)
        if "__pycache__" in rel.parts:
            continue
        if path.is_symlink():
            return False
        if path.is_file():
            have[rel.as_posix()] = path.read_bytes()
    return have == want
