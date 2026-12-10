# lipsync

Redraws one speaker's mouth in a video so it matches a new audio track (a dub or a re-recorded voiceover), then writes the video with that audio. Plugin id `dev.dock.lipsync` 0.1.0. Needs the `network`, `fs:read:in` and `fs:write:cwd` permissions and the MuseTalk server (`DOCK_LIPSYNC_URL`, port 7869).

    lipsync <video> --audio <file> [-o name]

The video is `.mp4`, `.mov`, `.mkv` or `.webm` and the audio a common audio (or video) file, both in the in folder. The result is `<stem>.lipsync.<ext>` in the current folder, in the container of the input, with the given audio as its only soundtrack. If the name is taken the run writes `<stem>.lipsync-2.<ext>` and so on; nothing is ever overwritten. `-o name` uses that name.

    lipsync talk.mp4 --audio spanish.wav            # talk.lipsync.mp4
    lipsync talk.mp4 --audio take2.m4a -o final     # final.mp4

In a flow, a step is `plugin = "dev.dock.lipsync"`, `command = "lipsync"`, `inputs = { video = "...", audio = "..." }`; the output path is `{steps.N.file}`.

## Responsible use

Only alter footage you have the right to alter: your own, or with the permission of the people in it. Changing what someone appears to say can mislead; do not use it to put words in a real person's mouth. The result is always tagged as AI-altered: the container comment (and for mkv and webm the video stream's) says `lip-synced by dock (MuseTalk) — AI-altered video`. The tag is written on every run and there is no option to turn it off.

## How it works

1. ffmpeg decodes the video to 25 fps JPEG frames (a rotated video is turned upright; a variable frame rate is converted, with a warning). One decoder runs for the whole video and is read chunk by chunk.
2. The audio is decoded to 16 kHz mono. Its length decides the output length: a longer audio holds the video's last frame (with a warning), a shorter one cuts the video.
3. Requests are cut by time (at most 10 s), by bytes (under the server's body limit) and by pixels (`MAX_PIXELS`, so a 4K request holds fewer frames). Each request carries 0.2 s of the neighbouring audio on both sides so chunk edges line up.
4. The client asks `/health` before each upload and waits (backoff, cancel-aware) while the server is busy; it does one chunk at a time.
5. Each answered frame is encoded at once (H.264 CRF 18, VP9 for webm). A frame in which no face was found stays exactly as it was; the run warns with the count, and stops if fewer than half of the frames have a face.
6. The audio is muxed in with the tag, into a hidden `.part` file that is linked to its name when done.

Progress is reported per chunk (`chunk 2 of 5 done (10.0 s)`) and on the progress bar.

## Output

Always 25 fps, at the video's displayed size (odd sides lose one pixel row or column). The length is the audio's length. Audio is AAC 192k (Opus 128k for webm).

## The server

`server/` is MuseTalk v1.5 behind a small HTTP API (`GET /health`, `POST /sync`), bound to 127.0.0.1 on port 7869. The host starts it from the `[server]` section of `plugin.toml` (start timeout 1800 s: the first start downloads the weights and builds the environment). The plugin reaches it at `http://host.docker.internal:7869`, or at `DOCK_LIPSYNC_URL`.

- Model: MuseTalk v1.5 (`TMElyralab/MuseTalk` at revision `b32b9e5e6dcb70f4c9206ca35d094a6e9eec5975`), with the sd-vae-ft-mse, Whisper tiny, face parsing, YuNet and 2D-FAN files, all pinned by revision and sha256. The table is in `server/README.md`.
- Weights: about 4 GB, downloaded once on the first start into `~/.cache/dock/lipsync` (`DOCK_LIPSYNC_CACHE` changes it). After that the server runs offline: a full cache makes no request. Leftover `.download` temp files older than an hour are deleted on start.
- Device: MPS fp16 when available, else CUDA fp16, else CPU fp32. `DOCK_LIPSYNC_DEVICE` (`cpu`, `mps`, `cuda`) and `DOCK_LIPSYNC_DTYPE` (`fp16`, `fp32`) override it.

## Timing

Measured for 10 s of 720p video: 272 s with MPS fp16 and 1336 s on CPU. Time grows with the length, so a 10-minute clip takes on the order of hours on a laptop; cancel stops it between chunks, or inside a chunk's wait.

## Limits

- The output is at most 10 minutes (the audio's length); a longer audio is refused before any work. The video itself may be longer: only the part the audio covers is used.
- At most 4K (3840x2160, in either orientation); larger is refused.
- One speaker: the face found in each frame is the one that is redrawn.
- Fewer than half of the frames with a face stops the run with an error.
- ffmpeg's mux stops after one hour.

## Memory

The plugin streams: it decodes one chunk, posts it, encodes the answer, and only then decodes the next, so memory does not grow with the video. A chunk is at most 250 frames and at most about 150 MB of JPEG; the sent copy and the answer are of the same size, the 16 kHz audio of 10 minutes is 19 MB, and the decoder and encoder are separate ffmpeg processes. A 1080p chunk (about 0.3 to 0.5 MB a frame, split by the pixel budget into requests of 144 frames) stays far under the 2 GB the spec allows (NFR5): the plugin itself peaks at a few hundred MB, and the server's own peak is about 1.2 GB on top of its models (see `server/src/wire.py`).

## Cancel and failure

On a cancel or a failure (server down or failing, ffmpeg fails, the video ends early) the decoder and encoder are killed, and the `.part` file and the temp folder are removed; nothing is left in the output folder. An unreachable server error names `DOCK_LIPSYNC_URL`.

## Weights from a paired machine

Part of the weights (the VAE, Whisper and face-detection files, about 490 MB; the unet, face-parsing and 2D-FAN files are converted on the first start, so each machine builds them itself) can come from another machine you paired with `dock mesh pair`, instead of the internet: run `dock mesh pull lipsync`, or let dock do it before the server starts (`[mesh] weights_timeout` in `config.toml`, seconds, `0` turns it off). The other machine must have turned sharing on with `dock mesh share weights on` and be running `dock mesh serve`. The files go to `DOCK_LIPSYNC_CACHE` (default `~/.cache/dock/lipsync`) and are checked against `weights.lock.json`.

## Tests

`uv run pytest` in this folder runs the tests with real ffmpeg and a stand-in server (skipped without ffmpeg and ffprobe). In `server/`, `uv run pytest` runs the HTTP and weight tests with a fake engine; the gated model test needs the real weights (see `server/README.md`).
