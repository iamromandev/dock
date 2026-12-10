# dev.dock.narrate

Reads a text or Markdown file aloud and saves it as a new WAV file in the current folder. The speech comes from a local Kokoro server that runs on the host (see [server/README.md](server/README.md)); the plugin itself is Python standard library only.

## Use

```
dock narrate notes.md [--lang en|es|fr|it|pt|hi|zh] [--voice af_heart|af_bella|am_michael|am_fenrir] [--speed 0.5-2.0] [-o name.wav]
```

- `file` (required): a `.md` or `.txt` file (any case), resolved against the in folder (an absolute path stays absolute) and read only from inside it (symlinks that leave it are refused). At most 1,000,000 bytes, UTF-8.
- Markdown is reduced to speech: code blocks, tables, images, HTML tags, URLs and horizontal rules are dropped; link text, inline code words and headings are kept (a heading gets a final period if it has no punctuation). `.txt` is read as is. Nothing to read, or more than 20,000 characters after that, is an error.
- `--lang`: the language of the text. Without it the request is English and unchanged. Voices per language (the first is the default when `--voice` is not given):

  | `--lang` | Voices | Works |
  |---|---|---|
  | `en` | `af_heart`, `af_bella`, `am_michael`, `am_fenrir` | yes |
  | `es` | `ef_dora`, `em_alex` | yes |
  | `fr` | `ff_siwis` | yes |
  | `it` | `if_sara`, `im_nicola` | yes |
  | `pt` | `pf_dora`, `pm_alex` | yes |
  | `hi` | `hf_alpha`, `hm_omega` | yes |
  | `zh` | `zf_xiaobei`, `zm_yunjian` | yes |

  There is no `ja`: `misaki[ja]` needs MeCab (`fugashi` fails to build), so the plugin refuses it. `GET /health` on the server lists the languages it offers. Spike results: es, fr, it, pt and hi work through `misaki[en]` (its bundled espeak-ng; no system espeak-ng needed), zh through `misaki[zh]`.
- `--voice`: `af_heart` (default), `af_bella`, `am_michael`, `am_fenrir`, or a voice of the `--lang` language (see above). A voice that does not fit the language is refused.
- `--speed`: 0.5 to 2.0, default 1.0.
- `--output` / `-o`: a plain file name ending in `.wav`. Default `narrate-YYYYmmdd-HHMMSS.wav`. An existing file is never replaced. Saving needs a filesystem with hard-link support (`os.link`).

The text is split into chunks of at most 400 characters at sentence boundaries, sent to the server one by one, and the 24 kHz mono 16-bit audio is joined into one WAV. Progress is shown as a bar; the first request can take about 40 s while the server loads the model.

Result: `{"exit_code": 0, "outputs": {"files": [path], "seconds": n}}`.

Errors: wrong input types are JSON-RPC errors (`-32602`). A bad file, voice, speed or output name, an unreachable or failing server (a fixed message with the HTTP code, such as `refused the request (HTTP 503)`; the server's own error text is never shown), more audio than the limit (about 35 minutes), a `DOCK_NARRATE_URL` that is not a valid `http` URL (https is refused) and an unsupported answer (a sample rate other than 24000, broken audio) are logged as errors and the result is `{"exit_code": 1}`. A cancel, or closing stdin, during a run stops before the next chunk, aborts the request in flight, leaves no file and answers `-32800`. The WAV is written through a hidden temp file (`.name.wav.part`) and linked into place, so an existing file is never replaced.

## Setup

dock starts the server for you the first time you run `narrate` (after you approved `host:server` at install; log in
`~/.dock/logs/dev.dock.narrate-server.log`). To run it yourself on the host (Apple Silicon only):

```
uv run --project plugins/narrate/server python plugins/narrate/server/src/serve.py
```

A server you start by hand on another port (`DOCK_NARRATE_PORT`) is not seen by dock: when `host:server` is granted, dock starts its own on the manifest port (7861).

| Env var | Default |
|---|---|
| `DOCK_NARRATE_URL` | `http://host.docker.internal:7861` (http only; https is refused) |
| `DOCK_NARRATE_MODEL` | `kokoro` (the only value) |

Permissions: `network`, `fs:read:in`, `fs:write:cwd`.

## Weights from a paired machine

The model files (about 355 MB, the pinned revision) can come from another machine you paired with `dock mesh pair`, instead of the internet: run `dock mesh pull narrate`, or let dock do it before the server starts (`[mesh] weights_timeout` in `config.toml`, seconds, `0` turns it off). The other machine must have turned sharing on with `dock mesh share weights on` and be running `dock mesh serve`. Every file is checked against `weights.lock.json`. If you already have another revision of this model cached, the pinned one downloads once, unless a paired machine has it: then the automatic copy fills it in.

## Develop

`make narrate-test`, `make narrate-check-ci` (tests use a local stand-in server; no Docker, GPU or model needed). The server has its own tests: `uv run --project plugins/narrate/server pytest`.
