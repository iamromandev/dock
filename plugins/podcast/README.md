# dev.dock.podcast

Turns a text, Markdown or subtitle file into a short two-host spoken conversation. The local model (through `dev.dock.llm`) writes the script, the narrate server (`dev.dock.narrate`) speaks it in two voices. Python standard library only.

## Use

```
dock podcast talk.srt [--length short|medium] [--voices A,B] [--music m.wav] [-o name.wav]
dock podcast --from-script talk.podcast.md [--voices A,B] [--music m.wav] [-o name.wav]
```

- `file`: a `.txt`, `.md`, `.srt` or `.vtt` file (any letter case) in the in folder (or the flow's work folder; the same goes for `--from-script` and `--music`), UTF-8, at most `DOCK_PODCAST_MAX_BYTES` bytes (default 1048576). Subtitles keep only their cue text. Exactly one of `file` and `--from-script` is required.
- `--length`: `short` (default; about 24 turns, 450 to 800 words) or `medium` (about 60 turns, 1200 to 1900 words).
- `--voices`: two different voices of `af_heart`, `af_bella`, `am_michael`, `am_fenrir` for host A and host B. Default `af_heart,am_michael`.
- `--from-script`: a script file (`.md`) in the in folder, read with the same rules and size limit as `file`, in the format the plugin saves: a `# Podcast: title` line, then any number of blank lines, then one `A: text` or `B: text` line per turn. It is read strictly: the title line must be the first line, and any other line that is not blank and not a turn (a lead-in, a code fence) fails as `format` with its line number (the line is never quoted). It must start with A, have at least one turn for each host, no turn over 400 characters and no control or zero-width characters, and each turn needs a letter or digit. There is no word-count range, but a script has at most 200 turns (`MAX_SCRIPT_TURNS`) and 2500 words (`MAX_SCRIPT_WORDS`), checked before any narrate call. No model call is made and no script file is written: the turns are voiced as they are. The WAV is named after the script without a trailing `.podcast`, then `.podcast.wav` (`talk.podcast.md` gives `talk.podcast.wav`). `--length` is refused with it. A script that breaks a rule fails naming the rule, never quoting the script.
- `--music`: a WAV file, with the same rules as `dock video --music` (a regular file only, so no symlink, FIFO or device; in the in folder or the flow's work folder; at most 64 MB; 1 or 2 channels, 8000-192000 Hz, 8 to 32 bits per sample; real audio, so a header that claims more audio than the file holds is refused). It is checked before any model or narrate call. The music plays alone for 5 s, then the conversation starts, and 4 s of music remain after the last turn; the track loops to fill that time, fades in over 1 s and out over the last 3 s, and sits under the voices at a fixed gain of 0.12. The mix is limited to 0.95 (`alimiter=limit=0.95:level=0`, so the limiter does not raise the level) and written as the same 16-bit mono 24 kHz WAV, so the file is 9 s longer than without music. During the mix a temporary `.podcast-*` folder holds the work files in the output folder; it is always removed, also after a failure or a cancel. Without `--music` nothing changes and ffmpeg is not run.
- `--output` / `-o`: a plain file name; `.wav` is added when missing. Default `<name>.podcast.wav`. Existing files are never replaced.

The model first writes key points (one call per chunk; for several chunks the answers are merged in rounds, each merge call getting as many answers as fit the model's context, at most 5 rounds). A source that makes more than 100 chunks (`MAX_CHUNKS`, about 2 million characters of text; the default size limit is 1 MiB) is refused before any model call with a message naming the limit. The key points must not be empty. Then the model writes the dialogue in the format `A: text` / `B: text`. A script that breaks a rule (format, including control characters and turns without a letter or digit; one host; balance, meaning each host needs at least a third of the turns; a turn over 400 characters; too short; too long) is asked for once more; a second failure fails the run. The script is saved as `<name>.podcast.md` before any audio is made and is kept when the voicing fails or is cancelled. Turns are spoken in order with 0.4 s of silence between them and joined into one 16-bit mono 24 kHz WAV.

Result: `{"exit_code": 0, "outputs": {"files": [wav, script], "seconds": n}}` (`files` is `[wav]` with `--from-script`; `seconds` is the real length of the WAV, intro and outro included with `--music`). Error messages never quote the source or the script.

## Setup

Needs the `dev.dock.llm` plugin and the narrate server. `DOCK_NARRATE_URL` (default `http://host.docker.internal:7861`) and `DOCK_NARRATE_MODEL` (must be `kokoro`) are read from the environment.

Permissions: `llm`, `network`, `fs:read:in`, `fs:write:cwd`.

## Develop

```
make podcast-install
make podcast-test    # no Ollama, Docker, GPU or narrate server needed
make podcast-check
```
