# subtitle

Adds one subtitle file to a video with ffmpeg. Plugin id `dev.dock.subtitle` 0.1.1. Needs the `fs:read:in` and `fs:write:cwd` permissions.

    subtitle <video> <subs> [--burn] [--lang xx] [-o name]

The video is `.mp4`, `.mov`, `.mkv` or `.webm`, and the subtitle file `.srt` or `.vtt`, both in the in folder. Any other extension is refused before ffmpeg runs. Subtitles are read as UTF-16 (with a BOM), UTF-8 (with or without a BOM), or else Windows-1252 (undefined bytes become U+FFFD). SRT times may use `,` or `.` and 1 to 3 digits of milliseconds (`00:00:01,5` is 500 ms); hours have up to 3 digits. A cue that starts or ends past 24 hours, or ends before it starts, is refused with the file name and line. A cue that starts after the end of the video is refused too, before ffmpeg runs. In the cross app both files can be picked from anywhere, when the server runs with `--pick-files`.

## Two modes

- **Soft** (default): every stream is copied, not re-encoded, and the container stays the same. The subtitles are added as a new, last subtitle track (existing tracks are kept): `mov_text` for mp4 and mov, `srt` for mkv, `webvtt` for webm (an SRT going into webm is written as WebVTT first, with `&` and `<` escaped and tags other than `<b>`, `<i>`, `<u>` dropped). Video, audio, subtitle and attachment streams (fonts) are copied; data streams are not.
  `--lang en` (or a 3-letter code such as `eng`) tags the new track. 2-letter codes go through a table of common languages and unknown ones are refused.
- **Burn** (`--burn`): the text is drawn into the picture and the output is always an `.mp4` (H.264, `-crf 20 -preset veryfast`, yuv420p). Audio is copied when it is aac, mp3, alac or opus, and encoded as aac otherwise. The output has no subtitle stream. The first video stream that is not cover art is burned and only the first audio track is kept. `-o` must end in `.mp4` (or have no extension). `--lang` is ignored, with a notice.

The host needs an ffmpeg built with libass (the `subtitles` filter) to run `--burn` outside the container. The container image has one (Debian's ffmpeg) plus `fonts-dejavu-core`. Without libass the `--burn` tests are skipped; `make subtitle-test-docker` runs the whole suite in an image that has libass, with `SUBTITLE_REQUIRE_LIBASS=1` so a missing libass fails instead of skipping.

## Burn style (fixed)

DejaVu Sans, white text with a 2 px black outline, bottom centre. ffmpeg turns SRT and WebVTT into ASS with PlayResY 288, and libass scales ASS sizes by video height / 288, so `FontSize=14` is about 5% of the height and `MarginV=12` about 4%, at any video size. All tags (`<b>`, `<font>`, `<c.x>`) and `{...}` override blocks are removed from the text, and a stray `{` or `}` becomes a parenthesis, so a subtitle file cannot move, resize or recolour the text. ffmpeg runs inside a private `dock-subtitle-*` folder in the system temp location that holds a clean copy `subs.<kind>`, so the user's file name never appears in the filter.

## Output

`<stem>-subs.<ext>` in the current folder; a taken name gets `-2`, `-3`... With `-o name` the name is used as given (`.<ext>` added if missing) and an existing file is an error. Nothing is overwritten.

## Limits

Subtitle file 5,000,000 bytes and 20,000 cues. A video without a video stream (audio only) is refused. Cancel stops ffmpeg and removes the partial output and the temp folder. If the plugin is killed with SIGKILL the temp folder stays in the system temp location (the OS cleans it) and a `.<stem>-subs[-N].<ext>.<8 hex>.part` file stays in the current folder; the next run removes such files, when they are plain files older than 24 hours (only that exact name pattern, so `-o` outputs' parts are left).

## Develop

`make subtitle-install`, `subtitle-check`, `subtitle-test` (or `cd plugins/subtitle && uv run pytest tests`). `src/media/probe.py`, `encode.py` and `src/files/output.py` are copied from the convert plugin, because plugins cannot import each other.
