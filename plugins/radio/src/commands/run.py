"""The radio command: checks the inputs, then does one action through the player server and the directory."""

from clients import directory, player
from plugkit import cancel, ui
from text import show
from text.clean import clean

from .check import check

NOTE_DOWN = "(start the radio server to play by number)"
NOTE_SAVE = "(could not save the list on the radio server: {})"
LIST_TIMEOUT = 5  # seconds for the read after a change: the work is done, so it must not hold the run for long
COLUMNS = {  # as [app.tables] of plugin.toml
    "stations": ["Id", "Station", "Detail"],
    "favorites": ["Name", "Station"],
    "now": ["Station"],
    "countries": ["Name"],
    "genres": ["Name"],
}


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


def favorites(url, call, timeout=player.TIMEOUT):
    reply = player.request(url, "GET", "/favorites", None, call, timeout)
    return player.stations(reply, "favorites")


def favorite(url, name, call):
    """The station of the favorite with exactly this name, or None."""
    return next((f["station"] for f in favorites(url, call)
                 if f.get("name") == name and isinstance(f.get("station"), dict)), None)


def plain(station):
    """The station as the player server gets it: the directory's id is only for the rows."""
    return {k: v for k, v in station.items() if k != "id"}


def find(url, words, call):
    """A favorite with exactly this name, else the top directory result for it."""
    if station := favorite(url, words, call):
        return station
    found = directory.search(call, words, None, None)
    if not found:
        raise cancel.Failure(f"no station named {words}")
    return plain(found[0])


def by_id(uuid, call):
    station = directory.by_id(call, uuid)
    if not station:
        raise cancel.Failure("that station is no longer in the directory")
    return plain(station)


def station_rows(found):
    rows = []
    for s in found:
        detail = [s["country"], s["tags"], f"{s['bitrate']} kbps" if s["bitrate"] else ""]
        rows.append([s["id"], s["name"], " · ".join(d for d in detail if d)])
    return rows


def now_rows(station):
    name = clean(str(station.get("name") or "")) if isinstance(station, dict) else ""
    return {"now": [[name]] if name else []}


def favorite_rows(items):
    return {"favorites": [[str(f.get("name") or ""), show.station_line(f["station"])] for f in items]}


def station_list(found, url, call):
    """The numbered list, stored on the player server as the last list so `play <n>` can use it, and the rows."""
    rows = {"stations": station_rows(found)}
    if not found:
        return "No stations found", rows
    text = show.stations(found)
    try:
        player.request(url, "PUT", "/last", {"stations": [plain(s) for s in found]}, call)
    except player.Down:
        text += f"\n{NOTE_DOWN}"
    except cancel.Failure as e:
        text += "\n" + NOTE_SAVE.format(clean(str(e))[:100])
    return text, rows


def search(req, url, call):
    return station_list(directory.search(call, req["words"], req["country"], req["tag"]), url, call)


def channels(req, url, call):
    if req["mode"] == "list":
        found = directory.channels(call, req["kind"], req["word"] or None)
        table = {"tags": "genres", "countries": "countries"}.get(req["kind"])  # the app has no list of languages
        return show.channel_list(found), {table: [[c["name"]] for c in found]} if table else {}
    return station_list(directory.stations_in(call, req["kind"], req["value"]), url, call)


def play(req, url, call):
    words = req["words"]
    station = None
    if req["station"] is not None:
        station = by_id(req["station"], call)
    elif req["favorite"]:
        station = favorite(url, words, call)
        if station is None:
            raise cancel.Failure(f"no favorite named {clean(words)}")
    elif words.isdigit() and words.isascii():
        last = last_list(url, call)
        if 1 <= int(words) <= len(last):
            station = last[int(words) - 1]
    if station is None:
        station = find(url, words, call)
    reply = player.request(url, "POST", "/play", {"station": station}, call)
    playing = reply.get("playing")
    playing = playing if isinstance(playing, dict) else station
    return f"Playing: {clean(str(playing.get('name') or ''))}", now_rows(playing)


def changed_favorites(url, call):
    """The favorites rows after a save or a remove. That is done and said, so a list that cannot be read, also because
    of a cancel, is left out."""
    def read():
        return favorite_rows(favorites(url, call, LIST_TIMEOUT))

    try:
        return cancel.run_worker(read, (), call, "radio")
    except (cancel.Failure, cancel.Cancelled):
        return {}


def fav(req, url, call):
    sub, label = req["sub"], req.get("label")
    if sub == "add":
        station = by_id(req["station"], call) if req["station"] is not None else pick(url, req["number"], call)
        player.request(url, "POST", "/favorites", {"name": label, "station": station}, call)
        return f"Saved favorite {clean(label)}", {}
    if sub == "remove":
        player.request(url, "DELETE", "/favorites", {"name": label}, call)
        return f"Removed favorite {clean(label)}", {}
    found = favorites(url, call)
    return show.favorites(found), favorite_rows(found)


def act(req, url, call):
    """Runs in a thread; returns the text to print and the rows for the list screen, by table id."""
    action = req["action"]
    if action == "search":
        return search(req, url, call)
    if action == "play":
        return play(req, url, call)
    if action == "channels":
        return channels(req, url, call)
    if action == "stop":
        stopped = player.request(url, "POST", "/stop", None, call).get("stopped")
        return "Stopped" if stopped is True else "Nothing is playing", {"now": []}
    if action == "now":
        reply = player.request(url, "GET", "/now", None, call)
        return show.now(reply), now_rows(reply.get("station"))
    return fav(req, url, call)


def run(inputs, ctx):
    req = check(inputs)
    url = player.base()
    text, rows = cancel.run_worker(act, (req, url, ctx.call), ctx.call, "radio")
    ui.say("info", text)
    if req.get("sub") in ("add", "remove"):
        rows = changed_favorites(url, ctx.call)
    for table, items in rows.items():
        ui.rows(table, COLUMNS[table], items)
    return {}
