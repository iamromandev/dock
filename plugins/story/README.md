# dev.dock.story

Writes a text story from a prompt with a local Ollama model (through `dev.dock.llm`) and saves it as a new Markdown file in the current folder. Text only. Python standard library only, plus the kit.

## Use

```
dock story write "a fox who learns to share" [--audience kids|adult] [--length short|medium|long] [-o name.md]
```

- `prompt` (required, at most 2000 characters).
- `--audience`: `kids` (default; gentle, no violence or sexual content) or `adult` (mature themes, no explicit sexual content).
- `--length`: `short` (about 300 words, default), `medium` (800), `long` (1500). A story outside the allowed range is still saved, with a warning.
- `--output` / `-o`: a plain file name ending in `.md`. Default `story-YYYYMMDD-HHMMSS.md`. An existing file is never replaced. Saving needs a filesystem with hard-link support (`os.link`).

The file holds `# <title>`, a blank line, then the story. Result: `{"exit_code": 0, "outputs": {"files": [path], "words": n}}`.

Errors: an invalid prompt or wrong input types are JSON-RPC errors (`-32602`). A bad audience, length or output name is logged as an error and the result is `{"exit_code": 1}`. Closing stdin during a run cancels it.

## Setup

The model call goes through the `dev.dock.llm` plugin, which must be installed (`dock plugin install plugins/llm`) and is configured with `DOCK_LLM_URL` and `DOCK_LLM_MODEL` (see its README). Run Ollama on the host and pull the model once: `ollama pull qwen2.5:7b`.

Breaking change: `DOCK_STORY_URL`, `DOCK_STORY_MODEL` and `DOCK_STORY_TIMEOUT` are gone; set `DOCK_LLM_URL` and `DOCK_LLM_MODEL` instead. The story is no longer streamed: the progress bar is a "writing" bar with no percentage, and a story cut off at the model's length limit now fails instead of being saved with a warning. Story no longer sends `num_predict` (it was twice the requested length), so a runaway answer is not capped by length: it runs until the context fills or llm's 600 s default timeout.

Permissions: `llm` (no network), `fs:write:cwd`.

## Develop

`make story-test`, `make story-check-ci` (the test driver answers `llm.chat`; no Docker, Ollama or llm plugin needed).
