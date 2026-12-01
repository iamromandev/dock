"""The inputs of the radio command: checked before any request is made."""

import re

from plugkit.cancel import Failure
from text.clean import clean

ACTIONS = ("search", "play", "stop", "now", "fav", "channels")
FAV_ACTIONS = ("add", "list", "remove")
NUMBER = re.compile(r"[0-9]{1,6}")
USAGE = ("radio search <words> [--country X] [--tag T] | play <n|favorite|name> | stop | now | "
         "fav add <n> <name> | fav list | fav remove <name> | "
         "channels [genres|countries|languages [word]] | channels <genre> | channels country <name|code> | "
         "channels language <name> "
         "(quote names of several words: radio search \"smooth jazz\", radio fav add 3 \"Jazz FM\")")


def refuse(message):
    return Failure(f"{message}; usage: {USAGE}", -32602)


def check(inputs):
    """Returns a dict: action, words, country, tag, and for fav: sub, number, label. Raises Failure (-32602)."""
    for key in ("action", "target", "name", "extra", "country", "tag"):
        if not isinstance(inputs.get(key), str | None):
            raise Failure(f"{key} must be a string", -32602)
    action = inputs.get("action")
    if action not in ACTIONS:
        raise refuse(f"action must be one of {', '.join(ACTIONS)}")
    target, name, extra = (inputs.get(k) or "" for k in ("target", "name", "extra"))
    words = clean(" ".join(w for w in (target, name, extra) if w))
    req = {"action": action, "words": words, "country": clean(inputs.get("country") or "") or None,
           "tag": clean(inputs.get("tag") or "") or None}
    if action == "search" and not (words or req["country"] or req["tag"]):
        raise refuse("search needs words, --country or --tag")
    if action == "play" and not words:
        raise refuse("play needs a number, a favorite or a station name")
    if action in ("stop", "now") and (words or req["country"] or req["tag"]):
        raise refuse(f"{action} takes no arguments")
    if action == "channels":
        if req["country"] or req["tag"]:
            raise refuse("channels takes no --country or --tag")
        target = target.strip()
        rest = clean(" ".join(w for w in (name, extra) if w))  # a multi-word country, language or filter word
        if target in ("", "genres", "countries", "languages"):
            req.update(mode="list", kind="tags" if target in ("", "genres") else target, word=rest)
        elif target in ("country", "language"):
            if not rest:
                raise refuse(f"channels {target} needs a name")
            req.update(mode="stations", kind=target, value=rest)
        else:
            req.update(mode="stations", kind="tag", value=words)
    if action == "fav":
        if target not in FAV_ACTIONS:
            raise refuse(f"fav needs one of {', '.join(FAV_ACTIONS)}")
        req["sub"] = target
        if target == "add":
            if not NUMBER.fullmatch(name) or not clean(extra):
                raise refuse("fav add needs a station number and a name")
            req["number"], req["label"] = int(name), clean(extra)
        elif target == "remove":
            req["label"] = clean(" ".join(w for w in (name, extra) if w))
            if not req["label"]:
                raise refuse("fav remove needs a name")
        elif name or extra:
            raise refuse("fav list takes no arguments")
    return req
