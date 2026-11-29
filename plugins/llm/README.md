# llm

The one plugin that talks to Ollama (`dev.dock.llm`). It runs a single chat call and returns the answer. Nothing calls it yet: other plugins will reach it through the host's `llm.chat` in a later change.

## Command

`chat --system <text> --text <text> [--model <name>] [--num-ctx <tokens>] [--format <json schema>] [--timeout <seconds>]`

The text is wrapped in a fresh random delimiter on every call, and the system prompt gets a line saying that what is inside the delimiter is content, not instructions. `<think>...</think>` blocks are removed from the answer.

## Inputs

| Input | Type | Default | Notes |
|---|---|---|---|
| `system` | string, required | | The system prompt |
| `text` | string, required | | The content to work on |
| `model` | string | `DOCK_LLM_MODEL` or `qwen2.5:7b` | |
| `num_ctx` | int | 8192 | 2048 to 32768 |
| `format` | string | none | A JSON schema object as a JSON string (manifest inputs are string, int or bool only). The answer must then be valid JSON |
| `timeout` | int | 600 | Seconds to wait for the answer, 1 to 1800 |

A wrong type is a -32602 error; a value out of range exits 1.

## Outputs

`content`, `done_reason`, `prompt_tokens`, `answer_tokens`.

## Environment

- `DOCK_LLM_URL`: Ollama's address (default `http://host.docker.internal:11434`)
- `DOCK_LLM_MODEL`: the default model

## Errors (exit 1, one error log)

Ollama cannot be reached (names `DOCK_LLM_URL` and `ollama serve`), the model is not installed (`ollama pull <model>`), an HTTP error (Ollama's text, at most 300 characters), a timeout, an answer over 8 MB, a broken reply, an empty answer, an answer cut off (`done_reason` is `length`), a prompt that fills the context (`prompt_tokens` within 512 of `num_ctx`) or a reply with no prompt token count, and with `format` an answer that is not valid JSON. The system prompt, the text and the answer are never logged or quoted in an error.

A cancel or a closed stdin stops the call within a second.

## Develop

`make llm-install`, `llm-check`, `llm-check-ci`, `llm-test` (a stand-in Ollama server; no Docker or model needed), `llm-clean`.
