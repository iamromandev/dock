"""The radio command: checks the inputs, then does one action through the player server and the directory."""

from clients import directory, player
from plugkit import cancel, ui
from text import show
from text.clean import clean

from .check import check

NOTE_DOWN = "(start the radio server to play by number)"
NOTE_SAVE = "(could not save the list on the radio server: {})"


def last_list(url, call):
    return player.stations(player.request(url, "GET", "/last", None, call))


def pick(url, number, call):
    """Station `number` (1-based) of the last search."""
    last = last_list(url, call)
    if not last:
        raise cancel.Failure("no search results to pick from; run `radio search <words>` first")
    if not 1 <= number <= len(last):
        raise cancel.Failure(f"the number must be between 1 and {len(last)}")
    return last[number - 1]


def find(url, words, call):
    """A favorite with exactly this name, else the top directory result for it."""
    for fav in player.stations(player.request(url, "GET", "/favorites", None, call), "favorites"):
        if fav.get("name") == words and isinstance(fav.get("station"), dict):
            return fav["station"]
    found = directory.search(call, words, None, None)
    if not found:
        raise cancel.Failure(f"no station named {words}")
    return found[0]


def search(req, url, call):
    found = directory.search(call, req["words"], req["country"], req["tag"])
    if not found:
        return "No stations found"
    text = show.stations(found)
    try:
        player.request(url, "PUT", "/last", {"stations": found}, call)
    except player.Down:
        text += f"\n{NOTE_DOWN}"
    except cancel.Failure as e:
        text += "\n" + NOTE_SAVE.format(clean(str(e))[:100])
    return text


def play(req, url, call):
    words = req["words"]
    station = None
    if words.isdigit() and words.isascii():
        last = last_list(url, call)
        if 1 <= int(words) <= len(last):
            station = last[int(words) - 1]
    if station is None:
        station = find(url, words, call)
    reply = player.request(url, "POST", "/play", {"station": station}, call)
    playing = reply.get("playing")
    return f"Playing: {clean(str((playing if isinstance(playing, dict) else station).get('name') or ''))}"


def fav(req, url, call):
    sub, label = req["sub"], req.get("label")
    if sub == "add":
        station = pick(url, req["number"], call)
        player.request(url, "POST", "/favorites", {"name": label, "station": station}, call)
        return f"Saved favorite {clean(label)}"
    if sub == "remove":
        player.request(url, "DELETE", "/favorites", {"name": label}, call)
        return f"Removed favorite {clean(label)}"
    return show.favorites(player.stations(player.request(url, "GET", "/favorites", None, call), "favorites"))


def act(req, url, call):
    """Runs in a thread; returns the text to print."""
    action = req["action"]
    if action == "search":
        return search(req, url, call)
    if action == "play":
        return play(req, url, call)
    if action == "stop":
        stopped = player.request(url, "POST", "/stop", None, call).get("stopped")
        return "Stopped" if stopped is True else "Nothing is playing"
    if action == "now":
        return show.now(player.request(url, "GET", "/now", None, call))
    return fav(req, url, call)


def run(inputs, ctx):
    req = check(inputs)
    url = player.base()
    text = cancel.run_worker(act, (req, url, ctx.call), ctx.call, "radio")
    ui.say("info", text)
    return {}
