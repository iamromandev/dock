"""The ffmpeg command that cuts one vertical 1080x1920 clip out of a video."""

import functools
import subprocess

from media.probe import PROTOCOLS

WIDTH, HEIGHT = 1080, 1920
FONT_SIZE = 14
# libass scales ASS sizes by video height / 288 (PlayResY). MarginV=60 lifts the text's bottom edge 60/288 (21%) above
# the bottom, so it sits at about 79% of the height: in the lower third, clear of the screen edge and the app's buttons.
MARGIN_V = 60
STYLE = (f"FontName=DejaVu Sans,FontSize={FONT_SIZE},PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
         f"BorderStyle=1,Outline=2,Alignment=2,MarginV={MARGIN_V}")
# wider than 9:16: the middle, with an even width (also safe for a frame narrower than the crop); \, escapes the comma
CROP = rf"crop=min(iw\,trunc(ih*9/16/2)*2):ih,scale={WIDTH}:{HEIGHT},setsar=1"
# 9:16 or narrower: the whole picture scaled to fit, bars around it
FIT = (f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2,setsar=1")


@functools.cache
def has_subtitles_filter():
    """True when this ffmpeg has the `subtitles` filter (built with libass). Asked once."""
    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True, timeout=30,
                             stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return " subtitles " in out


def argv(video, start, dur, srt_name, src_w, src_h, out, video_index=None):
    """ffmpeg argv writing `out` as mp4. `srt_name` is a bare file name in ffmpeg's cwd (None: no captions), so no user
    text is in the filter. `video_index` is the stream index of the video to use (default: the first video stream)."""
    chain = CROP if src_w * 16 > src_h * 9 else FIT
    if srt_name:
        chain += f",subtitles={srt_name}:force_style='{STYLE}'"
    vmap = "0:v:0" if video_index is None else f"0:{video_index}"
    return ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-protocol_whitelist", PROTOCOLS,
            "-ss", f"{start:.3f}", "-t", f"{dur:.3f}", "-i", video, "-map", vmap, "-map", "0:a:0", "-vf", chain,
            "-c:v", "libx264", "-crf", "20", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
            "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", "-y", "-f", "mp4", out]
