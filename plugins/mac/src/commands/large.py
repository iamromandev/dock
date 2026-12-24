"""mac large: finds large files and files nobody used for long, and moves the chosen ones to the Trash."""

from pathlib import Path

from clients import client
from plugkit import rpc

from . import clean, scan

MIN_MB = 100  # a file of this size counts as large
DAYS = 365  # a file neither changed nor opened for so long counts as old
MOST = 1_000_000  # the highest value the helper takes for both
NOTHING = "No large or old files were found."


def run(targets: list[str], min_mb: int, days: int, only_list: bool, ctx: rpc.Context) -> dict:
    # `..` stays as it is: what it leads to depends on links, which only the helper can see.
    folders = [str(Path(ctx.cwd) / target) for target in targets]
    found = client.find_large(ctx, folders, min_mb, days)
    if not only_list:
        return clean.offer(found, False, ctx, NOTHING)
    scan.show(found, NOTHING)
    return scan.outputs(found)
