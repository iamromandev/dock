# AGENTS.md

Instructions for coding agents working in this repo. An `AGENTS.md` inside an app, package or plugin overrides this
one for the files under it.

## Project overview

dock is a small CLI host. Every feature is an out-of-process plugin, which can be written in any language and runs in
a container. The host never loads plugin code: it starts the plugin and talks JSON-RPC 2.0 over stdin and stdout, as
`protocol/PROTOCOL.md` defines. That file is the contract every host and plugin follows.

Apps and packages:

- `apps/cli/`: the Python host (`dock` command, moon project `cli`). Its code is in `src/`, with subfolders
  `commands`, `config`, `terminal`, `ui` and `util`.
- `apps/server/`: a localhost WebSocket host for plugins (`server`; see `apps/server/docs/SERVER_PROTOCOL.md`).
- `apps/cross/`: a Kotlin Multiplatform desktop client for the server (`cross`, Gradle, Java 25).
- `packages/py/hostkit/`: the host core shared by the CLI and the server (`hostkit`).
- `packages/py/plugkit/`: the kit Python plugins use (`plugkit`): stdio loop, cancel, files, network, `llm.chat`. It
  uses the standard library only.

Everything else:

- `plugins/<name>/`: one container plugin per folder. Each holds `plugin.toml`, `src/main.py`, `tests/`, a
  `Dockerfile` and `moon.yml`. Some have a `server/`, a host-side model or player server the plugin calls.
- `protocol/`: `PROTOCOL.md`, the JSON schema, fixtures and the conformance checker (moon project `protocol`).
- `templates/`: built-in flow templates (`*.toml` with a `[template]` table).
- `docs/PLUGINS.md`: how to write a plugin. Read it before you add or change one.

Tooling: [moon](https://moonrepo.dev) runs every project's tasks (`apps/*`, `packages/py/*`, `plugins/*`,
`protocol`). The root `makefile` holds no logic: each target hands off to moon. Run `make help` to list the targets.

## Setup

- `proto install` installs moon, uv and Java at the versions in `.prototools`. Python 3.15.2 is pinned by
  `apps/cli/.python-version`, and uv installs it.
- Docker or Podman must be running: every plugin runs in a container, and the CLI tests need one.
- Once per clone: `make install-hooks` (installs pre-commit).
- `make cli-sync` installs the CLI's dependencies. `make cli-install` puts an editable `dock` on your PATH.

## Build, run and check

Project ids are `cli`, `server`, `cross`, `hostkit`, `plugkit`, `protocol` and the plugin names (`dm`, `web`,
`narrate`, …). The makefile has targets for `cli`, the plugins and `plugkit`. For `server`, `cross`, `hostkit` and
`protocol`, use moon directly (`moon run server:test`).

| What | Command |
|---|---|
| Lint with fixes, then type-check | `make <project>-check` (`ruff check --fix && ty check`) |
| Lint and type-check without fixing (CI) | `make <project>-check-ci` |
| Tests | `make <project>-test` (`uv run pytest`) |
| Run dock from the checkout | `make cli-run ARGS="plugin list"` |
| Start a plugin's host server | `make <name>-server` (for example `ocr`, `radio`, `transcribe`) |
| Every project at once | `make install`, `make check`, `make check-ci`, `make test` |
| Desktop client | `moon run cross:check`, `cross:test`, `cross:run` |

## Code style

**Python**
- ruff: line length 110 in every project, rules `E,W,F,I,UP,B,SIM,RUF`. There is no formatter, so `E501` is off.
- ty does the type checks. Its rules live in each project's `pyproject.toml` (`[tool.ty.rules]`), and every ignored
  rule has a comment saying what it hides. Keep that up when you add one.
- Plugin layout follows `docs/PLUGINS.md`:
  - `src/` is the import root, and there is no package named after the plugin.
  - `src/main.py` stays thin (imports, a command table, `rpc.run`).
  - Logic goes in the shared group folders: `commands/`, `clients/`, `text/`, `files/`, `work/`.
- A plugin's stdout carries protocol messages only; debug output goes to stderr. A plugin never touches the terminal:
  every user-facing message goes through the protocol's UI messages.
- Never create a `plugins/<name>/plugkit/` folder. It is git-ignored, and dock adds the kit at install. Plugins use
  `packages/py/plugkit` as an editable path dependency during development.
- To add a plugin, follow the "Start a new plugin" steps in `docs/PLUGINS.md`, and copy `moon.yml`, `pyproject.toml`
  and `ruff.toml` from a similar plugin.

## Testing

- To run one test: `cd plugins/<name> && uv run pytest tests/test_x.py -k name` (same pattern in `apps/cli`).
- The CLI tests (`make cli-test`) build plugin images and stop at once without Docker or Podman. Plugin and kit tests
  run in-process and need no container runtime.
- Plugin test rules, from `docs/PLUGINS.md`:
  - At most 100 tests per test folder.
  - Unit tests on the core, plus a few end-to-end tests that drive `src/main.py` over stdio.
  - Fake servers (a localhost HTTP server) and fake binaries (scripts on `PATH`). No Docker, GPU or model in unit
    tests.
  - No sleep-based races: wait on an event, a message or a join with a timeout.
- After changing `plugkit`, run every plugin's tests (they use the kit through the path dependency), then reinstall
  the plugins.
- CI (`.github/workflows/`) runs on pushes and PRs to `dev` and `main`. It lints, type-checks and tests
  `cli` and `hostkit` on Linux, lints and type-checks `dm`, and tests `plugkit` when it changes. It doesn't run the
  plugin tests, so run them locally.

## Commits and PRs

- Use Conventional Commits, mostly without a scope, in the imperative and lowercase:
  `feat: add the pdf plugin and a list input type for commands`,
  `fix: say when a plugin's own server is not approved`. Append `(#<issue>)` when there is one.
- `dev` is the default branch (`.moon/workspace.yml`).
- pre-commit runs `cli:check` and `dm:check` on staged files of those projects. Fix what it reports; never skip it
  with `--no-verify`.

## Security

- Plugins get the least access they need. Permissions (`network`, `llm`, `fs:write:cwd`, `fs:read:in`) are declared
  under `[capabilities]` in `plugin.toml`. `network` is all or nothing, so don't add it to call a model: use the
  `llm` permission and `llm.chat`. Only the `llm` plugin talks to Ollama.
- Host-side servers listen on `127.0.0.1` on `DOCK_SERVER_PORT` and see only a short allowlist of environment
  variables. A change to a server's `cmd`, `args` or `port` must be approved again.
- When reading a user's file, use plugkit's `files` helpers: they stay inside the in or work folder and follow no
  escaping links. Publish outputs through `Outputs`, which never replaces an existing file.
- Never commit `.env` or `.env.*` files (`.env.example` is the exception).

## Destructive commands

Ask before you run any of these:

- `dock clean` (weights, runs, logs, leftovers): it deletes Hugging Face cache revisions, container images and run
  folders.
- `dock flow rm --all` and `dock queue clear`.
- `docker image rm` or `podman image rm` on `dock/*` images.

`make clean` and `make <project>-clean` are safe: they remove only Python caches.
