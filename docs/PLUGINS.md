# Writing a dock plugin

A plugin is a container that speaks the JSON-RPC protocol of [protocol/PROTOCOL.md](../protocol/PROTOCOL.md) over stdin and stdout. Python plugins share the kit `plugkit` (moon project `plugkit`, [packages/py/plugkit](../packages/py/plugkit)): the protocol loop, cancel, safe files and network plumbing. It is Python standard library only.

## Layout of a plugin

```
plugins/<name>/
  plugin.toml      the manifest; kit = "plugkit" at the top asks dock to add the kit
  src/             the import root: main.py plus the group folders below (no package named after the plugin)
    main.py        thin: imports, a command table, rpc.run (about 60 lines at most)
    <group>/       the plugin's own logic, one module per concern, only the groups it has modules for
  (no plugkit/ here: dock adds the kit when it installs the plugin)
  tests/           unit tests on src/, a few end-to-end tests over stdio, test_layout.py
  Dockerfile, moon.yml, pyproject.toml, ruff.toml, uv.lock, README.md
```

Modules go in these shared group folders (each has an `__init__.py` with a one-line docstring), imported as `from <group>.<module> import ...`:

| Group | Modules |
| --- | --- |
| `commands/` | run, check |
| `clients/` | client, fetch |
| `text/` | text, prompts, render, markdown, subs, fmt, names, view |
| `files/` | source, readers, writer, listing, media, wav, resume, target |
| `work/` | checker, progress, translate, rounds, seams, windows |

`src/main.py` holds no logic:

```python
from plugkit import rpc
from commands.run import greet

rpc.run({"greet": greet}, "greet", "greeting")

# a command: def greet(inputs: dict, ctx: rpc.Context) -> dict   (the outputs)
```

## Kit or plugin core

A piece belongs in the kit when it is protocol, cancel, file, network plumbing or env parsing and at least two plugins use it. Everything about the plugin's domain (formats, parsing, prompts, algorithms) belongs in its `src/` groups. Do not add a kit feature for one plugin.

Every kit module is optional: `rpc` imports only `ui` and `cancel`, never `net` or `files`, and the kit imports nothing outside the standard library (both are tested).

## Kit API

A command is `(inputs: dict, ctx: Context) -> dict`; the dict is sent as `{"exit_code": 0, "outputs": ...}`.

- `rpc.run(commands, name, label=None)`: serves `initialize`, `invoke`, `cancel` and `shutdown`. `name` is answered to `initialize` and is the progress bar id; `label` its label (default `name`). Closing stdin during an invoke cancels it. An unknown command is -32601.
- `rpc.Context`: `cwd` (absolute), `in_dir`, `work`, `call` (a `cancel.Call` for this invoke), `data_dir` (the plugin's private folder, kept between runs; `None` when the host gave none), `ask(method, params)` (a request to the host; waits for its result by id; `{"eof": True}` when stdin closes; an error answer raises `Failure`).
- `rpc.Failure(message, code=None)`: no code logs the message as an error and answers `{"exit_code": 1}`; a code (such as -32602) answers a JSON-RPC error. `rpc.Cancelled` answers -32800. Any other exception answers -32603.
- `rpc.require_str(inputs, name)`, `rpc.optional_str(inputs, name)`: -32602 when missing or not a string.
- `ui`: `say(level, text)`, `bar(percent, **extra)`, `table(id, title, columns, rows)`, `rows(id, columns, rows)` (rows for the plugin's list screen, see below), `notify(method, **params)`, `send(msg)`.
- `cancel`: `Call` (`register(sock)`, `track(proc)`, `stop()`, `cancelled()`; the lock is never held across I/O), `open_socket(host, port, call, timeout, read_timeout=None)`, `run_worker(target, args, call, name)` (runs in a thread, returns the result, raises `Cancelled` fast on a cancel).
- `files`: `resolve_source(name, in_dir, work, who)` (inside the in or work folder, regular file, no escaping link, no FIFO), `plain_name(name, what, max_bytes=200)`, `Outputs` (`check(targets)` before the work; `publish(files, call)` takes `(path, content)` pairs, content `str` (UTF-8) or `bytes` (as is), writes `.name.part` and links it, never replacing; `with Outputs() as out:` discards what the run made when the block raises, a cancel included).
- `llm`: `chat(ctx, system, text, *, model=None, num_ctx=None, format=None, timeout=None, image=None)` asks the model once through the host's `llm.chat` and returns `{content, done_reason, prompt_tokens, answer_tokens}`. `image` is the bytes of one JPEG, PNG or WEBP of at most 2,000,000 bytes and needs a vision model (`model="qwen2.5vl:7b"`); the answer then also holds `image: true`, and without it `chat` raises `llm.TooOld` (a `Failure`: this dock is too old to pass images on). A cancel (or the host going away) raises `Cancelled`; any error answer raises `Failure(message)`. The manifest needs the `llm` permission, and `dev.dock.llm` must be installed: a plugin never needs `network` to use a model.
- `net`: `check_url(base, var)`, `request(base, path, body, call, service=, var=, start=, read_timeout=, max_reply=, headers=None)` (`headers` are sent besides `Content-Type`) returns `(status, data)` and raises `Failure` with a message that names the service and how to start it.
- `env`: `positive_int(var, default)`.

## Asking the user to pick

Use `pick` when the user chooses any number of rows from a list the plugin found: files to remove, items to download.
A form cannot do this: it holds at most 32 fields with one choice each. For one choice out of a few, or a yes or no,
use `form` or `prompt_user`. The request, its limits (16 columns, 1,000 rows) and its answer are in
[protocol/PROTOCOL.md](../protocol/PROTOCOL.md), "Picks". The kit has no helper for it: call `ctx.ask("pick", {...})`.

The answer is `{"keys": [...]}`, which may be empty, or `{"eof": True}` when input has ended; treat the two apart.
A host that is too old to know `pick` answers `-32601`, so `ctx.ask` raises `rpc.HostError` with `host_code == -32601`.
The plugin must then do nothing the user did not choose: fail with a message that says to update dock. Never fall
back to acting on every row or on the rows it ticked itself.

## The llm permission

A plugin that needs a model answer declares `llm` in `[capabilities].permissions` and calls `plugkit.llm.chat`, which sends the `llm.chat` request (see [protocol/PROTOCOL.md](../protocol/PROTOCOL.md)). The host starts `dev.dock.llm`, the only plugin that talks to Ollama, and forwards its progress bar and logs. The plugin gets no network, no `DOCK_<NAME>_URL` or model setting: the user configures `DOCK_LLM_URL` and `DOCK_LLM_MODEL` once and installs `plugins/llm`. A plugin not on the kit sends the same request itself (brain does, in about 25 lines).

## A host-side server

A plugin that needs a program on the host declares `[server]` (`cmd`, `args`, `port`, and optionally `health`, default
`/health`, and `start_timeout`, default 60 s). dock starts it before a command when `GET <health>` on `127.0.0.1:<port>`
does not answer 200, but only after the user granted `host:server` for that exact command line and port (a typed yes;
`--yes` never grants it, and a change to `cmd`, `args` or `port` is asked again). The server gets `DOCK_SERVER_PORT`,
so read it first and keep your own variable as a fallback for a hand start, as `plugins/radio/server/src/serve.py`
does. It must listen on that port on `127.0.0.1` and answer `/health` with 200 when ready; the container side
(`DOCK_<NAME>_URL`) must default to the same port. The server sees only `PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`,
`TMPDIR`, `LC_*` and the `DOCK_*` names in the plugin's `[capabilities] env`: another variable has to be listed there
(and starts with `DOCK_`) or the server must not need it. Its log is `~/.dock/logs/<id>-server.log` and what dock started
is in `~/.dock/servers.json`. The shell stops the servers it started when it ends; a one-shot `dock <command>`
leaves its server running. `dock server list` and `dock server stop <id>` (in the shell `/servers`) manage them. See
the CLI README, "Plugin servers".

Set `local_only = true` in `[server]` (default `false`) for a server that must only ever work for the machine it runs
on, for example one that changes the user's files. `dock mesh serve` and `dock mesh use` then refuse the plugin, a
gateway that is already running stops connecting peers to it. Jobs from paired machines that run the plugin, as a
command or as a step of a flow, are refused, and so are jobs that run a plugin listing it in `uses_servers`: when the
job arrives, before it starts, and again in the job's own process before each plugin starts. On this machine other
plugins can still use the server, but never through a route: if one is set for its name, their runs stop with exit 1
until `dock mesh use <server> --local` removes it. Changing the key asks for no new approval. A dock from before this
key refuses to install the plugin (unknown key).

A plugin that calls other plugins' servers lists their ids in a top-level `uses_servers = ["dev.dock.image"]` (plugin ids, no duplicates, not its own). Before the plugin runs, dock starts those plugins' granted servers, in order, as for its own `[server]`. It asks for no new grant: a plugin that is not installed, has no server, or whose server was never approved stops the run with exit 1 and a `dock plugin install <id>` hint.

## A form for the cross app

The desktop client draws a plain form from a command's `inputs`: one field per input, named as the input. A plugin with
a list screen (below) gets that screen in place of its forms. An optional
`[commands.ui]` section, written under its `[[commands]]` entry, gives the form a title, a button text, labels, help,
groups and other widgets. Only the desktop client uses it; the CLI, flows and mesh jobs do not, and an older dock
ignores it. The rules are in [PROTOCOL.md](../protocol/PROTOCOL.md) under "Form hints". A mistake in the section fails
`dock plugin install` with a message that names the command and the field. A misspelt key is ignored without a message.
After a change, reinstall the plugin and restart the server.

A whole `plugin.toml` with a section:

```toml
id = "dev.example.poster"
version = "0.1.0"
api_version = "2"
description = "Draws a poster from a text"
kit = "plugkit"

[run]
container = { cmd = "python3", args = ["/plugin/main.py"] }

[[commands]]
name = "poster"
summary = "Draw a poster: poster <text> [--width N] [--style plain|bold]"
inputs = [
  { name = "text", type = "string", required = true },
  { name = "width", type = "int", flag = "--width", default = 1024 },
  { name = "style", type = "string", flag = "--style", default = "plain" },
  { name = "seed", type = "int", flag = "--seed" },
]

[commands.ui]
title = "Make a poster"   # the heading and the sidebar name
submit = "Draw"           # the button

[commands.ui.fields]
text = { label = "Text", help = "What the poster says.", widget = "multiline" }
width = { label = "Width", widget = "slider", min = 512, max = 2048, step = 64 }
style = { label = "Style", widget = "choice", choices = ["plain", "bold"] }
seed = { label = "Seed", group = "Advanced", min = 0 }
```

The limits, choices and defaults here are only what the form shows and checks: the CLI and flows do not read them, so
the plugin must check its inputs itself. Keep the two equal, and pin that with a test, as `plugins/image/tests/test_ui.py`
does. A declared `default` is sent to the plugin when the user changes nothing.

### Choosing files

`widget = "file"` on a `string` or `list` input lets the user choose the file, or several for a `list`, in the system's
file dialog. The input must have no `default`, and the plugin must have the permission `fs:read:in`. `accept` lists the
extensions that may be chosen, in lower case and without a dot; leave it out when the plugin's code has no such list.

```toml
id = "dev.example.lines"
version = "0.1.0"
api_version = "2"
description = "Counts the lines of subtitle files"
kit = "plugkit"

[run]
container = { cmd = "python3", args = ["/plugin/main.py"] }

[capabilities]
permissions = ["fs:read:in"]

[[commands]]
name = "count"
summary = "Count the lines of subtitle files: count <file>..."
inputs = [{ name = "files", type = "list", required = true }]

[commands.ui]
title = "Count subtitle lines"
submit = "Count"

[commands.ui.fields]
files = { label = "Subtitles", widget = "file", accept = ["srt", "vtt"] }
```

The plugin's code does not change. A picked file arrives like a file of the in folder: the input holds its name, and the
file is in `ctx.in_dir` under that name, so `files.resolve_source` finds it. Do not take the input for a path on the
host, and do not expect other files next to it. `fs:read:in` therefore also means that the files the user picks are given
to the plugin. The app picks files only for a server started with `--pick-files`; else the field is a box for the name of
a file in the in folder. The check of `accept` is the app's alone, so the plugin must check its files itself.

## A list screen for the cross app

A form suits a command that is filled in and run once. Use a list screen when the next click depends on the last result:
a search whose results are played or opened, a list of things with a button on each. An `[app]` section in `plugin.toml`
describes a search, filters, tabs with rows and buttons, and a status bar, and the desktop client draws it. No code of
the plugin runs in the app. Each click is a run of one command of the plugin, and the command sends what to show with
`ui.rows`. The CLI, flows and mesh jobs do not use the section. The keys and limits are in
[PROTOCOL.md](../protocol/PROTOCOL.md) under "List screens". A mistake in the section fails `dock plugin install` with a
message that names the place; a misspelt key is ignored without a message. After a change, reinstall the plugin and
restart the server.

A whole `plugin.toml` with a screen:

```toml
id = "dev.example.shelf"
version = "0.1.0"
api_version = "2"
description = "Finds the books in a folder and keeps a reading list"
kit = "plugkit"

[run]
container = { cmd = "python3", args = ["/plugin/main.py"] }

[capabilities]
permissions = ["fs:read:in"]

[[commands]]
name = "shelf"
summary = "Find books and keep a reading list: shelf find <words> [--author X] | list | add | remove | now | done"
inputs = [
  { name = "action", type = "string", required = true },
  { name = "words", type = "string" },
  { name = "author", type = "string", flag = "--author" },
  { name = "book", type = "string", flag = "--book" },  # the identity of one book
]

[app]
title = "Shelf"
screen = "list"
command = "shelf"
start = { action = "now" }  # run when the screen is first opened

[app.tables]
books = ["Id", "Title", "Author", "File"]
list = ["Id", "Title"]
now = ["Id", "Title"]
authors = ["Name"]

[app.search]
label = "Search books"
run = { action = "find", words = "{text}", author = "{author}" }

[app.filters.author]
label = "Author"
suggest = { table = "authors", column = "Name", run = { action = "authors" } }

[[app.tabs]]
title = "Books"
table = "books"
line = "{Title}"
detail = "{Author}"
hint = "Search for a book to start."  # before the first rows
empty = "No books found."             # when the rows are none
click = { open = "File" }
buttons = [{ label = "Add", run = { action = "add", book = "{Id}" } }]

[[app.tabs]]
title = "Reading list"
table = "list"
line = "{Title}"
empty = "The list is empty."
open_run = { action = "list" }  # run each time the tab is chosen
buttons = [{ label = "Remove", run = { action = "remove", book = "{Id}" } }]

[app.status]
table = "now"
line = "Reading: {Title}"
empty = "No book is open."
button = { label = "Done", run = { action = "done", book = "{Id}" } }
```

For the action `find` the command then sends the table `books`, with the columns as declared:

```python
ui.rows("books", ["Id", "Title", "Author", "File"], [[b.id, b.title, b.author, b.file] for b in found])
```

- **Rows carry identities, not positions.** An action must act on the item that its row shows, also after another client
  or a terminal has changed the list. Put an id in a column and take it back as an input; never act on "number 2". When
  the item is gone, fail with a message and do nothing else.
- **Send a table also when it has no rows.** The app keeps the latest rows of each table until new ones arrive, so a
  command that sends nothing leaves old rows on the screen. After a change, such as `add` or `remove`, send the changed
  table again.
- **The terminal output stays what it is.** A terminal prints nothing for `ui.rows`, so send the rows next to the
  `output`, `log` or `table` messages that the command has. The app shows none of its `output`, `table` or `panel`, and
  of its log lines only warnings and errors.
- A file that a click opens must lie in the in or out folder, and the plugin needs `fs:read:in` or `fs:write:cwd` for
  that folder. Send the file's name as it is: a relative one is looked up in the in folder and then in the out folder, and
  an absolute one must lie in one of them. A row whose file is not found there has no click.
- A message that breaks a limit, such as one of 1,001 rows or with a row that is too short, is dropped. Only the server
  checks it and says why, in the plugin's log file; a terminal ignores every `rows` message without a word.
- A run that loads suggestions may be cancelled at any moment, when the user starts something else, so it must not change
  anything.
- A command that stays open until the user ends it, such as a recording, asks a `prompt_user` question
  of the kind `button` ([PROTOCOL.md](../protocol/PROTOCOL.md), "Button questions"). The kit has no helper for it: call
  `ctx.ask("prompt_user", {...})`.

`plugins/radio`, `plugins/find` and `plugins/record` have such screens.

## Start a new plugin

1. Create `plugins/<name>/` with `plugin.toml`, `src/main.py`, the `src/<group>/` folders, `tests/` and the project files; copy `moon.yml`, `pyproject.toml` and `ruff.toml` from a similar plugin.
2. Add `kit = "plugkit"` at the top of `plugin.toml`, and in `pyproject.toml` `pythonpath = ["src"]` under `[tool.pytest.ini_options]` and the dev dependency `plugkit` with `[tool.uv.sources] plugkit = { path = "../../packages/py/plugkit", editable = true }`, then `uv lock`. Add `known-first-party = ["plugkit", "commands", "clients", "text", "files", "work"]` under `[lint.isort]` in `ruff.toml`. Do not create a `plugkit/` folder (it is git-ignored): dock adds it on install.
3. Dockerfile: `COPY plugin.toml /plugin/`, then `COPY src/ /plugin/` and `COPY plugkit/ /plugin/plugkit/` (a directory is copied by its contents, so each gets its own line).
4. `moon.yml`: put `src/**/*`, `plugin.toml`, `Dockerfile` and `/packages/py/plugkit/src/plugkit/**/*` in the `sources` file group, so changes (the kit's too) rerun the checks.
5. Write the tests, `make <name>-check` and `make <name>-test`.

## Changing the kit

Edit `packages/py/plugkit/src/plugkit/`. Run each plugin's tests (they use the kit through the path dependency), then reinstall the plugins so they get the new kit. A plugin that ships its own `plugkit/` folder is refused at install.

A plain `docker build plugins/<name>` no longer works, because the folder has no kit. `dock plugin install` and the conformance checker (`protocol`) stage the kit next to the plugin before they build.

## Test rules

- At most 100 tests per test folder.
- Unit tests on the core, plus a few end-to-end tests that drive `src/main.py` over stdio.
- Fakes for servers (a localhost HTTP server) and binaries (scripts on `PATH`); no Docker, GPU or model in unit tests.
- No sleep-based races: wait on an event, a message or a join with a timeout.

## Flow templates

A template is a flow TOML plus a `[template]` table; dock ships built-ins in `templates/` and reads yours from
`~/.dock/templates`. Example, `templates/reel.toml`:

```toml
[template]
description = "Short portrait reel: gentle background music, a short story, 5 illustrated scenes, a narrated 1080x1920 video with the music under the voice (3 min max)"
keywords = ["reel", "short", "shorts", "tiktok", "story video", "vertical video"]

[params.topic]
type = "string"
required = true

[[steps]]
plugin = "dev.dock.music"
command = "music"
inputs = { prompt = "gentle, calm instrumental background music, soft piano", seconds = 30 }

[[steps]]
plugin = "dev.dock.story"
command = "story"
inputs = { prompt = "{params.topic}", length = "short" }
# ... then scene (5 scenes) and video (file = the scene step's file, music = "{steps.1.file}",
# 1080x1920, max_seconds = 180)
```

Run it with `dock flow run reel topic="baby story"`, list templates with `dock flow list`. Only templates whose plugins
are all installed are offered to `dock do`. A template's description and keywords are sent to the brain's model, so only use templates you trust.

## Not yet on the kit

transcribe, summarize, translate, llm, story, image, music, narrate, ocr, radio, extract, convert, web, pdf, scene, video, find, picture, describe, similar, mac and record are on the kit. These plugins still carry their own copy of the plumbing and have no `plugkit/`: brain, dm. They move over one at a time.

## Kit renamed

The kit was renamed to `plugkit`. A manifest that still names the kit by its old name is refused: set `kit = "plugkit"` and reinstall the plugin. Plugins installed before the rename keep an old vendored folder until they are reinstalled.
