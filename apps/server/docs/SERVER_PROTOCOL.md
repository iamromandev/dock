# dock server protocol, version 2

The server listens on `ws://127.0.0.1:<port>` (default port 7464; loopback only). Every WebSocket text message is one
JSON object with a `"type"`. Server settings: `DOCK_SERVER_TOKEN` (or `[server] token` in `$DOCK_HOME/config.toml`),
`--port`, `--max-runs`, `--in`, `--out`.

## Handshake

The first client message must be `hello`. Anything else, or a wrong token, gets `error` (`auth`) and the server closes
the connection. The `hello` must arrive within 10 seconds. A browser page from another origin is refused at the
WebSocket upgrade (HTTP 403): only no `Origin` header, `null`, or `http(s)://localhost` / `127.0.0.1` (any port) pass.
`version` must be the integer 2. An unsupported version gets `error` (`version`), whose message lists the supported versions
(`[2]`), and the connection closes.

| Client sends | Fields |
|---|---|
| `hello` | `version` (int), `token` (string) |

| Server answers | Fields |
|---|---|
| `welcome` | `version` (2), `server` (server version string) |

## Client messages (after `welcome`)

| Type | Fields | Meaning |
|---|---|---|
| `list` | `id` | List installed plugins and their commands. |
| `run` | `id`, `plugin`, `command`, `inputs` | Run `plugin:command` with `inputs` (an object, or omitted for a command that declares none). One run at a time per connection. |
| `answer` | `ask`, `result` | Answer an `ask` frame: `ask` is the id from that frame, `result` an object (not an object: `bad_message`). An answer for an unknown or finished ask is ignored (logged on the server, no error frame). |
| `cancel` | `run` | Cancel the run with that id if it is active; it ends with `done` code 130. No-op when idle or for another run id (no error). |

## Server messages

| Type | Fields | Meaning |
|---|---|---|
| `welcome` | `version`, `server` | Handshake accepted. |
| `plugins` | `id`, `plugins: [{id, commands: [{name, summary, inputs, ui?}]}]` | Reply to `list`. `inputs` is `null` when the command declares none (it takes whatever it is given), else a list of `{name, type, required, default}` (`type` is `string`, `int`, `bool` or `list`, a list of strings; `default` is `null` when there is none). An empty list means the command takes no inputs. `ui` is there only for a command whose manifest declares a form section (see "Form hints" in `protocol/PROTOCOL.md`): `{title?, submit?, fields?}`, where `fields` maps an input's name to `{label?, help?, group?, widget?, min?, max?, step?, choices?}` (`min`, `max` and `step` are 64-bit integers, `choices` a list of strings). Unknown keys and widgets are left out. An installed plugin whose manifest no longer loads (for example after an update of dock) is not in the list; the server logs its id and the reason. |
| `ui` | `run`, `method`, `params` | A plugin's output for a run. `method` is one of `output`, `log`, `bar`, `table`, `panel`, `clear`, `warn`; `params` are cleaned and normalised by the server, as the CLI does (control and bidi characters become U+FFFD): `output` `{text}`, `log` `{level, message}`, `bar` `{id, label, percent, message, done}` (label and message may be `""`, percent is `null` or 0-100), `table` `{id, title, columns, rows}`, `panel` `{id, title, items}`, `clear` `{id, kind}`, `warn` `{message}`. A message that is invalid is not sent; the plugin gets the host's usual error (-32602) or a log line. |
| `ask` | `run`, `ask`, `method`, `params` | The plugin needs input (`prompt_user`, `form`, `pick`); `ask` is a number, unique within the connection. Reply with `answer`; the run waits for it. `prompt_user` params are `{prompt, kind?}`, where `kind` is only ever `"confirm"`: a yes or no question, which a client may show as two buttons that answer the text `y` or `n` (the server passes on any text); `form` params are `{title, fields}` where each field is `{name, label, type, default, secret?, choices?}` (all text sanitised; `default` is the displayed text for a choice). `pick` params are `{title, columns, rows}` where each row is `{key, cells, group, size, ticked, blocked}`, one cell per column (all text sanitised; `group`, `size` and `blocked` may be `null`; a row with `blocked`, the reason, cannot be chosen). Answer a pick with `{keys: [key]}`, the chosen keys, possibly none; an unknown, blocked or repeated key fails the pick for the plugin. Answer a prompt with `{text}` and a form with `{values: {name: value}}`: a string for `text`, a boolean for `confirm`, and for `choice` one of the displayed `choices` strings; the server maps it to the plugin's raw value (an answer not among the choices fails the form for the plugin). `{eof: true}` ends input. After `cancel` or a disconnect the plugin gets `{"eof": true}` instead, and an ask not yet sent by then is never sent. |
| `done` | `run`, `code`, `error?`, `files?`, `more?` | The run ended. `code` is the plugin's exit code, 1 when the plugin failed (then `error` says why), 130 when cancelled. `files` and `more` are the run's result files (below). |
| `error` | `id?`, `code`, `message` | A request failed. `id` is the request's id when it had one. |

## Result files

A run that ends with code 0 may carry `files: [{path, size}]` in `done`: the string `file` and then the strings in the
list `files` of the plugin's outputs, in that order and each file once. A relative name is resolved against the out
folder. `path` is absolute, with links resolved; `size` is in bytes. Only an existing regular file inside the out folder
(after following links) is listed; the server leaves out any other candidate and logs a count, without changing `code` or
`error`. At most 100 files are listed, and when there were more, `done` also has `more: true`. With no file to list, or a
non-zero `code`, `done` has neither key.

## Error codes

| Code | When |
|---|---|
| `auth` | Missing or wrong token, or the first message was not `hello`. The connection closes. |
| `version` | `hello` asked for an unsupported version. The connection closes. |
| `unknown_plugin` | `run` named a plugin or command that is not installed. |
| `bad_inputs` | `run` inputs are not an object, or do not fit the command's declared inputs (missing required, wrong type, unknown key, any input for a command that declares none). Declared defaults are filled in. |
| `busy` | `run` while this connection already has an active run. |
| `capacity` | The server is already running `--max-runs` runs (a slot is taken when the run starts). |
| `bad_message` | Not JSON, not an object, unknown `type`, or missing fields. The connection stays open. |
| `internal` | The server failed while handling a message. Details stay in the server log; the connection stays open. |

## Disconnect

When the client disconnects, the server cancels the active run (as `cancel` would), releases any `ask` it waits on
(the plugin gets `{"eof": true}`), waits up to 10 seconds for it to stop, then stops its containers and frees its slot.
Frames the run still sends to the closed socket are dropped.

Error text sent to clients (`done.error`, `error.message`) has host folders replaced by `<dock>`. `done.files` is the one
field in which the server itself sends host paths; what a plugin writes in its messages may hold paths too.
