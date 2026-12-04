# clip

Cuts the best moments of a video into short vertical clips. Plugin id `dev.dock.clip` 0.1.0. Needs the `llm`, `network`, `fs:read:in` and `fs:write:cwd` permissions and the `dev.dock.transcribe` (Whisper) server.

    clip <video> [--count N] [--no-captions]

The video is `.mp4`, `.mov`, `.mkv` or `.webm` in the in folder. `--count` is how many clips to make, 1 to 10 (default 3). `--no-captions` leaves the captions out.

## How moments are chosen

1. ffmpeg extracts the audio and the Whisper server transcribes it. Non-speech lines such as `[Music]` are dropped.
2. The local model gets the numbered lines and picks self-contained moments, each a first and last line, with a title and a reason.
3. The picks are made to fit: indices are clamped, and a moment is grown or shrunk by whole lines until it is **20 to 60 seconds** long. A moment that cannot fit is dropped, as are duplicates and overlaps. At most `--count` moments stay, the best ranked; they are cut in video order. When fewer than asked for are found, the run warns ("found 2 of 3 clips").

## The clips

Each moment becomes `<stem>-clip-<n>.mp4`: 1080x1920, H.264 (`-crf 20`, yuv420p) and AAC 160 kbit/s, faststart. A clip starts 0.2 s before its first line and ends 0.2 s after its last (kept inside the video).

- A source wider than 9:16 (16:9 and the like) is **cropped** to its middle, then scaled.
- A 9:16 or narrower source is **padded**: the whole picture is scaled to 1080 wide and black bars fill the rest.

## Captions

Captions are burned in by default, from the Whisper lines of the moment, with their times shifted so the clip starts at 0. DejaVu Sans, white with a 2 px black outline, bottom centre and lifted into the lower third (`MarginV=60` at libass's 288-high script, so the text sits at about 79% of the height). `{...}` override blocks and HTML-like tags in the text are removed and stray braces become parentheses, so a transcript cannot move, resize or recolour the captions. The caption file is written in a private `dock-clip-*` folder in the system temp location and ffmpeg runs there, so no file name or text is in the filter.

Burning needs an ffmpeg built with libass (the `subtitles` filter). The container image has one (Debian's ffmpeg) plus `fonts-dejavu-core`. On a host ffmpeg without libass use `--no-captions`; the caption tests are skipped there, and `make clip-test-docker` runs the whole suite in an image that has libass, with `CLIP_REQUIRE_LIBASS=1` so a missing libass fails instead of skipping.

## Limits

Captions need an ffmpeg built with libass; without it the run stops before transcribing and says to use `--no-captions`. A source narrower than 9:16 is scaled to fit with bars; a wider one is cropped in the middle. Rotation and non-square pixels are taken into account.

Known limit: the transcript times are taken from the extracted audio and applied to the video as they are, so a file whose audio starts noticeably later or earlier than its video (a non-zero stream `start_time`) gets clips and captions offset by that difference.

A video is at most 2 hours long and at least 20 seconds (the shortest clip). It needs a video and an audio stream and some speech.

## Output names and notes

The set is named by one base: the video's stem, or `<stem>-2`, `<stem>-3` and so on when any of `<base>-clip-1..N.mp4` or `<base>-clips.md` already exists. Nothing is ever overwritten; if a name is taken while the run goes on, that clip fails with "already exists" and the run says so.

`<base>-clips.md` lists the clips that were written:

    # Clips: talk.mp4
    1. **Title**, 00:00:00–00:01:00 (`talk-clip-1.mp4`)
       Why this moment works.

The times are those of the moment's first and last line in the source video.

## Cancel and failure

Each clip is written to a hidden `.part` file and linked to its name when done. On a cancel or a failure in clip N, the partial file and the temp folder are removed, the clips already finished stay, the notes list only those, and the run says which files were written before it stops.
