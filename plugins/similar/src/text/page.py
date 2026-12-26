"""The HTML page of a run: the groups side by side, offline, with no script and nothing loaded from elsewhere. File
names are not trusted: all text from outside goes through `_text`."""

import base64
import html
from datetime import datetime

from files.sources import safe

LIGHT = {"page": "#f6f6f4", "card": "#ffffff", "text": "#1c1c1e", "muted": "#55555c", "mark": "#14663a"}
DARK = {"page": "#161618", "card": "#232326", "text": "#ececef", "muted": "#ababb3", "mark": "#6fd39b"}
POLICY = "default-src 'none'; img-src data:; style-src 'unsafe-inline'"
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
STYLE = """
body { margin: 0 auto; max-width: 80rem; padding: 1.5rem; background: var(--page); color: var(--text);
  font: 15px/1.45 system-ui, sans-serif; }
h1 { font-size: 1.5rem; margin: 0 0 .5rem; overflow-wrap: anywhere; }
h2 { font-size: 1.1rem; margin: 2rem 0 .75rem; }
p { margin: .25rem 0; }
.group { display: flex; flex-wrap: wrap; gap: 1rem; align-items: flex-start; }
figure { margin: 0; width: 320px; max-width: 100%; box-sizing: border-box; padding: .5rem; background: var(--card);
  border: 2px solid var(--card); border-radius: .5rem; }
figure.best { border-color: var(--mark); }
img { display: block; max-width: 100%; height: auto; margin: 0 auto .5rem; }
figcaption span, figcaption strong { display: block; overflow-wrap: anywhere; }
strong { color: var(--mark); }
.muted { color: var(--muted); }
"""


def _text(value):
    """`value` as text for the page, also inside an attribute."""
    return html.escape(safe(value), quote=True)


def _count(number, one, many):
    return f"{number} {one if number == 1 else many}"


def size(number):
    """A number of bytes in words."""
    return f"{number / 1e6:.1f} MB" if number >= 100_000 else f"{round(number / 1000)} KB"


def _date(taken):
    """A date as EXIF writes it, in words. It is never converted to another time zone."""
    if taken is None:
        return "no date"
    when = datetime.strptime(taken, "%Y:%m:%d %H:%M:%S")
    return f"{when.day} {MONTHS[when.month - 1]} {when.year}, {when:%H:%M:%S}"


def _figure(photo, best, original):
    """One photo. `original` is the photo of the group that this one is an exact copy of, or None."""
    name, look = _text(photo.shown), photo.look
    notes = "<strong>Suggested to keep</strong>" if best else ""
    if original:
        notes += f"<span>Exact copy of {_text(original.shown)}</span>"
    picture = base64.b64encode(look.thumbnail).decode()
    return (f'<figure{" class=\"best\"" if best else ""}><img src="data:image/jpeg;base64,{picture}" alt="{name}">'
            f"<figcaption><span>{name}</span>{notes}"
            f"<span>{look.width} x {look.height}, {size(photo.size)}</span>"
            f'<span class="muted">{_date(look.taken)}</span></figcaption></figure>\n')


def _group(number, group):
    first = {}  # digest -> the first photo of the group with it
    figures = []
    for photo in group:
        original = first.setdefault(photo.digest, photo)
        figures.append(_figure(photo, photo is group[0], None if original is photo else original))
    extra = size(sum(photo.size for photo in group[1:]))
    return (f"<h2>Group {number}: {len(group)} photos, {extra} besides the suggested one</h2>\n"
            f'<div class="group">\n{"".join(figures)}</div>\n')


def _variables(colours):
    return " ".join(f"--{name}: {value};" for name, value in colours.items())


def page(title, compared, groups, skipped):
    """The page as bytes: `groups` of Photos, the suggested one first, of `compared` images; `skipped` is
    (shown name, reason) for what could not be used."""
    extras = [photo for group in groups for photo in group[1:]]
    style = (f":root {{ color-scheme: light dark; {_variables(LIGHT)} }}\n"
             f"@media (prefers-color-scheme: dark) {{ :root {{ {_variables(DARK)} }} }}{STYLE}")
    parts = [
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{POLICY}">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{_text(title)}</title>\n<style>\n{style}</style>\n</head>\n<body>\n"
        f"<h1>{_text(title)}</h1>\n"
        f"<p>{_count(compared, 'image', 'images')} compared, {_count(len(groups), 'group', 'groups')}, "
        f"{_count(len(extras), 'photo', 'photos')} besides the suggested ones, which use "
        f"{size(sum(photo.size for photo in extras))}.</p>\n"
        '<p class="muted">The suggestion is only a hint: look at the photos before you delete one.</p>\n',
        *(_group(number, group) for number, group in enumerate(groups, 1)),
    ]
    if skipped:
        items = "".join(f"<li>{_text(shown)}: {_text(reason)}</li>\n" for shown, reason in skipped)
        parts.append(f"<h2>Not used</h2>\n<ul>\n{items}</ul>\n")
    parts.append("</body>\n</html>\n")
    return "".join(parts).encode()
