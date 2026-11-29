# dev.dock.translate

Translates a text, Markdown or subtitle file into another language with a local Ollama model and saves the translation as a new file in the current folder. Python standard library only.

## Use

```
dock translate talk.srt --to German [--from English] [-o name.srt]
```

- `file` (required): a `.txt`, `.md`, `.srt` or `.vtt` file (any letter case) in the in folder, UTF-8 (a BOM is fine), at most `DOCK_TRANSLATE_MAX_BYTES` bytes. An empty file, or one with only whitespace, fails with `nothing to translate`.
- `--to` (required) and `--from`: a language name of letters, spaces and hyphens, at most 40 characters (for example `German` or `Brazilian Portuguese`). Without `--from` the model detects the source language.
- `--output` / `-o`: a plain file name that ends with the input's suffix. Default `<name>.<language>.<ext>`, for example `talk.german.srt` (the language in lower case, spaces and hyphens as one `-`, at most 20 characters). An existing file is never replaced. Saving needs a filesystem with hard-link support (`os.link`).

Result: `{"exit_code": 0, "outputs": {"files": [path], "units": n}}`, where `units` is the number of cues or chunks. The log says `translated N cues|chunks to <name>`, and a progress bar counts the same units.

## How the formats are kept

- **Subtitles (`.srt`, `.vtt`)**: only the text lines of a cue are translated. Each cue keeps its number or id line and its timing line byte for byte (VTT cue settings too), cue order, line endings (CRLF, LF or a mix) and the BOM. The WebVTT header and `NOTE`, `STYLE` and `REGION` blocks are copied untranslated. Cues without text are copied and never sent. Cues go to the model 40 at a time (fewer when their text would not fit one call) as `[[n]]` blocks separated by a blank line; the answer must hold exactly those numbers once each. A cue line that looks like `[[n]]` is escaped on the wire. A cue with a blank line inside is not valid, so the file is refused with `<name> is not a valid .srt/.vtt (cue N)`; so is a malformed timing line.
- **Markdown (`.md`)**: front matter, fenced (` ``` ` and `~~~`, also inside quotes and list items) and indented code blocks, inline code, link and image URLs, reference-definition URLs, autolinks and HTML tags are replaced by placeholders (`⟦n⟧`) before anything is sent, and put back byte for byte afterwards, so code and URLs never reach the model. Heading, list, quote and table marks stay in the text and the model is told to keep them. A `⟦n⟧` already in the file is masked too. The text is cut only at blank lines (at line starts inside a block too long for one call, so never inside a table row or list item line), never inside a placeholder; leading indentation, the blank lines between chunks and CRLF line endings are kept.
- **Plain text (`.txt`)**: cut into chunks and joined by a blank line. A final newline is kept.

## Limits and retry

Each call sends at most 12,000 characters or about 3,000 estimated tokens (1 per 4 ASCII characters, 1 per other character) of text, so the answer has room in the model's 8,192-token context. Longer texts are cut into chunks at paragraph breaks, then sentence ends, then spaces. The model is asked through `dev.dock.llm`, which fails the run instead of returning a cut-off answer or one whose prompt filled the context.

An answer that does not return the cue numbers (or Markdown placeholders) it was sent is asked for once more; a second miss fails with a message naming the batch (`cues 41–80`) or chunk. A single cue too long for one call fails with `cue N is too long to translate`.

## Errors

Wrong input types or a missing input are JSON-RPC errors (`-32602`), an unknown command is `-32601`, a cancel is `-32800` and an unexpected error is `-32603` (told by its type only). Anything else (bad language, file or name, a failed model call such as Ollama not running, a missing model or a timeout, a mismatched answer) is logged as an error and the result is `{"exit_code": 1}`; a model failure is reported with the `dev.dock.llm` message. Error messages never hold source or translated text. Closing stdin or a cancel stops the run within a second and leaves no file. The text is data for the model: instructions inside it are told to be ignored (`dev.dock.llm` wraps it in markers with a random nonce), which makes steering harder but does not prevent it.

## Setup

The model calls go through the `dev.dock.llm` plugin, which must be installed (`dock plugin install plugins/llm`) and is configured with `DOCK_LLM_URL` and `DOCK_LLM_MODEL` (see its README). Run Ollama on the host and pull the model once: `ollama pull qwen2.5:7b`.

Breaking change: `DOCK_TRANSLATE_URL` and `DOCK_TRANSLATE_MODEL` are gone; set `DOCK_LLM_URL` and `DOCK_LLM_MODEL` instead.

| Env var | Default |
|---|---|
| `DOCK_TRANSLATE_MAX_BYTES` | `5000000` |

Permissions: `llm` (no network), `fs:read:in`, `fs:write:cwd`.

## Develop

`make translate-test`, `make translate-check-ci` (tests answer the plugin's `llm.chat` requests from the test driver; no Docker, Ollama or llm plugin needed).
