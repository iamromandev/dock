"""The real helper with a generated tone in place of the microphone, for tests and for a trial by hand:

    python3 tests/tone.py --data-dir FOLDER [--source LAVFI | --samples FIFO]

FIFO gives raw samples (16 bit, 48 kHz, mono): the sound stalls when nothing more is written to it. It lists the real microphones, but opens none. DOCK_SERVER_PORT sets the port, as for the helper itself."""

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import serve
from programs import Programs

TONE = "sine=frequency=440:sample_rate=48000"

if __name__ == "__main__":
    source = ["-re", "-f", "lavfi", "-i", TONE]
    for option, before in (("--source", ["-re", "-f", "lavfi", "-i"]), ("--samples", ["-f", "s16le", "-ar", "48000", "-i"])):
        if option in sys.argv:
            at = sys.argv.index(option)
            source = [*before, sys.argv[at + 1]]
            del sys.argv[at:at + 2]
    serve.main(Programs(path=os.environ.get("PATH", ""), source=lambda index: source))
