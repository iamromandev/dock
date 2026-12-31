# dock plugin protocol — version 2

This file is the contract. Any program, in any language, that follows it is a
dock plugin. The host never loads plugin code; it starts the plugin as a child
process and talks to it over stdin/stdout.

## Framing

- JSON-RPC 2.0, one JSON object per line (newline-delimited), UTF-8.
- Plugin reads requests from **stdin**, writes responses/notifications to **stdout**.
- **stdout is reserved for protocol messages.** Anything else (debug prints,
  stack traces) goes to **stderr**; the host writes it to
  `$DOCK_HOME/logs/<plugin-id>.log`.
- The plugin never touches the terminal. All user-facing I/O goes through the
  `output`, `log`, `bar`, `table`, `panel`, `clear`, `rows`, `prompt_user`, `form` and `pick` messages, so the host owns the UI.


## Environment the host sets

| Variable           | Meaning                          |
|--------------------|----------------------------------|
| `DOCK_PLUGIN_ID`   | The plugin's id from its manifest |
| `DOCK_API_VERSION` | Protocol version (`2`)           |

The plugin runs in a container with `/plugin` as the working directory, so it can
find its own files. The user's directory arrives in `invoke.cwd`.

## Running in a container

Every plugin runs in a container. `[run]` must hold exactly one entry, `container`:

```toml
[run]
container = { cmd = "python3", args = ["/plugin/main.py"], dockerfile = "Dockerfile" }
```

`cmd` is required; `args` and `dockerfile` (relative to the plugin folder, must
stay inside it) are optional. Any other key in `[run]` (`any`, a platform name, `wasm`)
fails the install. The host builds an image from that Dockerfile, on first use or
with `dock plugin build <id>`, and runs `cmd` in it with
`<runtime> run -i --rm --pull never ...`; the Dockerfile should put the plugin folder at `/plugin`
(`COPY . /plugin`), which is also the working directory. The protocol is plain:
the plugin speaks JSON-RPC on stdin/stdout, and gets `DOCK_PLUGIN_ID` and `DOCK_API_VERSION`.

What the container gets:

- Environment: `LANG`, `TZ` (if the host has them), `HOME=/tmp` and those two ids, plus the image's own
  `PATH` (the host's `PATH` is not passed on).
- Files: a read-only root and a writable `/tmp`; `data_dir` is mounted read-write at the same path;
  `invoke.cwd` is mounted read-write at the same path only for plugins that declare `fs:write:cwd`.
  The host refuses to start such a plugin when the cwd is the filesystem root, the user's home directory,
  any folder above it, or the dock home or something above or inside it. A `data_dir` or cwd path that
  contains `:`, `,` or `"` is refused. `invoke.cwd` is the out folder: the one the user chose with `--out` or
  `[paths] out`, else the folder dock was started in.
- The in folder: only for plugins that declare `fs:read:in`, the folder the user chose with `--in` or `[paths] in`
  (default: the out folder) is mounted **read-only** at the same path, and `invoke.in_dir` names it. The same refusals
  as for the cwd apply (filesystem root, home directory, anything above it, the dock home), and the path is checked
  again at launch. If it is the cwd of a plugin that also has `fs:write:cwd`, the one read-write mount covers it;
  folders nested in each other are both mounted, the inner one after the outer. The read-only mount is recursive only on
  Docker 25+ with kernel 5.12+; on older systems submounts inside the in folder may stay writable.
- Picked files: a host may let the user pick files for one run (dock's server does, with `--pick-files`). A plugin
  with `fs:read:in` then gets exactly those files, each mounted **read-only** on its own in `/dock/in`, in place of
  the in folder, and `invoke.in_dir` is `/dock/in`: a folder of the container, which need not exist on the host. The
  inputs hold the files' names in it. A file keeps its name, but a later one with an equal name (ignoring case and
  Unicode form) gets `-2`, `-3` and so on before its extension. Other files, also those next to a picked one, are not
  visible, with one exception: a plugin with `fs:write:cwd` has the out folder, as in every run, and can **read and
  change everything in it**. That includes a picked file that lies there (read-only in `/dock/in`, but writable
  through the out folder) and, when the host has no separate in folder, the in folder's files, since the two are then
  one folder. dock never sends the plugin the path of a picked file's folder, but a plugin can find the file's full
  path in the container's mount table (`/proc/self/mountinfo`), as it can for the in and out folders. The files are
  checked again right before the container starts: when one is gone, or a link, a folder or a file of the dock home is
  in its place, the run fails and nothing is mounted.
- Network: none, unless the plugin declares the `network` permission. `network` is all or nothing: it is not limited
  to one endpoint. Model calls need no network: a plugin with the `llm` permission sends `llm.chat` and only
  `dev.dock.llm` reaches Ollama.
- Privileges: all capabilities dropped, `no-new-privileges`, run as the host user's uid:gid.

Permissions are `network`, `llm`, `fs:write:cwd` and `fs:read:in`, under `[capabilities] permissions`.
A plugin that needs more of the host's environment (say an API key) declares the
variable names in `[capabilities]`:

```toml
[capabilities]
env = ["MY_API_URL", "MY_API_KEY"]
```

Each declared name that is set on the host (even to the empty string) is passed
into the container as a bare `-e NAME`: the runtime client reads the value from
its own environment, so the value never appears on the command line (and so not
in the process list). Names that are not set on the host are not passed, and
nothing that is not declared gets in. Names must match `[A-Z_][A-Z0-9_]*` and may
not be one dock sets itself (`HOME`, `PATH`, `LANG`, `TZ`, `DOCK_PLUGIN_ID`,
`DOCK_API_VERSION`); `Manifest.load` rejects the manifest otherwise.
The `id` and `version` become the image tag `dock/<id>:<version>`, so they may only contain
letters, digits, `.`, `_` and `-`, and must not start with `.` or `-`. Installing a plugin copies its
whole folder, because the Dockerfile builds from the installed folder.

A manifest that uses a removed feature fails the install: `provides` and `requires` under `[capabilities]`,
`[capabilities].http`, the permission `network:listen`, `requires_permission` on a command and
`[lifecycle].provision`.

## Host → plugin requests

| Method        | Params                                        | Result                | Notes |
|---------------|-----------------------------------------------|-----------------------|-------|
| `initialize`  | `{api_version, host:{name,version}, data_dir}` | `{name, ...}`         | Always first. `data_dir` is a private, persistent folder for the plugin. |
| `invoke`      | `{command, args: [string], cwd, inputs?, work?}`| `{exit_code: int, ...}` | Run one command. The result may carry extra fields next to `exit_code`; `exit_code` stays required, and a host that does not know a field ignores it. The result may carry an optional `outputs` object of JSON values (for example `{"files": ["/w/a.zip"]}`), used by hosts that chain commands (flows) to pass one command's results to the next; a host that does not know it ignores it, and this is still protocol v2. A cancelled call always ends with `-32800`. `args` are the raw CLI args after the command name; the plugin may parse them, or use `inputs` (see Typed inputs). Resolve relative paths in `args` against `cwd` (the user's directory), not the plugin's own. |
| `shutdown`    | `{}`                                          | `{}`                  | Plugin must exit at once after replying, with code 0, without waiting for stdin to close, and must write nothing more to stdout. Host kills it after a timeout (the CLI waits 3 s; the conformance checker allows 5 s). |

## Host → plugin notifications

| Method   | Params | Notes |
|----------|--------|-------|
| `cancel` | `{}`   | User pressed Ctrl-C. Abort the running `invoke` and reply to it with error code `-32800`. A `cancel` that arrives while nothing is in flight must be ignored and must not affect later `invoke`s. A plugin that has not answered a few seconds after `cancel` (or after a second Ctrl-C) is killed by the host and started afresh on next use. |

## Plugin → host notifications

| Method   | Params                                          | Host behaviour |
|----------|-------------------------------------------------|----------------|
| `output` | `{text}`                                        | Written to stdout (include your own `\n`; partial text allows streaming). |
| `log`    | `{level, message}`                              | `debug` / `info` / `warn` / `error`, written to stderr. |
| `bar`    | `{id, label?, percent, message?, done?}`        | Creates or updates a progress bar. `percent` is 0-100, or `null` when unknown. `done: true` marks it finished. |
| `table`  | `{id, columns, rows, title?}`                   | Creates a table, or replaces its contents. `columns` is a list of strings, `rows` a list of lists of strings or numbers. |
| `panel`  | `{id, items, title?}`                           | Creates a key-value panel, or replaces its contents. `items` is a list of `[key, value]` pairs (strings or numbers). |
| `clear`  | `{id, kind}`                                    | Removes a live area. `kind` is `bar`, `table` or `panel`. |
| `rows`   | `{id, columns, rows}`                           | Rows for the plugin's list screen in a graphical client, see "Rows". |

A notification the host does not know, such as the `progress` of version 1, is ignored and logged to the plugin's
log file as `[unknown notification] <method>`.

### Live areas

`bar`, `table` and `panel` describe *live areas*. An area is identified by its `id` and its kind: the same `id`
used for two kinds makes two areas. Sending a message for an existing area replaces its contents; sending one for an
`id` that was cleared creates a new area. A `clear` for an unknown area is ignored. Areas belong to one `invoke`:
when it ends (success, error or cancel) the host shows their final state and forgets them.

- `percent` outside 0-100 is clamped; `NaN` counts as `null`.
- A bar with `percent: null` shows an activity marker instead of a bar; marked `done` it shows `done`.
- `label` and `message` are optional strings, empty by default. `title` is an optional string.
- Output written during an `invoke` (`output`, `log`) appears above the live areas. The areas' final state is written
  when the `invoke` ends, so in live mode a line such as dm's `saved ...` comes before the final panel and table
  in the scrollback, and in plain mode the areas print after it.
- The host does not limit how often an area is updated; a plugin should keep to about 5 updates a second for each
  area. dm does: a bar, panel or table of a torrent run changes at most every 0.2 s. The one exemption is the
  final update of a run (the closing `done` bars and the last panel and table), which is sent at once whatever
  the cap says, so that the last numbers on screen are the true ones.

### Rows

`rows` carries the data of one table of a list screen (see "List screens"). A host without such a screen, such as the
terminal, a flow or a mesh job, ignores it: it shows nothing and logs nothing. An older host logs it as an unknown
notification. It opens no live area, so it does not count towards their limit and `clear` does not apply to it.

| Part      | Rule |
|-----------|------|
| `id`      | string of 1 to 64 characters, without control or format characters: the table's name in `[app.tables]` |
| `columns` | at most 64 strings, unique and not empty, also after cleaning (see "Text the host shows") |
| `rows`    | at most 1,000 lists, each with exactly one string or number per column |

A client shows the rows of a table only when `columns` are exactly those declared for it, in that order, and ignores a
table that is not declared. The latest rows of a table replace the earlier ones and stay after the run has ended, so a
plugin sends a table also when it has no rows.

## Plugin → host requests

| Method        | Params            | Result                           |
|---------------|-------------------|----------------------------------|
| `prompt_user` | `{prompt, kind?, label?, message?, elapsed?, cancel?}` | `{text}` or `{eof: true}` when input has ended |
| `form`        | `{title?, fields}` | `{values: {name: value}}` or `{eof: true}` when input has ended |
| `pick`        | `{title?, columns, rows}` | `{keys: [key]}` or `{eof: true}` when input has ended |
| `llm.chat`    | `{system, text, model?, num_ctx?, format?, timeout?, image?}` | `{content, done_reason, prompt_tokens, answer_tokens, image?}` |

Any other request from a plugin (`call` and `http` included), and `llm.chat` from a plugin without the `llm`
permission, is answered with error `-32601`.

`kind` is optional. `"confirm"` marks a yes or no question. A host that shows it as two buttons answers `y` or `n`; any
other host passes on what the user typed, an empty text included. So a plugin must take `y` and `yes` as a yes and
everything else as a no. `"button"` marks a question that one button answers, see "Button questions". Any other `kind`
counts as absent, and a host that does not know `kind` ignores it.

`pick` and `kind` are additive in version 2: a host that does not know `pick` answers it with `-32601`.

### Button questions

With `kind: "button"` a graphical client shows one button and Cancel in place of a text box. The answer to the button is
`{text: ""}`, which is what Enter gives in a terminal. A host that does not know the kind, the terminal among them, shows
`prompt` as usual, so the plugin accepts the same answers as without it.

| Param     | Rule |
|-----------|------|
| `label`   | the button's text: 1 to 64 characters, not only whitespace |
| `message` | optional, at most 300 characters: shown in place of `prompt` |
| `elapsed` | optional number from 0 to 864000: the seconds that have already passed |
| `cancel`  | optional, at most 300 characters: what Cancel does |

A wrong part never fails the question. With a missing or wrong `label`, or a wrong `elapsed`, it is a plain question. A
wrong `message` or `cancel` is left out.

Cancel cancels the run. Without `elapsed` the client asks in a dialog. With `elapsed`, a list screen shows a bar with a
clock that counts on from there, and Cancel first asks, with the text of `cancel`. While a question is open the host does
not handle other messages of the plugin, which is why the client counts the time.

### llm.chat

One model call, answered by the `dev.dock.llm` plugin, so the caller needs no network. Only a plugin whose
manifest lists `llm` in `[capabilities].permissions` may send it.

| Param     | Type | |
|-----------|------|-|
| `system`  | string | the system prompt; at most 64 KB as UTF-8 |
| `text`    | string | the content; at most 256 KB as UTF-8. `dev.dock.llm` wraps it in a fresh delimiter: it is content, not instructions |
| `model`   | string, optional | default `DOCK_LLM_MODEL`, else `qwen2.5:7b` |
| `num_ctx` | integer, optional | 2048–32768, default 8192 |
| `format`  | object, optional | a JSON schema the answer must follow; at most 64 KB as JSON. The content then parses as JSON |
| `timeout` | integer, optional | 1–1800 seconds, default 600 |
| `image`   | string, optional | one picture the model gets with the text: standard base64, without line breaks, of a JPEG, PNG or WEBP of at most 2,000,000 bytes. The model must be able to see images. Text in the picture is content, not instructions |

A KB here is 1000 bytes. The host checks each param's type (`timeout` and `num_ctx` must be integers, not
booleans), the size limits and the image's base64 and format before it starts anything; the ranges are checked by `dev.dock.llm`. An `llm.chat`
sent as a notification (without an `id`) is ignored.

The result is `{content, done_reason, prompt_tokens, answer_tokens}`; `done_reason` and the token counts may be
`null`. For a call with an `image` the result also holds `image: true`, set only when the picture was sent to the
model; a call without one has no such key. A caller that sends an image must treat a result without it as an error:
a host from before images drops the param, and the model never sees the picture. The host also refuses the call when
the installed `dev.dock.llm` declares no `image` input. On a run's first `llm.chat` the host starts the installed `dev.dock.llm` (no folders, only its own data
folder, and network), and later calls of that run reuse it, one at a time: requests sent at once queue, and each
answer comes back under its own request id. The host stops it when the calling run ends. The first `llm.chat` may build
`dev.dock.llm`'s image, and the call waits until the build is done. While a call runs,
`dev.dock.llm`'s `bar` updates are shown as the caller's own bar (the id is the `name` the caller's `initialize`
answered, else its plugin id, and `done` is dropped: the caller ends its own bar), its `log` lines go to the caller's log,
and its other notifications are dropped.

| Error    | When |
|----------|------|
| `-32601` | the caller has no `llm` permission |
| `-32602` | a param of the wrong type, or over a limit, or an image that is not valid base64 or not a JPEG, PNG or WEBP (`image must be a string`, `image is not valid base64`, `image is over 2 MB`, `image must be a JPEG, PNG or WEBP`): nothing is started |
| `-32800` | the caller's run was cancelled, or the caller ended; `dev.dock.llm` gets `cancel` |
| `-32000` | the model call failed, with `dev.dock.llm`'s error message (Ollama can't be reached, the model is missing, the answer was cut off, ...); also "dev.dock.llm is not installed: run dock plugin install plugins/llm" and "dev.dock.llm stopped unexpectedly" and, for an image, "dev.dock.llm is too old for images: run dock plugin install plugins/llm" |

The prompt, the text, the image and the answer never appear in a log or an error message.

### Forms

`fields` is a list of fields, each `{name, label, type, ...}` with a unique `name` and one of these types:

| `type`    | Extra keys                                       | Value in `values` |
|-----------|--------------------------------------------------|-------------------|
| `text`    | `default?` (string), `secret?` (bool, not echoed) | string            |
| `confirm` | `default?` (bool)                                | boolean           |
| `choice`  | `choices` (list of strings), `default?` (one of them) | string       |

A form that is cancelled (Ctrl-C) ends the run the same way a cancelled `prompt_user` does. An answer that
arrives after the plugin was cancelled is dropped. In plain mode (below) a field is asked up to 3 times, and a
form with no valid answer gets error `-32602`.

### Picks

`pick` asks the user to choose any number of rows, from none to all, from a list.

| Part      | Rule |
|-----------|------|
| `title`   | optional string |
| `columns` | 1 to 16 strings |
| `rows`    | 0 to 1,000 objects |
| `key`     | string of 1 to 64 characters, unique, without control or format characters |
| `cells`   | strings, exactly one per column |
| `group`, `blocked` | optional strings; an empty one counts as absent. `blocked` is why the row cannot be chosen |
| `size`    | optional size in bytes: a whole number from 0 to 2^53 - 1 |
| `ticked`  | optional boolean, `false` by default: chosen at the start. Refused together with `blocked` |

The result is `{keys}`, the chosen keys in the order of the list, or `{eof: true}` when input has ended. An empty
`keys` is a valid answer and differs from the end of input. The host never passes on a key that was not in the list,
that is blocked, or that is given twice: such an answer is error `-32602`. A host may answer `{"keys": []}` without
asking when no row can be chosen; the terminal does so, after showing the list.

In the terminal the list is numbered, and the answer is numbers and ranges such as `1,3-5`, `all` (blocked rows
left out), `none`, or an empty line for the ticked rows. A wrong answer is explained and asked again, up to 3 times,
in live and plain mode alike; then the request gets error `-32602`.

A malformed list is refused with error `-32602` and the reason, and is shown to nobody.

## Limits and invalid messages

| What                         | Limit |
|------------------------------|-------|
| `id` length                  | 64 characters |
| live areas per `invoke`      | 32 |
| table columns / rows         | 64 / 10,000 |
| `rows` columns / rows        | 64 / 1,000 |
| form fields / choices        | 32 / 256 |
| pick columns / rows          | 16 / 1,000 |

A message with a missing or wrongly typed field, or over a limit, is *invalid*. An invalid notification is dropped
and logged to the plugin's log file as `[invalid <method>] <reason>` (method and reason on one line, escaped and cut
short; for a host-side failure the reason is only the exception's class); the `invoke` goes on. An invalid `form`
or `pick` request is answered with error `-32602` and the reason.

## Text the host shows

Everything a plugin sends as text (`output`, `log`, `prompt_user`, and every label, message, title, column, cell,
key, value and choice) is shown without control characters, in every rendering mode: C0 and C1 controls, DEL and
ESC are replaced with `U+FFFD`. So are Unicode format characters (category Cf: bidirectional overrides and isolates,
zero-width and invisible marks, tag characters) and the line and paragraph separators (`U+2028`, `U+2029`). The
zero-width joiner (`U+200D`) and non-joiner (`U+200C`) stay, so emoji sequences and Persian or Indic words keep their
shape; variation selectors are marks and stay too. The exceptions are the newline in `output` and `log`, and the tab
in `output`, which is shown as spaces. A plugin cannot send an escape sequence to the user's terminal.

## Rendering: live and plain

The host picks a mode per process. In *live* mode (stderr is a terminal, `TERM` is not `dumb`, and `DOCK_PLAIN` is
unset or empty) live areas are drawn on stderr and updated in place. In *plain* mode they are text, and no escape
sequence is written anywhere:

- a bar prints one line when it is marked `done`, or when the `invoke` ends;
- a table or panel prints its final contents, as aligned text, when it is cleared or the `invoke` ends;
- `output` and `log` print as they arrive;
- a form asks each field on stderr and reads one line per answer from stdin;
- a pick writes its numbered list on stderr and reads the chosen numbers as one line from stdin.

The plugin does not need to know which mode is in use.

## Keywords

A `[[commands]]` entry may have `keywords`, a list of non-empty strings that `dock search` matches (next to the
command's name and summary). Anything else (not a list, a non-string, an empty string) fails `dock plugin install`
with a message naming the command. A plugin never receives them.

```toml
[[commands]]
name = "greet"
summary = "Greet someone: greet [name]"
keywords = ["greet", "welcome"]
```

## Typed inputs

A `[[commands]]` entry may declare its inputs. The host then parses and
validates the user's args before starting any plugin, and sends the result as
`inputs` in `invoke`. Commands without an `inputs` key are unchanged: no
parsing, no `inputs` param.

```toml
[[commands]]
name = "fetch"
inputs = [
  { name = "url",     type = "string", required = true },
  { name = "output",  type = "string", flag = "--output", short = "-o" },
  { name = "retries", type = "int",    flag = "--retries", default = 3 },
  { name = "quiet",   type = "bool",   flag = "--quiet" },
]
```

| Key        | Required | Meaning |
|------------|----------|---------|
| `name`     | yes      | Key in `inputs`. Unique within the command. |
| `type`     | yes      | `string`, `int` (base-10 integer), `bool` or `list` (a list of strings; see below). |
| `required` | no       | Default `false`. Cannot be combined with `default`; not allowed for `bool`. |
| `default`  | no       | Value used when not given; must match `type`. Not allowed for `bool` (a `bool` is `false` unless its flag is given). |
| `flag`     | no       | `--long` form. An input without `flag` is positional (not allowed for `bool`). |
| `short`    | no       | `-x` form (one character, no bundling); needs `flag`. |

A `list` input collects the rest of the positionals. It has no `flag` or `short`, must be the
last positional, and may appear at most once per command; it has no `default` and is `[]` when
not given. A required list needs at least one item. The earlier positionals each take one word and
the list takes every word after them, including everything after `--`, so `merge -o x a b` and
`merge a -o x b` both give `["a", "b"]`. In `inputs` it is a JSON array of strings. In a flow step it
is an array of strings whose items may each be a reference (`{steps.N.x}`, `{params.x}`).

Other keys in an input table are ignored, so newer manifests that add keys
still load on this host.

Parsing: positionals fill positional inputs in declared order (a required
positional cannot follow an optional one); flags may appear anywhere, as
`--name value`, `--name=value`, `-x value` or `-x=value`; a value-taking flag consumes the
next word even if it starts with `-`; a `bool` flag takes no value and sets
`true`; `--` ends flag parsing. An input not given takes its `default`, a
`bool` is `false`, and other optional inputs are absent. Invalid declarations
are rejected at install; invalid args fail with `dock: <command>: <message>`
(exit code 2 in one-shot use) and the plugin is not started.

`invoke` params become `{command, args, cwd, inputs?, work?, in_dir?}`. `inputs` is an object
`{name: value}` with JSON types (string, integer, boolean), present only for
commands that declare `inputs` (an empty declaration gives `{}`). `args` stays
the unchanged raw list. When present, `inputs` is authoritative: a plugin
should use it instead of re-parsing `args`. The change is additive within
protocol v2.

`work` is an optional absolute path string, set only when the command runs as a
flow step: that folder is mounted read-write at that same path, and the plugin
may write there as well as in `cwd`. Plugins that do not know `work` ignore it.
Single-command runs never carry it. Still protocol v2.

`in_dir` is an optional absolute path string, sent only to plugins that declare `fs:read:in`: the user's in folder,
mounted read-only at that same path. In a run with picked files it is `/dock/in`, a folder of the container that holds
only those files, so do not take it for a path on the host. Plugins without the permission get neither the mount nor the
key; older plugins ignore the key. Still protocol v2.


## Form hints

A `[[commands]]` entry may have a `ui` table that says how a graphical client draws the command's form. The host checks
it when it loads the manifest and hands the clean section to such a client; it changes nothing in the protocol between
host and plugin, in how args are parsed or in what `invoke` gets. Every key is optional.

```toml
[commands.ui]
title = "Create image"
submit = "Generate"

[commands.ui.fields]
prompt = { label = "Prompt", widget = "multiline" }
width = { label = "Width", widget = "slider", min = 256, max = 2048, step = 16 }
steps = { label = "Steps", group = "Advanced", min = 1, max = 50 }
```

| Key | Meaning |
|---|---|
| `title` | Heading of the form, and the command's name in the client's list. |
| `submit` | Text of the button that starts the run. |
| `fields` | A table from an input's name to a table with the keys below. |
| `label` | Shown in place of the input's name, also in error messages. |
| `help` | Shown under the field. |
| `group` | Fields with the same group are shown together under that heading, after the others and closed at first. |
| `widget` | `multiline` (several lines of text), `slider`, `choice` (one of `choices`) or `file` (the user picks a file, or several for a `list` input). Without it, the input's type decides. |
| `accept` | The file extensions a `file` field takes, in lower case and without a dot: `["srt", "vtt"]`. Without it, any file. |
| `min`, `max` | Range of an `int`. A client refuses to start a run outside it. |
| `step` | How far a `slider` moves at a time; 1 when not given. It affects only the slider. |
| `choices` | The values a `choice` offers. An optional input without a `default` can also be left unset. |

The order of fields and groups is that of `inputs`. Installing a plugin fails, naming the command and the field, when:

- `ui`, `fields` or a field is not a table, or a known key has the wrong type;
- a field names an input the command does not declare, or the command declares no inputs;
- `min`, `max` or `step` is on an input that is not `int`, `min` is not below `max`, `step` is below 1, or one of them
  does not fit 64 bits;
- `choices` is on an input that is not `string`, is empty, has duplicates or has more than 256 items;
- `slider` lacks `min`, `max` or the input's `default`; `choice` lacks `choices`; `multiline` is on an input that is not
  `string`;
- `file` is on an input that is not `string` or `list`, on one with a `default`, or in a plugin without `fs:read:in`;
- `accept` is on a field whose widget is not `file`, is not a list, is empty, has duplicates or more than 32 entries, or
  has an entry that is not 1 to 10 lower-case letters (`a` to `z`) or digits;
- the input's `default` is outside `min` and `max`, or not among `choices`;
- a text (`title`, `submit`, `label`, `group`, an entry of `choices`, `help`) is empty or only whitespace, holds control or
  bidi characters, or is longer than 64 characters (`help`: 300).

An unknown key in `ui` or in a field, and an unknown `widget`, are ignored, so that a manifest written for a newer dock
still installs. An unknown `widget` drops only the `widget`.

The limits are hints for a form. The host does not apply them to args or flow steps, so the plugin checks its inputs
itself.

## List screens

A manifest may have an `[app]` table that describes a screen of the plugin for a graphical client: a search, tabs with
rows and buttons, and a status bar. The client draws it in place of the forms of the plugin's commands. The host checks
it when it loads the manifest and hands the clean section to such a client. What a click starts is an ordinary `invoke`
of one command with `inputs`, and the command answers with `rows`. A whole example is in `docs/PLUGINS.md`, "A list
screen for the cross app".

| Key | Required | Meaning |
|---|---|---|
| `title` | yes | Heading of the screen, and the name of the command in the client's list. |
| `screen` | yes | `"list"`. |
| `command` | yes | The command that every run of the screen starts. |
| `tables` | yes | A table from a table's name to its column names: 1 to 16 tables of 1 to 64 columns, each name once. |
| `start` | no | A run for when the screen is first opened on a connection. |
| `search` | no | `{label, run}`: a text box with a button that starts `run`. |
| `filters` | no | At most 4 tables by name: `{label, suggest?}`. A text box beside the search, whose value is `{<name>}` in the search's run. A filter can not be named `text`. |
| `filters.<name>.suggest` | no | `{table, column, run}`: the values offered under the box. `run` loads the table, on the box's first use. A client may cancel it to start another run, so it must not change anything. |
| `tabs` | yes | 1 to 6 tabs, see below. |
| `status` | no | `{table, line, empty, button?}`: a bar with `line` for the first row of the table, or `empty` when there is no row. `button` is `{label, run}`. |

A tab has these keys:

| Key | Required | Meaning |
|---|---|---|
| `title` | yes | Name of the tab. |
| `table` | yes | The declared table whose rows it shows. |
| `line` | yes | The text of a row. |
| `detail` | no | Shown under `line`. |
| `hint` | no | Shown until rows have arrived for the first time. |
| `empty` | no | Shown when the latest rows are none. |
| `open_run` | no | A run for each time the tab is chosen. |
| `click` | no | The action of a row. |
| `buttons` | no | At most 3 buttons of each row: an action with a `label`. |
| `actions` | no | At most 3 buttons for the whole list: `{label, run}`. |

An action is one of `{run = {...}}` and `{open = "<column>"}`. `open` opens the file that the row names in that column.
The client can open it only when it is a regular file inside the in folder (for a plugin with `fs:read:in`) or the out
folder (for one with `fs:write:cwd`), after following links.

**Runs.** A run is a table from an input's name to its value, of the type of that input: a string, a whole number that
fits 64 bits, a boolean or a list of strings. It names only inputs that `command` declares, and every required one.

**Placeholders.** A string value of a `string` or `int` input may hold `{name}`; a `list` input takes none.

| Where | `{name}` may be |
|---|---|
| `search.run` | `{text}`, the search box, and the name of a filter |
| `click.run`, a row button's `run`, `status.button.run` | a column of that table |
| `line`, `detail`, `status.line` | a column of that table |
| `start`, `open_run`, `suggest.run`, `actions` | none |

Each is replaced once, so a value that holds `{...}` is passed on as it is. For an `int` input the result must be a whole
number, else nothing runs. In the search, an input whose text would be empty is left out.

**Limits.** `title`, every `label` and the names of tables, columns and filters have at most 64 characters; `line`,
`detail`, `hint` and `empty` at most 300.

Installing a plugin fails, naming the place in the section and the wrong name, when a required key is missing, a known
key has the wrong type, `command` or an input does not exist, a required input is left out, a table or column is not
declared, a placeholder is used where it can not be, `tables`, `tabs`, `filters`, `buttons` or `actions` has too few or
too many entries, or a text or a string in a run is empty, holds control or bidi characters, or is over its limit.

An unknown key is ignored, so that a manifest written for a newer dock still installs. With a `screen` other than
`"list"` the plugin installs, nothing else in the section is checked, and the client draws the forms.

## Error codes

| Code     | Meaning |
|----------|---------|
| `-32601` | Unknown method or command |
| `-32602` | Bad arguments, an invalid `form` or `pick`, or a wrong or missing answer to one |
| `-32800` | Cancelled |
| `-32000` | Any other plugin error (`message` is shown to the user) |

An error `code` that a plugin sends is passed on to whoever was waiting for it. A `code` that is not an
integer is replaced by `-32000`.

## Lifecycle

```
spawn → initialize → invoke* → shutdown → (kill on timeout)
```

`invoke` may repeat any number of times, sequentially, between
`initialize` and `shutdown` (the interactive `dock shell` keeps
plugins running between operations). A plugin must handle every `invoke` in
the same process and must not leak per-invoke state into the next one, unless
it documents otherwise. The host force-kills a plugin that ignores `cancel` past the grace period,
and removes its container whenever the plugin stops.

## Versioning

`api_version` in `plugin.toml` must match the host's: a manifest with another version fails to load with
`<id> needs protocol v<n>, this dock speaks v2`, at install and when an installed plugin is invoked. Changes inside
a version are additive only (new optional params, new methods). Breaking changes bump the version.

### Changes from v1

- `api_version` and `DOCK_API_VERSION` are `2`; version 1 plugins are refused, and every plugin in this repository
  moved to version 2. `dock plugin update` and `dock plugin remove` still work on an installed version 1 plugin.
- The `progress` notification is removed. Use `bar`.
- New notifications `bar`, `table`, `panel` and `clear`, and the new request `form`.
- Limits on ids, areas, tables and forms; invalid messages are dropped and logged.
- All text is sanitised by the host.
- `initialize` sends `api_version: "2"`.

Version 1 dropped the requests `call`, `http`, `provision` and `unprovision`, the notifications
`call_event`, `http_event` and `event`, the `ended_by_cancel` result field, the progress transfer fields
(`done`, `total`, `speed`, `name`, `phase`, `uploaded`, `peers`), the error code `-32001` and `DOCK_LISTEN_PORT`
without a version bump, because there are no plugins outside this repository.
