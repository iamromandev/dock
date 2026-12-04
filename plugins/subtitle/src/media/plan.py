"""The ffmpeg command lines for adding a subtitle file: pure, no I/O.

Burn style: ffmpeg turns SRT and WebVTT into ASS with PlayResY 288, and libass scales every ASS size by
video height / 288. So FontSize and MarginV are in 288-high units whatever the video size:
FontSize 14 is 14/288 = 4.9% of the height (about 5%), MarginV 12 is 4.2% from the bottom."""

import os

from media.probe import PROTOCOLS
from plugkit.cancel import Failure

USAGE = -32602  # the host answers a usage error with this code, not a plain failure

VIDEO_EXT = ("mp4", "mov", "mkv", "webm")
SUBS_EXT = ("srt", "vtt")
CODEC = {"mp4": "mov_text", "mov": "mov_text", "mkv": "srt", "webm": "webvtt"}
MUXER = {"mp4": "mp4", "mov": "mov", "mkv": "matroska", "webm": "webm"}
COPY_AUDIO = ("aac", "mp3", "alac", "opus")
FONT_SIZE, MARGIN_V = 14, 12  # in libass PlayResY=288 units, see above

LANGUAGES = {
    "ar": "ara", "bg": "bul", "ca": "cat", "cs": "ces", "da": "dan", "de": "deu", "el": "ell", "en": "eng",
    "es": "spa", "et": "est", "fa": "fas", "fi": "fin", "fr": "fra", "he": "heb", "hi": "hin", "hr": "hrv",
    "hu": "hun", "id": "ind", "it": "ita", "ja": "jpn", "ko": "kor", "lt": "lit", "lv": "lav", "nl": "nld",
    "no": "nor", "pl": "pol", "pt": "por", "ro": "ron", "ru": "rus", "sk": "slk", "sl": "slv", "sr": "srp",
    "sv": "swe", "th": "tha", "tr": "tur", "uk": "ukr", "vi": "vie", "zh": "zho",
}


def usage(message):
    return Failure(f"subtitle: {message}", USAGE)


def ext_of(name):
    return os.path.splitext(name)[1][1:].lower()


def check_names(video, subs):
    """(container, kind) from the two file names; Failure for any other extension."""
    container, kind = ext_of(video), ext_of(subs)
    if container not in VIDEO_EXT:
        raise usage(f"the video must be one of: {' '.join('.' + e for e in VIDEO_EXT)}")
    if kind not in SUBS_EXT:
        raise usage("the subtitle file must be .srt or .vtt")
    return container, kind


def check_burn_name(name):
    """--burn always writes an .mp4: an -o name with another extension is refused."""
    if name and ext_of(name) not in ("", "mp4"):
        raise usage("--burn writes .mp4; use -o name.mp4")


def language(text):
    """The ISO 639-2 code for --lang: a 3-letter code as given, a 2-letter one through LANGUAGES."""
    if not (text.isascii() and text.isalpha() and text.islower() and 2 <= len(text) <= 3):
        raise usage("--lang must be 2 or 3 lowercase letters, e.g. en or eng")
    if len(text) == 3:
        return text
    if text not in LANGUAGES:
        raise usage(f"--lang {text} is not a known 2-letter language code; use the 3-letter code")
    return LANGUAGES[text]


def head():
    return ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-protocol_whitelist", PROTOCOLS]


def tail(dst):
    return ["-progress", "pipe:1", "-nostats", "-y", dst]


def soft(src, subs, container, sub_count, lang, dst):
    """Copies video, audio, subtitle and attachment (font) streams and adds `subs` as the last subtitle track;
    `sub_count` is how many the input has. Data streams (timecode and the like) are not copied: containers differ in
    what they accept, and a data stream the output cannot hold would fail the mux."""
    argv = [*head(), "-i", src, "-i", subs, "-map", "0:v?", "-map", "0:a?", "-map", "0:s?", "-map", "0:t?", "-map", "1:0", "-c", "copy", f"-c:s:{sub_count}", CODEC[container]]
    if lang:
        argv += [f"-metadata:s:s:{sub_count}", f"language={lang}"]
    return [*argv, "-f", MUXER[container], *tail(dst)]


def burn(src, kind, audio_codec, dst, video_index):
    """Draws `subs.<kind>` into the picture. ffmpeg runs with cwd on the folder holding that file, so the filter
    holds no user path. Maps the video stream `video_index` (the first one that is not cover art) and only the first
    audio track; other audio tracks, subtitles and attachments are not kept."""
    style = (f"FontName=DejaVu Sans,FontSize={FONT_SIZE},PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
             f"BorderStyle=1,Outline=2,Alignment=2,MarginV={MARGIN_V}")
    argv = [*head(), "-i", src, "-map", f"0:{video_index}"]
    if audio_codec:
        argv += ["-map", "0:a:0?"]
    argv += ["-vf", f"subtitles=subs.{kind}:force_style='{style}'",
             "-c:v", "libx264", "-crf", "20", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
    if audio_codec:
        argv += ["-c:a", "copy" if audio_codec in COPY_AUDIO else "aac"]
    return [*argv, "-sn", "-f", "mp4", *tail(dst)]
