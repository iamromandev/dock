# music

Container plugin `dev.dock.music`: generates instrumental music (a WAV) from a text prompt with the host music server
(MusicGen-small on Apple MPS, which cannot run in a container) and writes it to the current folder.

## Install

```sh
dock plugin install plugins/music
```

## Start the server

dock starts it for you the first time you run `music` (after you approved `host:server` at install; the first start
loads the model, so it can take a few minutes). To run it yourself, see [server/README.md](server/README.md):

```sh
uv run --project plugins/music/server python plugins/music/server/src/serve.py
```

A server you start by hand on another port (`DOCK_MUSIC_PORT`) is not seen by dock: when `host:server` is granted, dock starts its own on the manifest port (7865).

## Use

```sh
dock music "calm piano, slow, warm" [--seconds 1-90] [--seed N] [-o name.wav]
```

Default length 30 s. The file is a 16-bit mono 32 kHz WAV. Without `-o` the name comes from the prompt
(`calm-piano-slow-warm.wav`, then `-2`, `-3` ... if it exists); `-o` must be a `.wav` name in the current folder that
does not exist yet. Generation takes about 3 s per second of music on a base M1 (30 s: about 90 s).

## Environment

- `DOCK_MUSIC_URL`: server address (default `http://host.docker.internal:7865`).

## Tests

```sh
cd plugins/music && uv run pytest && uv run ruff check && uv run ty check
```
