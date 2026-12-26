"""The child process: reads the untrusted image on standard input and writes one JSON line of its measures and then a
thumbnail on standard output, or one JSON line {"error": code}. Run as `python -I look.py`. Nothing of the file goes
into an error."""

import json
import os
import resource
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # -I leaves it out

from image import load, measure
from image.errors import Refused

MEMORY = 1_500_000_000  # bytes of address space
SIDE = 1024  # of the picture that is measured


def _limit(kind, most):
    hard = resource.getrlimit(kind)[1]
    most = most if hard == resource.RLIM_INFINITY else min(most, hard)
    resource.setrlimit(kind, (most, most))


def answer(file):
    """What is written for the image in `file`, an open binary file."""
    loaded = load.read(file, SIDE)
    values = measure.measures(loaded.img)
    head = {"width": loaded.width, "height": loaded.height, "taken": loaded.taken,
            **{key: value.hex() if isinstance(value, bytes) else value for key, value in values.items()}}
    return json.dumps(head).encode() + b"\n" + measure.thumbnail(loaded.img)


def main():
    if sys.platform == "linux":  # macOS refuses to set it
        _limit(resource.RLIMIT_AS, MEMORY)
    try:
        out = answer(os.fdopen(0, "rb"))
    except Refused as e:
        out = _error(e.code)
    except MemoryError:
        out = _error("memory")
    except Exception:  # whatever a hostile file sets off
        out = _error("damaged")
    sys.stdout.buffer.write(out)


def _error(code):
    return json.dumps({"error": code}).encode() + b"\n"


if __name__ == "__main__":
    main()
