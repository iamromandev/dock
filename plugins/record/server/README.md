# record helper

The host side of the [record plugin](../README.md): a small HTTP API on `127.0.0.1:7871` (`DOCK_SERVER_PORT`) that records
the microphone with ffmpeg. macOS, Python 3.15.2, standard library only.

dock starts it with `server/start.sh`, which runs a bare Python. The first start may download Python. To start it by hand
from a checkout, name the data folder of the installed plugin, where it puts the token and the audio:

```sh
make record-server   # plugins/record/server/start.sh --data-dir ~/.dock/data/dev.dock.record (or under $DOCK_HOME)
```

## API

`GET /health` answers `{"ok": true}`. Every other request is a POST with a JSON body of at most 4 KB, holding exactly the
keys below, and the token in `X-Dock-Token`. A foreign `Host` or any `Origin` gets 403, a wrong token 401.

| Request | Answer |
|---|---|
| `/ready` `{"seconds": n}` (1 to 14400) | `{"mics": [{"id", "name", "default"}], "kept": [Kept]}` |
| `/mics` `{}` | `{"mics": [..]}`, also while one records |
| `/start` `{"mic": id, "seconds": n}` | `{"recording": id, "started", "until"}`: the microphone is on |
| `/state` `{"recording": id}` | `{"seconds", "ended": null, "limit", "silent", "lost" or "interrupted"}` |
| `/stop` `{"recording": id}` | `{"file", "seconds", "ended", "bytes", "whole"}`: the finished file is in the `audio` folder; `whole` is false when it has less than was recorded |
| `/leave` `{"recording": id}` | `{"kept": bool}`: ends it as interrupted |
| `/kept` `{}` | `{"kept": [{"recording", "started", "seconds"}], "busy"}`, oldest first. One that runs, or whose client asked `/state` in the last 10 s, is left out, and then `"busy"` is true |
| `/pack` `{"recording": id}` | as `/stop`, for a kept one |
| `/forget` `{"recording": id}` | `{}`: its files are deleted |

Errors are `{"error": reason}`: 400, 404, 409 while a recording runs, 410 for a recording or microphone that is not there
any more, 413, 500, 501 (not a Mac, or no ffmpeg) or 507 (too little room). Only one recording runs at a time.

## How a recording ends

ffmpeg writes small MP4 pieces to a pipe and the helper writes them to `<id>.part.m4a`, so a killed ffmpeg or helper leaves a
file that can be saved. Without its helper ffmpeg cannot write, and ends too; a
small guard process also ends it when it has nothing to write.

- `/stop` or `/leave`, or a signal to the helper;
- nobody asked `/state` for 10 seconds, sleep included: the command is gone (`interrupted`);
- the time limit (`limit`);
- only silence, or no sound at all, at the start (`silent`): deleted at once;
- no new sound data for 10 seconds, or ffmpeg failed (`lost`): the microphone was disconnected.

| Module | What it does |
|---|---|
| `serve.py` | HTTP, and the checks of `Host`, `Origin` and the token |
| `secret.py` | the token file |
| `recorder.py` | the one recording, and what ends it |
| `audio.py` | the audio folder: names, ages, room, finished files |
| `mics.py` | the list of microphones and the default |
| `programs.py` | where ffmpeg and ffprobe are |
| `errors.py` | refusals, and a log without names |

## Tests

`cd plugins/record/server && uv run pytest tests`, and `uv run ruff check && uv run ty check`. They use fake programs, and the real
ffmpeg with generated sound when it is installed. None opens a microphone. `tests/tone.py` starts the real helper with a
tone in place of the microphone, for a trial by hand.
