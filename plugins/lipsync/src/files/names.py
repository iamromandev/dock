"""Which files lipsync takes and where the result goes: <stem>.lipsync.<ext> in the out folder, never an existing file."""

import os

from plugkit import files
from plugkit.cancel import Failure

VIDEO = (".mp4", ".mov", ".mkv", ".webm")
AUDIO = (".wav", ".mp3", ".m4a", ".flac", ".ogg")
MAX_STEM_BYTES = (
    150  # leaves room for .lipsync-N, the extension and the .part name inside a 255-byte file name
)
USAGE = -32602


def extension(name, supported, kind):
    ext = os.path.splitext(name)[1].lower()
    if ext not in supported:
        raise Failure(
            f"lipsync takes {', '.join(supported)} {kind}, not {ext or 'a file without an extension'}", USAGE
        )
    return ext


def video_extension(name):
    """The lowercase extension of `name` if lipsync takes it as a video, else Failure listing the ones it does."""
    return extension(name, VIDEO, "videos")


def audio_extension(name):
    """The lowercase extension of `name` if lipsync takes it as audio, else Failure listing the ones it does."""
    return extension(name, AUDIO, "audio files")


def cut(stem):
    return stem.encode()[:MAX_STEM_BYTES].decode(errors="ignore") or "video"


def output(stem, ext, cwd, override=None):
    """The first free path for the result: `<stem>.lipsync<ext>`, then `<stem>.lipsync-2<ext>`... With `override` (the
    -o name) that name instead, given `ext` when it lacks it. The container is the input's, so another video
    extension on the name is refused."""
    if override:
        name = files.plain_name(override, "output")
        other = os.path.splitext(name)[1].lower()
        if not name.lower().endswith(ext) and other in VIDEO:
            raise Failure(f"the output name ends in {other}, but the result is {ext}", USAGE)
        if not name.lower().endswith(ext):
            name += ext
        base, ext = name[: -len(ext)], name[-len(ext) :]  # keeps the case the user wrote
        if not base:
            raise Failure(f"the output name needs a name before {ext}", USAGE)
    else:
        base = f"{cut(stem)}.lipsync"
    n = 1
    while True:
        path = os.path.join(cwd, f"{base}-{n}{ext}" if n > 1 else f"{base}{ext}")
        if not os.path.lexists(path):
            return path
        n += 1
