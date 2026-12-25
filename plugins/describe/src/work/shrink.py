"""The child process: reads the untrusted image on standard input and writes a small clean JPEG of it on standard output,
or one JSON line {"error": code}. Run as `python -I shrink.py`. Nothing of the file goes into an error."""

import io
import json
import os
import resource
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # -I leaves it out

from image import load
from image.errors import Refused

MEMORY = 1_500_000_000  # bytes of address space
SIDE, QUALITY = 1024, 85  # a change of either needs a new VERSION in text/prompt.py


def _limit(kind, most):
    hard = resource.getrlimit(kind)[1]
    most = most if hard == resource.RLIM_INFINITY else min(most, hard)
    resource.setrlimit(kind, (most, most))


def jpeg(file):
    """The image in `file`, an open binary file, as the bytes of the JPEG for the model."""
    out = io.BytesIO()
    load.read(file, SIDE).save(out, "JPEG", quality=QUALITY)
    return out.getvalue()


def main():
    if sys.platform == "linux":  # macOS refuses to set it
        _limit(resource.RLIMIT_AS, MEMORY)
    try:
        answer = jpeg(os.fdopen(0, "rb"))
    except Refused as e:
        answer = _error(e.code)
    except MemoryError:
        answer = _error("memory")
    except Exception:  # whatever a hostile file sets off
        answer = _error("damaged")
    sys.stdout.buffer.write(answer)


def _error(code):
    return json.dumps({"error": code}).encode() + b"\n"


if __name__ == "__main__":
    main()
