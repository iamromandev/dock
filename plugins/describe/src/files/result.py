"""The one Markdown file of a run: its name, and saving it under a name that is still free."""

import os

from files.sources import safe
from plugkit.cancel import Failure
from text.entry import markdown

MAX_NAME = 200  # bytes; a number and the kit's own part name still fit into the 255 of a file system
MAX_TRIES = 10_000  # numbered names tried
MD = ".md"


def stem(output, folder_name, images):
    """The name without `.md`: from -o, else from the only folder or the only one of `images` (their stems)."""
    if output:
        return output[:-len(MD)] if output.lower().endswith(MD) and len(output) > len(MD) else output
    if folder_name is None and len(images) != 1:
        return "descriptions"
    name, tail = (images[0], "-description") if folder_name is None else (folder_name, "-descriptions")
    room = MAX_NAME - len(tail) - len(MD)
    return safe(name).encode()[:room].decode(errors="ignore") + tail


def save(outputs, cwd, stem, entries, call):
    """Writes the (source, Entry) pairs to <stem>.md, or with the next free number, and returns the path. There is no
    title line: `find` would show it as a passage of its own. Raises Failure or Cancelled."""
    body = "\n".join(markdown(source.shown, entry) for source, entry in entries).encode()
    for n in range(1, MAX_TRIES + 1):
        name = f"{stem}{f'-{n}' if n > 1 else ''}{MD}"
        path = os.path.join(cwd, name)
        taken = (path, os.path.join(cwd, f".{name}.part"))  # the second while another run writes it
        if any(map(os.path.lexists, taken)):
            continue
        try:
            outputs.publish([(path, body)], call)
        except Failure:
            if any(map(os.path.lexists, taken)):  # since a moment ago
                continue
            raise
        return path
    raise Failure("describe: no free name found for the file")
