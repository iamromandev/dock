# dev.dock.dub

Re-voices a video of up to 30 minutes in another language. It transcribes the speech with the Whisper server (`dev.dock.transcribe`), translates each segment with the local model (`dev.dock.llm`), voices each line with the narrate server (`dev.dock.narrate`) so it fits its time slot (sped up by at most 1.4x), and mixes the new voice over the original audio turned down by 15 dB.

## Use

```
dock dub talk.mp4 --to es [--from en] [--voice ef_dora] [-o name]
```

- `--to`: one of `en es fr it pt hi zh` (required).
- `--from`: the spoken language as a Whisper code (2 to 8 lowercase letters, such as `en` or `yue`); detected when missing. It must differ from `--to`.
- `--voice`: a voice of the `--to` language (the first is the default): en `af_heart af_bella am_michael am_fenrir`, es `ef_dora em_alex`, fr `ff_siwis`, it `if_sara im_nicola`, pt `pf_dora pm_alex`, hi `hf_alpha hm_omega`, zh `zf_xiaobei zm_yunjian`.

## How it works

1. Checks the video before any server or model call: `.mp4`, `.mov`, `.mkv` or `.webm`, at most 30:00 long, with a video stream and an audio stream. Anything else fails with a clear message (a longer one says `<name> is MM:SS; dub handles up to 30:00`).
2. Sends the audio to the Whisper server (`dev.dock.transcribe`, `DOCK_TRANSCRIBE_URL`), with `--from` when given. It fails when the spoken language is the `--to` language, and with "no speech found" when there is nothing to dub (no file is written).
3. Translates the lines with the local model (`dev.dock.llm`, through the host).
4. Asks the narrate server (`GET /health`) before any work whether it can speak the `--to` language; if not, it fails with `the narrate server cannot speak <lang> (it offers: …)`.
5. Voices each line with the narrate server (`dev.dock.narrate`, `DOCK_NARRATE_URL`), in the voice you chose (default: the first voice of the `--to` language).
6. Mixes the clips over the original audio and writes `<name>-<to>.<ext>` (for example `talk-es.mp4`). A taken name gets `-2`, `-3` and so on; an existing `-o` name fails. A file is never overwritten.

Languages: en, es, fr, it, pt, hi, zh (narrate has no Japanese voice, so there is no `ja`).

### Timing

A segment's slot is the time from its start to its end. Each line starts at its segment's start and no line is ever moved. A line longer than its slot is sped up to fit, by at most 1.4x. What is still too long runs into the silence after it, up to the next segment's start; beyond that it overlaps the next line (the run says how many lines do). The last line is cut at the video's end, and the run says how many lines were cut off. A last segment shorter than 0.3 s is merged into the previous one.

### Mix

The original audio is turned down by 15 dB under the new voice, the clips are mixed without scaling and limited to avoid clipping. Each clip is sped up with one small ffmpeg call and placed at its start in one track as long as the video (about 173 MB of memory for 30 minutes), so the final ffmpeg command has two inputs however many lines there are. The video stream is copied, not re-encoded; the container is kept. Only the first audio track and the first video stream are kept; subtitle tracks and any other streams are dropped. The audio is AAC (160 kbit/s), except in a `.webm`, which cannot hold AAC: there it is Opus.

### Servers

Both servers must be running and approved for the plugin (`uses_servers` in `plugin.toml`): approve `dev.dock.transcribe` and `dev.dock.narrate` when dock asks, or start them as the error message says (`DOCK_TRANSCRIBE_URL` and `DOCK_NARRATE_URL` name them if they run elsewhere). If one is down the error names it.

### Temporary files

The voiced clips and the filter graph go in a folder `dock-dub-*` in the system temp location (`TMPDIR`), removed when the run ends, fails or is cancelled. The output is built as a `.part` file in the current folder and linked into place at the end. The filter graph holds no text of the video.

Permissions: `llm`, `network`, `fs:read:in`, `fs:write:cwd`. Env: `DOCK_TRANSCRIBE_URL`, `DOCK_NARRATE_URL`.

## Develop

`make dub-install`, `dub-check`, `dub-check-ci`, `dub-test`, `dub-clean` (or `cd plugins/dub && uv run pytest tests`).
