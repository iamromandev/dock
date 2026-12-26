# dev.dock.convert

Converts an audio or video file from the in folder with ffmpeg, inside the container, and writes a new file to the current folder.

## Use

```
dock convert <file> <to> [--start T] [--end T] [--size <height>p] [--quality low|medium|high] [-o name]
```

- `file`: in the in folder. In the cross app it can be picked from anywhere, when the server runs with `--pick-files`.
- `to`: an extension, with or without a leading dot, any case. Audio: `mp3 m4a aac wav flac ogg opus`. Video: `mp4 mkv webm mov`. And `gif`. Anything else is `unsupported target`.
- The file is probed first. Not audio or video is an error; a video or gif target needs a real video stream (cover art is audio-only). A video with an audio target writes audio only (first audio stream).
- `--start` / `--end`: `ss[.ms]`, `mm:ss` or `hh:mm:ss`. `--end` must be after `--start`, a start past the end is an error, an end past the end is clamped.
- `--size`: scales down to at most that height, even width, never up. Not for audio targets.
- `--quality` (default `medium`): mp3 128/192/256k, m4a and aac 96/160/256k, ogg q3/5/7, opus 64/96/160k, mp4/mov/mkv x264 crf 28/23/19 (aac 160k), webm vp9 crf 38/32/28 (opus). wav and flac are lossless and ignore it, with a note. A gif is 15 fps with a generated palette and a warning when over 60 s.
- Output: `<stem>.<to>`, or `-o name` (a plain name, `.<to>` added if missing). An existing file is never replaced: `-1`, `-2`, ... is used.
- Progress is a percentage of the expected length. The file is written as `.<name>.part` and renamed on success. A cancel stops ffmpeg (terminate, kill after 1 s) and removes it. A failure is `convert: ffmpeg failed: <last stderr line>`.

## Safety

No shell. ffmpeg and ffprobe run with `-nostdin` (ffmpeg) and `-protocol_whitelist file,pipe`, the argument list holds only paths and parsed numbers, and a playlist or concat file is refused.

| Env var | Default | Meaning |
|---|---|---|
| `DOCK_CONVERT_MAX_BYTES` | 4 GB | largest input |
| `DOCK_CONVERT_MAX_SECONDS` | 3600 | longest run in wall-clock seconds (not CPU time); ffmpeg is stopped after it |

## Tests

`uv run pytest tests` drives `src/main.py` over stdio and needs ffmpeg and ffprobe on PATH (the integration tests skip without them; the ogg one also needs libvorbis).
