"""Pure functions that build ffmpeg's inputs: the concat lists, the subtitle file and the argument list. Scene
text only ever goes into the .srt file, never into a list or an argument."""

PROTOCOLS = "file,pipe"  # the only protocols ffmpeg may open: a crafted list cannot reach the network
FPS = 30
MUSIC_GAIN = 0.15
FADE_IN = 1.0
FADE_OUT = 2.0


def concat_images(paths: list[str], durations: list[float]) -> str:
    """An ffconcat list showing each picture for its duration. The last file is listed again because the demuxer
    ignores the duration of the last entry. `paths` are our own file names (01.png), never input text."""
    lines = ["ffconcat version 1.0"]
    for path, seconds in zip(paths, durations, strict=True):
        lines += [f"file '{path}'", f"duration {seconds:.6f}"]
    lines.append(f"file '{paths[-1]}'")
    return "\n".join(lines) + "\n"


def concat_audio(paths: list[str]) -> str:
    """An ffconcat list playing the files one after another."""
    return "\n".join(["ffconcat version 1.0", *(f"file '{path}'" for path in paths)]) + "\n"


def stamp(seconds: float) -> str:
    millis = round(seconds * 1000)
    return f"{millis // 3_600_000:02d}:{millis // 60_000 % 60:02d}:{millis // 1000 % 60:02d},{millis % 1000:03d}"


# ffmpeg reads <b>, {\an8} and \N in subtitle text as markup; these lookalikes show as written instead
LOOKALIKES = str.maketrans({"<": "\u2039", "{": "\u2774", "\\": "\u29f5"})


def srt(cues: list[tuple[float, float, str]]) -> str:
    """A SubRip file, one cue per (start, end, text). A blank line inside a cue would end it, so runs of line breaks
    become a single one; the text is otherwise kept as it is."""
    blocks = []
    for number, (start, end, text) in enumerate(cues, 1):
        lines = [line.strip() for line in text.translate(LOOKALIKES).splitlines() if line.strip()]
        blocks.append(f"{number}\n{stamp(start)} --> {stamp(end)}\n" + "\n".join(lines) + "\n")
    return "\n".join(blocks)


def music_graph(seconds: float) -> str:
    """The filter that loops-fades the music (input 3) and mixes it under the narration (input 1). Short videos get
    fades of a third of their length."""
    fade_in, fade_out = (FADE_IN, FADE_OUT) if seconds >= 3 else (round(seconds / 3, 6), round(seconds / 3, 6))
    start = round(seconds - fade_out, 6)
    return (f"[3:a]volume={MUSIC_GAIN},afade=t=in:d={fade_in},afade=t=out:st={start}:d={fade_out}[m];"
            "[1:a][m]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]")


def ffmpeg_args(img_list: str, aud_list: str, srt_path: str, size: tuple[int, int], dst: str,
                music: str | None = None, seconds: float = 0.0) -> list[str]:
    """One ffmpeg run: the pictures (a list), the audio (a list) and the subtitles (a file) into an MP4 at `dst`.
    The picture is scaled to fill the frame and cropped, so a size rounded up for the image server loses no more
    than a few pixels at the edges. With `music` (our own file name), it is looped under the narration for the
    video's `seconds`."""
    width, height = size
    video = (f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={width}:{height},"
             f"fps={FPS},format=yuv420p")
    music_input = ["-protocol_whitelist", PROTOCOLS, "-stream_loop", "-1", "-i", music] if music else []
    mix = ["-filter_complex", music_graph(seconds)] if music else []
    return [
        "ffmpeg", "-nostdin", "-hide_banner", "-v", "error",
        "-protocol_whitelist", PROTOCOLS, "-f", "concat", "-safe", "1", "-i", img_list,
        "-protocol_whitelist", PROTOCOLS, "-f", "concat", "-safe", "1", "-i", aud_list,
        "-protocol_whitelist", PROTOCOLS, "-i", srt_path,
        *music_input, *mix,
        "-map", "0:v", "-map", "[a]" if music else "1:a", "-map", "2:s", "-vf", video,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-c:a", "aac", "-b:a", "128k", "-c:s", "mov_text",
        "-shortest", "-movflags", "+faststart", "-f", "mp4", "-progress", "pipe:1", "-nostats", "-y", dst,
    ]
