"""What the radio command prints. Every field comes from a directory or a server and is untrusted, so each is cleaned."""

from .clean import clean

SEP = " — "


def station_line(station):
    """`Name — Country — tags — 128 kbps`, leaving out the empty fields."""
    parts = [clean(str(station.get(k) or "")) for k in ("name", "country", "tags")]
    bitrate = station.get("bitrate")
    if isinstance(bitrate, int) and not isinstance(bitrate, bool) and bitrate > 0:
        parts.append(f"{bitrate} kbps")
    return SEP.join(p for p in parts if p)


def stations(items):
    return "\n".join(f"{i}. {station_line(s)}" for i, s in enumerate(items, 1))


def channel_list(items):
    if not items:
        return "No channels found"
    return "\n".join(f"{i}. {clean(c['name'])} ({c['count']:,})" for i, c in enumerate(items, 1))


def now(reply):
    station = reply.get("station")
    if not isinstance(station, dict):
        return "Nothing is playing"
    title = reply.get("title")
    name = clean(str(station.get("name") or ""))
    title = clean(title) if isinstance(title, str) else ""
    return f"Playing: {name}{SEP}{title}" if title else f"Playing: {name}"


def favorites(items):
    if not items:
        return "No favorites yet"
    return "\n".join(f"{clean(str(f.get('name') or ''))}: {station_line(f['station'] if isinstance(f.get('station'), dict) else {})}" for f in items)
