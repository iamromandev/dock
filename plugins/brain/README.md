# dev.dock.brain

Turns a request into a flow (used by `dock do`) with a local Ollama model. Python standard library only; it is not on the plugin kit.

## Use

`plan <prompt> <catalog>`: the catalog is a JSON file of the installed plugins. Result: `{"exit_code": 0, "outputs": {}, "flow": {...}}`, or `{"exit_code": 1}` with an error logged when the model call fails, its answer is not JSON or the catalog cannot be read. A cancel is `-32800`.

## Setup

The model call is an `llm.chat` request to the host with the flow's JSON schema as `format`, answered by the `dev.dock.llm` plugin, which must be installed (`dock plugin install plugins/llm`) and is configured with `DOCK_LLM_URL` and `DOCK_LLM_MODEL` (see its README). Run Ollama on the host and pull the model once: `ollama pull qwen2.5:7b`.

Breaking change: `DOCK_BRAIN_URL` and `DOCK_BRAIN_MODEL` are gone; set `DOCK_LLM_URL` and `DOCK_LLM_MODEL` instead.

Permissions: `llm` (no network).

## Develop

`make brain-test`, `make brain-check-ci` (the test driver answers `llm.chat`; no Docker, Ollama or llm plugin needed).
