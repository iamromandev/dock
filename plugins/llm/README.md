# llm

The one plugin that talks to Ollama (`dev.dock.llm`). It runs a single chat call and returns the answer. Plugins do not run it themselves: they declare the `llm` permission and send the host's `llm.chat` request (`plugkit.llm.chat` in the kit), and the host starts this plugin for them. It is how translate, summarize, story and brain get their answers.

## Command

`chat --system <text> --text <text> [--model <name>] [--num-ctx <tokens>] [--format <json schema>] [--timeout <seconds>] [--image <base64>]`

The text is wrapped in a fresh random delimiter on every call, and the system prompt gets a line saying that what is inside the delimiter is content, not instructions. `<think>...</think>` blocks are removed from the answer.

With an image, the picture goes to the model with the text, the system prompt's line also covers text in the picture, and no progress bar is shown, so the caller's own stays.

## Inputs

| Input | Type | Default | Notes |
|---|---|---|---|
| `system` | string, required | | The system prompt |
| `text` | string, required | | The content to work on |
| `model` | string | `DOCK_LLM_MODEL` or `qwen2.5:7b` | |
| `num_ctx` | int | 8192 | 2048 to 32768 |
| `format` | string | none | A JSON schema object as a JSON string (manifest inputs are string, int or bool only). The answer must then be valid JSON |
| `timeout` | int | 600 | Seconds to wait for the answer, 1 to 1800 |
| `image` | string | none | Base64 of a JPEG, PNG or WEBP (the host allows at most 2,000,000 bytes). Needs a vision model, such as `qwen2.5vl:7b` |

A wrong type is a -32602 error; a value out of range exits 1.

## Outputs

`content`, `done_reason`, `prompt_tokens`, `answer_tokens`, and `image: true` for a call with an image.

## Environment

- `DOCK_LLM_URL`: Ollama's address (default `http://host.docker.internal:11434`)
- `DOCK_LLM_MODEL`: the default model

## Errors (exit 1, one error log)

Ollama cannot be reached (names `DOCK_LLM_URL` and `ollama serve`), the model is not installed (`ollama pull <model>`), a model that can't see images (for a call with one), an HTTP error (Ollama's text, at most 300 characters), a timeout, an answer over 8 MB, a broken reply, an empty answer, an answer cut off (`done_reason` is `length`), a prompt that fills the context (`prompt_tokens` within 512 of `num_ctx`) or a reply with no prompt token count, and with `format` an answer that is not valid JSON. The system prompt, the text, the image and the answer are never logged or quoted in an error.

A cancel or a closed stdin stops the call within a second.

## Use from a plugin

Install it once with `dock plugin install plugins/llm`. A plugin with the `llm` permission sends `llm.chat` with `system`, `text` and optionally `model`, `num_ctx`, `format` (a JSON object here, which the host turns into the string input above), `timeout` and `image`; the answer is the outputs above. The host runs one call at a time, forwards this plugin's progress bar and logs to the caller, and sends it `cancel` when the caller's run is cancelled. See [protocol/PROTOCOL.md](../../protocol/PROTOCOL.md#llmchat) and [docs/PLUGINS.md](../../docs/PLUGINS.md).

Permissions: `network`. llm is the only plugin with `network` for model calls; other plugins declare `llm` instead.

## Develop

`make llm-install`, `llm-check`, `llm-check-ci`, `llm-test` (a stand-in Ollama server; no Docker or model needed), `llm-clean`.
