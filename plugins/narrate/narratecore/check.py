"""The inputs of the narrate command: checked before any work is done."""

import math
import os
import time

from dock_plugin import files
from dock_plugin.cancel import Failure

VOICES = ("af_heart", "af_bella", "am_michael", "am_fenrir")
MODEL = "kokoro"
MAX_FILE = 1_000_000  # bytes


def check(inputs, cwd):
    """Returns (voice, speed, output path) or raises Failure (told to the user, exit_code 1)."""
    voice = inputs.get("voice") or "af_heart"
    if voice not in VOICES:
        raise Failure(f"voice must be one of {', '.join(VOICES)}")
    try:
        speed = float(inputs.get("speed") or 1.0)
    except ValueError:
        speed = math.nan
    if not 0.5 <= speed <= 2.0:  # false for nan too
        raise Failure("speed must be a number from 0.5 to 2.0")
    name = inputs.get("output") or time.strftime("narrate-%Y%m%d-%H%M%S.wav")
    files.plain_name(name, "output", 240)
    if not name.endswith(".wav"):
        raise Failure("output must end with .wav")
    path = os.path.join(cwd, name)
    files.Outputs.check([path])
    return voice, speed, path
