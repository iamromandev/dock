# denoise

Removes noise from speech in an audio or video file and levels its loudness. Plugin id `dev.dock.denoise` 0.1.0. Needs the `network`, `fs:read:in` and `fs:write:cwd` permissions and the DeepFilterNet server (`DOCK_DENOISE_URL`, port 7867).

    denoise <file> [--lufs -16] [--no-normalize] [-o name]

The file is `.wav`, `.mp3`, `.m4a`, `.flac`, `.ogg`, `.mp4`, `.mov`, `.mkv` or `.webm` in the in folder. `--lufs` sets the loudness target (-30 to -5, decimals allowed), `--no-normalize` skips leveling, `-o` names the output.

## How it works

1. ffmpeg extracts the first audio stream as 48 kHz float PCM (mono or stereo, as the source).
2. The audio is cut into chunks of at most 60 s that overlap by 1 s, and each chunk goes to the DeepFilterNet server.
3. The cleaned chunks are joined with an equal-power crossfade over the overlaps.
4. Loudness is leveled in two ffmpeg `loudnorm` passes (measure, then apply), and the result is encoded.
5. The output is written to a hidden `.part` file and linked to its name when done.

## The server

`server/` is a small stdlib HTTP server around DeepFilterNet3 (`GET /health`, `POST /denoise`). It binds 127.0.0.1 and listens on port 7867. The host starts it from the `[server]` section of `plugin.toml` (`uv run --project server python server/src/serve.py`, start timeout 600 s, since the first start builds the environment). The plugin reaches it at `http://host.docker.internal:7867`, or at `DOCK_DENOISE_URL`. See `server/README.md` for pinned versions and what was tried.

## Outputs and naming

`<stem>.clean.<ext>` in the current folder, in the same container as the input: WAV 24-bit, FLAC, MP3 192k, M4A (AAC 192k), OGG (Opus, else Vorbis). Always 48 kHz. If the name is taken the run writes `<stem>.clean-2.<ext>` and so on; nothing is ever overwritten. `-o name` uses that name (the extension is added if missing).

## Loudness

The default target is -16 LUFS integrated, true peak -1.5 dB, loudness range 11. `--lufs N` changes the target. With `--no-normalize` the loudness is not changed, but a limiter keeps the model's output from clipping. A silent file is left alone with a warning. When a plain gain cannot reach the target, loudnorm compresses the audio (dynamic mode) and the run warns. The run reports the loudness before and after.

## Video

`.mp4`, `.mov`, `.mkv` and `.webm` files keep their picture exactly: every video stream is copied, never re-encoded. The clean audio replaces the audio as the only audio track: AAC 192k for mp4, mov and mkv, Opus for webm. Metadata and chapters are kept, mp4 and mov get `-movflags +faststart`, and the container and extension stay the same.

- Sync: if the audio started late in the source (an offset between the audio and video start times), the clean audio is delayed by the same amount, so lips and sound stay together.
- The clean audio keeps the tags of the original audio track (language, title) and is the default audio track.
- Cover art (an attached picture) is kept. In `.mkv`, attachments such as fonts are kept too.
- Data tracks (timecode and the like) are dropped with a warning.

- Subtitles are copied when the container takes them: any in mkv, `mov_text` in mp4 and mov, `webvtt` in webm. Others are dropped with a warning instead of failing the run.
- Only the first audio track is cleaned; with more tracks the run warns that the others are dropped.
- A video with no audio stream is refused ("no audio stream"). A file with an audio name (such as `.m4a`) that holds a video stream is refused too.

## Limits

At most 2 hours of audio; a longer file is refused before any work. The extracted audio is held in memory as 32-bit floats (about 2.8 GB for 2 h of stereo at 48 kHz), and the chunks, the cleaned chunks and the joined audio exist at the same time for part of the run, so allow a few GB of free memory for the longest files. ffmpeg stops after one hour.

## Cancel and failure

On a cancel or a failure (the server is down, a chunk fails, ffmpeg fails) the `.part` file and the temp folder are removed and nothing is left in the output folder. An unreachable server error names `DOCK_DENOISE_URL`.

## Tests

`uv run pytest` in this folder runs the tests with real ffmpeg and a stand-in server (they are skipped without ffmpeg and ffprobe). In `server/`, `uv run pytest tests` runs the HTTP tests with a fake engine; `DENOISE_MODEL=1 uv run pytest tests` also runs `tests/test_engine.py` against the real DeepFilterNet3 model (needs macOS `say` and `afconvert`).
