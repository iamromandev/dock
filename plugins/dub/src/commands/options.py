"""The dub command's options: what `--to`, `--from` and `--voice` may be. The voice table is the narrate server's."""

import re

from plugkit import rpc
from plugkit.cancel import Failure

USAGE = -32602  # the host answers a usage error with this code, not a plain failure
VOICES = {
    "en": ("af_heart", "af_bella", "am_michael", "am_fenrir"),
    "es": ("ef_dora", "em_alex"),
    "fr": ("ff_siwis",),
    "it": ("if_sara", "im_nicola"),
    "pt": ("pf_dora", "pm_alex"),
    "hi": ("hf_alpha", "hm_omega"),
    "zh": ("zf_xiaobei", "zm_yunjian"),
}
DEFAULT_VOICE = {lang: voices[0] for lang, voices in VOICES.items()}


def usage(message):
    return Failure(message, USAGE)


def check(inputs):
    """(to, from or None, voice) of a request, the voice defaulting to the first of the `to` language. Raises a
    usage Failure."""
    to = rpc.require_str(inputs, "to")
    if to not in VOICES:
        raise usage(f"--to must be one of: {', '.join(VOICES)}")
    src = rpc.optional_str(inputs, "from") or None
    if src is not None and not re.fullmatch(r"[a-z]{2,8}", src):
        raise usage("--from must be a Whisper language code (2 to 8 lowercase letters) such as en")
    if src == to:
        raise usage("--from and --to are the same language")
    voice = rpc.optional_str(inputs, "voice") or DEFAULT_VOICE[to]
    if voice not in VOICES[to]:
        raise usage(f"--voice for {to} must be one of: {', '.join(VOICES[to])}")
    return to, src, voice
