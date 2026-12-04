"""The music mix: the voices after an intro and before an outro, over a looped music bed. ffmpeg arguments only;
every input is opened through the PROTOCOLS whitelist (as in plugins/video/src/media/build.py), so a crafted file
list cannot reach the network."""

from audio import narrate

PROTOCOLS = "file,pipe"
INTRO = 5.0  # seconds of music before the voices
OUTRO = 4.0  # seconds of music after the voices
FADE_IN = 1.0
FADE_OUT = 3.0
MUSIC_GAIN = 0.12


def num(x):
    """A number as ffmpeg takes it: at most 3 decimals, no trailing zeros."""
    return f"{round(x, 3):.3f}".rstrip("0").rstrip(".")


def total(voices_seconds):
    return INTRO + voices_seconds + OUTRO


def graph(seconds):
    """The filter for a mix `seconds` long: voices delayed and padded, music faded, both mixed and limited."""
    return (f"[0:a]adelay={round(INTRO * 1000)}:all=1,apad=pad_dur={num(OUTRO)}[v];"
            f"[1:a]volume={num(MUSIC_GAIN)},afade=t=in:d={num(FADE_IN)},"
            f"afade=t=out:st={num(seconds - FADE_OUT)}:d={num(FADE_OUT)}[m];"
            "[v][m]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95:level=0[a]")


def ffmpeg_args(voices, music, seconds, dst):
    """One ffmpeg run: the voices WAV and the music WAV (looped) into a 16-bit mono WAV of `seconds` at `dst`."""
    return [
        "ffmpeg", "-nostdin", "-hide_banner", "-v", "error",
        "-protocol_whitelist", PROTOCOLS, "-i", voices,
        "-protocol_whitelist", PROTOCOLS, "-stream_loop", "-1", "-i", music,
        "-filter_complex", graph(seconds), "-map", "[a]", "-t", num(seconds),
        "-ac", "1", "-ar", str(narrate.SAMPLE_RATE), "-c:a", "pcm_s16le", "-f", "wav",
        "-progress", "pipe:1", "-nostats", "-y", dst,
    ]
