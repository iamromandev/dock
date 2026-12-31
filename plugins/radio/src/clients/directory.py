"""The Radio Browser station directory client. Everything it returns is untrusted data: text fields are cleaned and
only http(s) stream URLs are kept. Each request runs in a worker thread, so a cancel returns at once."""

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from plugkit import cancel
from plugkit.cancel import Failure
from text.clean import clean

DIRECTORY_VAR = "DOCK_RADIO_DIRECTORY"
SERVERS_URL = "https://all.api.radio-browser.info/json/servers"
FALLBACK = "https://de1.api.radio-browser.info"
USER_AGENT = "dock-radio/0.1"
TIMEOUT = 10  # seconds per request
MAX_REPLY = 2_000_000  # bytes accepted in one reply
LIMIT = 20
CHANNELS = 30  # genres, countries or languages in one list
WORD_LIMIT = 100_000  # with a word, ask for the whole list: about 460 KB for tags, under MAX_REPLY
MAX_MIRRORS = 5
MAX_URL = 2000  # the player server refuses longer stream URLs
HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*")
UUID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
MIRROR_SUFFIX = ".api.radio-browser.info"
MAX_HOST = 253


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def make_opener():
    """An opener that speaks only http and https and never follows a redirect (no file, ftp or data handlers)."""
    opener = urllib.request.OpenerDirector()
    for handler in (urllib.request.HTTPSHandler(), urllib.request.HTTPHandler(), NoRedirect()):
        opener.add_handler(handler)
    return opener


OPENER = make_opener()


def check_directory(url):
    """Raises Failure unless url is an http(s) base with a host and no userinfo, query or fragment."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
        ok = (parts.scheme in ("http", "https") and bool(parts.hostname) and (port is None or 1 <= port <= 65535)
              and "@" not in parts.netloc and not parts.query and not parts.fragment)
    except ValueError:
        ok = False
    if not ok:
        raise Failure(f"{DIRECTORY_VAR} is not a valid http(s) URL (no user:password, query or fragment)")


def fetch(url, insecure=False):
    """One GET; returns the parsed JSON. Plain http only when `insecure` (a URL the user set). Runs in a worker
    thread. Raises Failure."""
    if not (url.startswith("https://") or (insecure and url.startswith("http://"))):
        raise Failure("request refused: not an https URL")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with OPENER.open(request, timeout=TIMEOUT) as resp:
            kind = resp.headers.get_content_type() if resp.headers.get("Content-Type") else ""
            if resp.status != 200 or kind != "application/json":
                raise Failure("the station directory sent an unexpected reply")
            data = resp.read(MAX_REPLY + 1)
    except (OSError, ValueError, urllib.error.URLError):
        raise Failure("request failed") from None
    if len(data) > MAX_REPLY:
        raise Failure("reply too large")
    try:
        return json.loads(data)
    except ValueError:
        raise Failure("broken reply") from None


def mirror(name):
    """The lowercase mirror host if `name` is a Radio Browser host name, else None."""
    if (isinstance(name, str) and len(name) <= MAX_HOST and HOST.fullmatch(name)
            and name.lower().endswith(MIRROR_SUFFIX)):
        return name.lower()
    return None


def bases(call, servers_url=SERVERS_URL):
    """The bases to try, in order: DOCK_RADIO_DIRECTORY alone if set, else the public mirror list (or one default)."""
    own = os.environ.get(DIRECTORY_VAR)
    if own:
        check_directory(own)
        return [own.rstrip("/")]
    try:
        names = cancel.run_worker(fetch, (servers_url, servers_url != SERVERS_URL), call, "directory")
        hosts = (mirror(n.get("name")) for n in names if isinstance(n, dict))
        found = [f"https://{h}" for h in hosts if h]
    except Failure:
        found = []
    except TypeError:  # the reply was not a list
        found = []
    return found[:MAX_MIRRORS] or [FALLBACK]


def station(item):
    """A Station from one directory entry, or None when the entry is unusable."""
    if not isinstance(item, dict):
        return None
    url = item.get("url_resolved") or item.get("url")
    bitrate = item.get("bitrate", 0)
    if not isinstance(url, str) or not isinstance(bitrate, int) or isinstance(bitrate, bool):
        return None
    texts = [item.get(k, "") for k in ("name", "country", "tags")]
    if any(not isinstance(t, str) for t in texts):
        return None
    parts = urllib.parse.urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.netloc or len(url) > MAX_URL
            or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url)):
        return None
    name, country, tags = (clean(t) for t in texts)
    if not name:
        return None
    uuid = item.get("stationuuid")
    uuid = uuid if isinstance(uuid, str) and UUID.fullmatch(uuid) else ""
    return {"id": uuid, "name": name, "url": url, "country": country, "tags": tags, "bitrate": max(0, bitrate)}


def _get(call, path, query, mirrors=None):
    """The JSON list the first mirror gives for path?query. Raises Failure when none answers with a list."""
    full = path + "?" + urllib.parse.urlencode(query)
    insecure = mirrors is not None or bool(os.environ.get(DIRECTORY_VAR))
    for base in mirrors if mirrors is not None else bases(call):
        try:
            items = cancel.run_worker(fetch, (base + full, insecure), call, "directory")
        except Failure:
            continue
        if isinstance(items, list):
            return items
    raise Failure("cannot reach the station directory (Radio Browser); try again later, or set "
                  f"{DIRECTORY_VAR} to another directory server")


def search(call, words, country, tag, mirrors=None):
    """Up to 20 stations matching the words, country (a name, or a 2-letter code) and tag, best known first."""
    query = {"hidebroken": "true", "order": "clickcount", "reverse": "true", "limit": str(LIMIT)}
    if words:
        query["name"] = words
    if country:
        query["countrycode" if len(country) == 2 and country.isalpha() else "country"] = (
            country.upper() if len(country) == 2 and country.isalpha() else country)
    if tag:
        query["tag"] = tag
    items = _get(call, "/json/stations/search", query, mirrors)
    return [s for s in map(station, items) if s][:LIMIT]


def by_id(call, uuid, mirrors=None):
    """The station with this id, which must match UUID, or None when the directory has it no more."""
    items = _get(call, "/json/stations/byuuid", {"uuids": uuid}, mirrors)
    return next((s for s in map(station, items) if s and s["id"].lower() == uuid.lower()), None)


def channels(call, kind, word=None, mirrors=None):
    """Up to 30 genres (kind tags), countries or languages with their station counts, biggest first.
    A word keeps the names that contain it (any case). It is matched here, not sent as /json/<kind>/<word>: that
    filter is prefix-only for tags and languages and answers [] for every country."""
    query = {"order": "stationcount", "reverse": "true", "hidebroken": "true"}
    # without a word only the top 30 are needed; with one, ask for the whole list: with no limit the tags list
    # stops at the top 1000 (of about 11,500), and a rare genre would never be found
    query["limit"] = str(WORD_LIMIT if word else CHANNELS)
    needle = word.casefold() if word else ""
    found = []
    for item in _get(call, f"/json/{kind}", query, mirrors):
        if not isinstance(item, dict):
            continue
        name, count = item.get("name"), item.get("stationcount")
        if not isinstance(name, str) or not isinstance(count, int) or isinstance(count, bool) or count < 0:
            continue
        name = clean(name)
        if name and needle in name.casefold():
            found.append({"name": name, "count": count})
            if len(found) == CHANNELS:
                break
    return found


def stations_in(call, kind, value, mirrors=None):
    """Up to 20 stations of one tag, country or language, best known first.
    The value is matched exactly, so a tag shown cleaned (control characters dropped) may not match its raw name."""
    query = {"hidebroken": "true", "order": "clickcount", "reverse": "true", "limit": str(LIMIT)}
    if kind == "tag":
        query.update(tag=value, tagExact="true")
    elif kind == "country" and len(value) == 2 and value.isascii() and value.isalpha():
        query["countrycode"] = value.upper()
    elif kind == "country":
        query.update(country=value, countryExact="true")
    else:
        query.update(language=value, languageExact="true")
    items = _get(call, "/json/stations/search", query, mirrors)
    return [s for s in map(station, items) if s][:LIMIT]
