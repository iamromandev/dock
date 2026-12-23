"""The mac command: checks the inputs before anything is asked of the helper, then runs the action."""

from plugkit import rpc
from plugkit.cancel import Failure

from . import clean, large, scan

ACTIONS = ("scan", "clean", "large")
CATEGORIES = ("dev", "brew", "xcode", "apps", "logs")  # those of the helper (server/src/places.py)


def _refuse(message: str) -> Failure:
    return Failure(message, -32602)


def run(inputs: dict, ctx: rpc.Context) -> dict:
    action = rpc.require_str(inputs, "action")
    if action not in ACTIONS:
        raise _refuse(f"unknown action {action[:40]!r}: use one of {', '.join(ACTIONS)}")
    permanent, listed = inputs.get("permanent") or False, inputs.get("list") or False
    targets = inputs.get("targets") or []
    if not isinstance(permanent, bool) or not isinstance(listed, bool):
        raise _refuse("permanent and list must be true or false")
    if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
        raise _refuse("targets must be a list of texts")
    if action == "large":
        return _large(inputs, targets, permanent, listed, ctx)
    for flag, given in (("--min-mb", inputs.get("min_mb") is not None), ("--days", inputs.get("days") is not None),
                        ("--list", listed)):
        if given:
            raise _refuse(f"{flag} only goes with large, not with {action}")
    if action == "scan" and permanent:
        raise _refuse("--permanent only goes with clean: a scan removes nothing")
    for target in targets:
        if target not in CATEGORIES:
            raise _refuse(f"unknown category {target[:40]!r}: use some of {', '.join(CATEGORIES)}")
    categories = [c for c in CATEGORIES if c in targets or not targets]
    return clean.run(categories, permanent, ctx) if action == "clean" else scan.run(categories, ctx)


def _large(inputs: dict, targets: list[str], permanent: bool, listed: bool, ctx: rpc.Context) -> dict:
    if permanent:
        raise _refuse("--permanent does not go with large: large files only go to the Trash")
    if not targets:
        raise _refuse("large needs a folder to look in: mac large <folder> ...")
    for target in targets:
        if not target:
            raise _refuse("a folder name is empty")
        if target.startswith("~"):
            raise _refuse(f"{target[:200]!r} cannot be resolved in the plugin's container: type the full path. "
                          "(Your terminal's shell replaces a ~ without quotes, but dock's own shell never does.)")
    min_mb = _limit(inputs.get("min_mb"), "--min-mb", large.MIN_MB)
    days = _limit(inputs.get("days"), "--days", large.DAYS)
    return large.run(targets, min_mb, days, listed, ctx)


def _limit(value: object, flag: str, default: int) -> int:
    if value is None:
        return default
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= large.MOST:
        raise _refuse(f"{flag} must be a whole number from 1 to {large.MOST}")
    return value
