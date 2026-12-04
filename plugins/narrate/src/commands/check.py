"""The inputs of the narrate command: checked before any work is done."""

import math
import os
import time

from plugkit import files
from plugkit.cancel import Failure

VOICES = ("af_heart", "af_bella", "am_michael", "am_fenrir")
VOICES_BY_LANG = {
    "en": VOICES,
    "es": ("ef_dora", "em_alex"),
    "fr": ("ff_siwis",),
    "it": ("if_sara", "im_nicola"),
    "pt": ("pf_dora", "pm_alex"),
    "hi": ("hf_alpha", "hm_omega"),
    "zh": ("zf_xiaobei", "zm_yunjian"),
}
MODEL = "kokoro"
MAX_FILE = 1_000_000  # bytes


def check(inputs, cwd):
    """Returns (voice, speed, output path, lang or None) or raises Failure (told to the user, exit_code 1)."""
    lang = inputs.get("lang") or None
    if lang is not None and lang not in VOICES_BY_LANG:
        raise Failure(f"lang must be one of {', '.join(VOICES_BY_LANG)}")
    voices = VOICES_BY_LANG[lang or "en"]
    voice = inputs.get("voice") or voices[0]
    if voice not in voices:
        raise Failure(f"voice must be one of {', '.join(voices)}" + (f" for lang {lang}" if lang else ""))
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
    return voice, speed, path, lang
