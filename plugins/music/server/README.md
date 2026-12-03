# dock music server

Host-side server that wraps MusicGen-small (`facebook/musicgen-small`, transformers + torch on Apple MPS, CPU
otherwise). MPS cannot run in a container; the music plugin calls it at `http://host.docker.internal:7865`.

## Start

```sh
uv run --project plugins/music/server python plugins/music/server/src/serve.py
```

Binds `127.0.0.1` only; port from `DOCK_SERVER_PORT` (set by dock) or `DOCK_MUSIC_PORT` (default 7865). The model
downloads from Hugging Face on the first request.

Tests (no torch call, no weights): `uv run --project plugins/music/server pytest`

## API

- `POST /generate` body `{"prompt","seconds","seed"|null}` (prompt 1-500 characters, seconds 1-90, body at most
  8 KiB, `Content-Type: application/json`, else 415; a `Host` other than `127.0.0.1`, `localhost` or
  `host.docker.internal` with the port gets 403; a stalled read times out after 30 s). 200 `application/x-ndjson`: `{"step":0,"steps":N}` at once (before
  any model work), one `{"step":n,"steps":N}` line per pass, then
  `{"audio":"<base64 int16 LE mono>","sample_rate":32000,"seed":S}`, or `{"error":str}`. Bad JSON or fields: 400.
  A failed write or a closed connection (checked before each pass) abandons the generation. A pass that gives less
  audio than needed, or a clip not exactly `seconds` long, is an `{"error"}` line.
- `GET /health` gives `{"ok":true,"models":["musicgen-small"]}`.

## Long clips

MusicGen is run in windows of at most 30 s. The first pass is text-only; each later pass continues from the last 10 s
of the audio so far and adds up to 20 new seconds (70 s: passes of 30, 20 and 20 new seconds).

## Spike findings (checked 2026-12)

- `torch==2.15.0`, `transformers==5.25.1` on Python 3.15.2, M1 16 GB.
- `MusicgenForConditionalGeneration.from_pretrained(...).to("mps")`; `generate(**inputs, max_new_tokens=secs*50,
  do_sample=True, guidance_scale=3.0)`; output `audio[0, 0]` at 32000 Hz.
- 30 s takes about 93 s and about 5 GB of MPS memory, so the cache is emptied after every request.
