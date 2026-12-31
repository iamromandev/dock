"""The inputs of the radio command: checked before any request is made."""

import re

from clients.directory import UUID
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
    """Returns a dict: action, words, country, tag, station, favorite, and for fav: sub, number, label.
    Raises Failure (-32602)."""
    for key in ("action", "target", "name", "extra", "country", "tag", "station"):
        if not isinstance(inputs.get(key), str | None):
            raise Failure(f"{key} must be a string", -32602)
    if not isinstance(inputs.get("favorite"), bool | None):
        raise Failure("favorite must be true or false", -32602)
    action = inputs.get("action")
    if action not in ACTIONS:
        raise refuse(f"action must be one of {', '.join(ACTIONS)}")
    target, name, extra = (inputs.get(k) or "" for k in ("target", "name", "extra"))
    words = clean(" ".join(w for w in (target, name, extra) if w))
    req = {"action": action, "words": words, "country": clean(inputs.get("country") or "") or None,
           "tag": clean(inputs.get("tag") or "") or None}
    station, favorite = inputs.get("station"), inputs.get("favorite") or False
    req.update(station=station, favorite=favorite)
    if station is not None:
        if not UUID.fullmatch(station):
            raise refuse("--station needs the id of a station in the directory")
        if not ((action == "play" and not words and not favorite) or (action == "fav" and target == "add")):
            raise refuse("--station only goes with play or fav add <name>, without a number or a name to play")
    if favorite:
        if action != "play" or not words:
            raise refuse("--favorite only goes with play <name>")
        # the name as it was saved: cleaning it could turn it into the name of another favorite
        req["words"] = " ".join(w for w in (target, name, extra) if w)
    if action == "search" and not (words or req["country"] or req["tag"]):
        raise refuse("search needs words, --country or --tag")
    if action == "play" and not words and station is None:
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
        if target == "add" and station is not None:
            req["label"] = clean(" ".join(w for w in (name, extra) if w))
            if not req["label"] or (NUMBER.fullmatch(name) and extra):
                raise refuse("fav add with --station needs a name and no number")
        elif target == "add":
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
