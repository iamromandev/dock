"""The one HTML page of a run: its name, and saving it under a name that is still free. Carried over from the describe
plugin's module of the same name: a fix in one has to be made in the others."""

import os

from files.sources import safe
from plugkit.cancel import Failure

MAX_NAME = 200  # bytes; a number and the kit's own part name still fit into the 255 of a file system
MAX_TRIES = 10_000  # numbered names tried
HTML = ".html"


def stem(output, folder_name):
    """The name without `.html`: from -o, else from the only folder that was named."""
    if output:
        return output[:-len(HTML)] if output.lower().endswith(HTML) and len(output) > len(HTML) else output
    if folder_name is None:
        return "similar"
    tail = "-similar"
    room = MAX_NAME - len(tail) - len(HTML)
    return safe(folder_name).encode()[:room].decode(errors="ignore") + tail


def save(outputs, cwd, stem, page, call):
    """Writes the bytes `page` to <stem>.html, or with the next free number, and returns the path. Raises Failure or
    Cancelled."""
    for n in range(1, MAX_TRIES + 1):
        name = f"{stem}{f'-{n}' if n > 1 else ''}{HTML}"
        path = os.path.join(cwd, name)
        taken = (path, os.path.join(cwd, f".{name}.part"))  # the second while another run writes it
        if any(map(os.path.lexists, taken)):
            continue
        try:
            outputs.publish([(path, page)], call)
        except Failure:
            if any(map(os.path.lexists, taken)):  # since a moment ago
                continue
            raise
        return path
    raise Failure("similar: no free name found for the page")
