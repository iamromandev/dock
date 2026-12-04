# dev.dock.video

Turns a scene file made by the `scene` plugin into a narrated slideshow MP4: a picture from the local image server and a voice from the local narrate server for each scene, joined by ffmpeg. Each picture stays on screen exactly as long as its narration. It is the last step of `story` -> `scene` -> `video`. Python standard library only, plus the kit; ffmpeg is in the plugin's image.

## Use

```
dock video fox.scenes.json [--voice V] [--size 1920x1080|1080x1920] [--quality fast|full] [--music file.wav] [-o name.mp4] [--max-seconds N]
```

- `file` (required): a version-1 scene file in the in folder (not a symlink, a regular file, at most `DOCK_VIDEO_MAX_BYTES` bytes, default 1 MB). It needs 1-20 scenes, each with a non-empty `narration` (at most 20,000 characters) and `image_prompt` (at most 2,000). Anything else is refused with the scene number and field, before any server is called.
- `--voice`: `af_heart` (default), `af_bella`, `am_michael` or `am_fenrir`.
- `--size`: `1920x1080` (default) or `1080x1920`.
- `--quality`: `fast` (default) renders the pictures at half size and ffmpeg scales them up: about 4x faster, slightly softer. `full` renders them at the full video size for full sharpness. The video is always exactly `--size`.
- `--music`: a WAV file (PCM; a regular file only, so no symlink, FIFO or device; in the in folder or the flow's work folder; at most 64 MB; 1 or 2 channels, 8000-192000 Hz, 8 to 32 bits per sample; with real audio in it, so a header that claims more audio than the file holds is refused). The file is read once and that copy is used. The mix is limited to 0.95 so loud music cannot clip mixed quietly under the narration. The level is fixed (gain 0.15), the track loops to fill the video, fades in over 1 s and out over the last 2 s (a third of the video each when it is under 3 s). Other formats such as MP3 are refused, before any server is called. The video is exactly as long as without music.
- `--output` / `-o`: a plain file name; `.mp4` is added when missing. Default `<stem>.mp4` (the stem of `fox.scenes.json` is `fox`). An existing file is never replaced (the run is refused). Saving needs hard-link support (`os.link`).
- `--max-seconds`: a positive integer; caps the total narration length of this run. It can only lower `DOCK_VIDEO_MAX_SECONDS` (default 1800), never raise it.

Result: `{"file": path, "scenes": n, "seconds": s}`, and the message "saved fox.mp4 (6 scenes, 1:42)".

## Servers that must be running

dock starts them automatically before the run: the plugin declares `uses_servers = ["dev.dock.image", "dev.dock.narrate"]`, so both plugins must be installed with their server approved (reinstall one to approve it, `dock plugin install <id>`); otherwise dock says what is missing and the run exits 1. If a server you pointed at with `DOCK_IMAGE_URL` or `DOCK_NARRATE_URL` is not reachable, the run fails with "image server not reachable at ...; start it with `dock image ...`" (the same for narrate) and writes nothing.

| Server | URL variable | Default |
|---|---|---|
| image | `DOCK_IMAGE_URL` | `http://host.docker.internal:7860` |
| narrate | `DOCK_NARRATE_URL` | `http://host.docker.internal:7861` |

`DOCK_IMAGE_MODEL` must be `z-image-turbo` and `DOCK_NARRATE_MODEL` must be `kokoro` when set.

## How it works

For each scene, in order: the narration is split into pieces of at most 400 characters (as narrate does), spoken, and joined into one clip; its length comes from the audio (a clip under 0.5 s is padded with silence). The run stops as soon as the narration so far is over `DOCK_VIDEO_MAX_SECONDS` (default 1800), before the next picture is requested. Then the picture is requested at the chosen size, with the seed of the first picture for every scene. The image server takes sides that are multiples of 16, so 1080 is requested as 1088 and ffmpeg scales and crops the picture to fill the frame.

Pictures and clips are written to a temporary folder (`.video-*` in the current folder, always removed). One ffmpeg run reads two concat lists (pictures with their durations, audio) and a `.srt` file, and writes H.264 (yuv420p, 30 fps), AAC and a `mov_text` subtitle track with one cue per scene, with faststart. ffmpeg runs without a shell and scene text never reaches its command line: it only goes through the subtitle file. The MP4 is written to a `.part` file and linked into place. A cancel stops the requests and ffmpeg and leaves no file. A hard kill (SIGKILL) skips the cleanup and can leave the `.video-*` folder, the `.part` file and ffmpeg behind.

Server answers are checked: the PNG must be the requested size, the audio must be non-empty 16-bit PCM. A bad answer fails with `scene N: ...`.

## Limits

Picture generation is slow (minutes per video); the bar shows "scene 3/6: picture" and a cancel ends the run. Permissions: `network`, `fs:read:in`, `fs:write:cwd`.
