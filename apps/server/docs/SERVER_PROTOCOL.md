# dock server protocol, version 2

The server listens on `ws://127.0.0.1:<port>` (default port 7464; loopback only). Every WebSocket text message is one
JSON object with a `"type"`. Server settings: `DOCK_SERVER_TOKEN` (or `[server] token` in `$DOCK_HOME/config.toml`),
`--port`, `--max-runs`, `--in`, `--out`, `--pick-files` (see "Picked files"),
`--allow-install` (see "Installing plugins").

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
| `welcome` | `version` (2), `server` (server version string), `pick_files?` (`true` when the server was started with `--pick-files`, else absent), `allow_install?` (`true` when it was started with `--allow-install`, else absent) |

## Client messages (after `welcome`)

| Type | Fields | Meaning |
|---|---|---|
| `list` | `id`, `catalog?` | List installed plugins and their commands. With `catalog: true` (only the JSON `true` counts) also what the catalog offers, see "The catalog". |
| `run` | `id`, `plugin`, `command`, `inputs`, `picked?` | Run `plugin:command` with `inputs` (an object, or omitted for a command that declares none) and the files in `picked` (see "Picked files"). One run at a time per connection. |
| `answer` | `ask`, `result` | Answer an `ask` frame: `ask` is the id from that frame, `result` an object (not an object: `bad_message`). An answer for an unknown or finished ask is ignored (logged on the server, no error frame). |
| `install` | `id`, `plugin`, `version`, `grants`, `program?` | Install a plugin of the catalog, or update an installed one, see "Installing plugins". |
| `approve` | `id`, `plugin`, `program` | Approve the own program of an installed plugin. |
| `remove` | `id`, `plugin` | Remove an installed plugin, see "Removing plugins". |
| `cancel` | `run` | Cancel the run with that id if it is active; it ends with `done` code 130. No-op when idle or for another run id (no error). |

## Server messages

| Type | Fields | Meaning |
|---|---|---|
| `welcome` | `version`, `server`, `pick_files?`, `allow_install?` | Handshake accepted. |
| `plugins` | `id`, `plugins: [{id, version, description, app?, needs?, program?, update?, in_catalog?, commands: [{name, summary, inputs, keywords, ui?}]}]`, `available?`, `installed?` | Reply to `list`; `needs`, `program`, `update`, `in_catalog`, `available` and `installed` are explained in "The catalog". The installed plugins are read anew for each one. `version` and `description` are those of the plugin's manifest, `keywords` the command's extra search words (an empty list when it has none). `inputs` is `null` when the command declares none (it takes whatever it is given), else a list of `{name, type, required, default}` (`type` is `string`, `int`, `bool` or `list`, a list of strings; `default` is `null` when there is none). An empty list means the command takes no inputs. `ui` is there only for a command whose manifest declares a form section (see "Form hints" in `protocol/PROTOCOL.md`): `{title?, submit?, fields?}`, where `fields` maps an input's name to `{label?, help?, group?, widget?, min?, max?, step?, choices?, accept?}` (`min`, `max` and `step` are 64-bit integers, `choices` and `accept` lists of strings; `accept` comes only with the widget `file`). Unknown keys and widgets are left out. `app` is there only for a plugin whose manifest declares a list screen (see "List screens" in `protocol/PROTOCOL.md`): the checked section as written there, without unknown keys, where each tab always has `buttons` and `actions`. An installed plugin whose manifest no longer loads (for example after an update of dock) is not in the list; the server logs its id and the reason. |
| `ui` | `run`, `method`, `params` | A plugin's output for a run. `method` is one of `output`, `log`, `bar`, `table`, `panel`, `clear`, `warn`, `rows`; `params` are cleaned and normalised by the server, as the CLI does (control and bidi characters become U+FFFD): `output` `{text}`, `log` `{level, message}`, `bar` `{id, label, percent, message, done}` (label and message may be `""`, percent is `null` or 0-100), `table` `{id, title, columns, rows}`, `panel` `{id, title, items}`, `clear` `{id, kind}`, `warn` `{message}`, `rows` `{id, columns, rows, files?}` (see "Files of rows"). A message that is invalid is not sent; the plugin gets the host's usual error (-32602) or a log line. |
| `ask` | `run`, `ask`, `method`, `params` | The plugin needs input (`prompt_user`, `form`, `pick`); `ask` is a number, unique within the connection. Reply with `answer`; the run waits for it. `prompt_user` params are `{prompt, kind?, label?, message?, elapsed?, cancel?}`, where `kind` is `"confirm"` or `"button"`. `"confirm"` is a yes or no question, which a client may show as two buttons that answer the text `y` or `n` (the server passes on any text). `"button"` is a question that one button with the text `label` answers with the text `""`; `message` is shown in place of `prompt`, `elapsed` is the seconds that have already passed and `cancel` what a cancel does (see "Button questions" in `protocol/PROTOCOL.md`). The last four come only with `"button"`, and all but `label` may be absent; `form` params are `{title, fields}` where each field is `{name, label, type, default, secret?, choices?}` (all text sanitised; `default` is the displayed text for a choice). `pick` params are `{title, columns, rows}` where each row is `{key, cells, group, size, ticked, blocked}`, one cell per column (all text sanitised; `group`, `size` and `blocked` may be `null`; a row with `blocked`, the reason, cannot be chosen). Answer a pick with `{keys: [key]}`, the chosen keys, possibly none; an unknown, blocked or repeated key fails the pick for the plugin. Answer a prompt with `{text}` and a form with `{values: {name: value}}`: a string for `text`, a boolean for `confirm`, and for `choice` one of the displayed `choices` strings; the server maps it to the plugin's raw value (an answer not among the choices fails the form for the plugin). `{eof: true}` ends input. After `cancel` or a disconnect the plugin gets `{"eof": true}` instead, and an ask not yet sent by then is never sent. |
| `done` | `run`, `code`, `error?`, `files?`, `more?` | The run ended. `code` is the plugin's exit code, 1 when the plugin failed (then `error` says why), 130 when cancelled. A failed build of the plugin's image ends the run with code 1. `files` and `more` are the run's result files (below). |
| `changed` | `id`, `plugin`, `version?` | The `install` or `approve` with this id was carried out; `version` is the installed one. |
| `error` | `id?`, `code`, `message` | A request failed. `id` is the request's id when it had one. A `list` that the server fails to make gets `internal` with its id; any other message that the server fails to handle gets `internal` without one. |

## The catalog

The catalog holds the plugins that `dock plugin install <id>` can install: those in the folders of `[catalog] paths` in
dock's `config.toml`, then the `plugins/` folder of the checkout dock runs from. Listing it starts and installs nothing,
and no folder of it is sent. All its text is cleaned as the UI messages are.

Every installed plugin in `plugins` has, with or without `catalog`:

- `needs`: the ids of the other plugins that a run of it starts; absent when there are none.
- `program`: `{command, port, approved}`, the plugin's own program, which dock starts on the server's machine, outside
  the container; `approved` says whether the user allowed this command and port. Absent when it has none.

With `catalog: true` in `list`, a plugin also has `update` when the catalog holds a newer version, compared as
`dock plugin update` does: `{version, adds, program?, several?, needs?}`. `adds` lists the grants that the installed
version does not have. `program` (`{command, port}`) is there only while the new version's program still needs a yes.
`needs` is that of the new version; absent when there are none. An installed plugin that no longer loads is then listed
too when it has an `update`, with `commands: []`.

With `catalog: true` a plugin also has `in_catalog: true` when the catalog holds a copy of it that can be offered, in any
version and also in several folders, so that it is still there after a removal. A copy that is skipped does not count: one
whose version is not dotted numbers, or whose program has an unprintable command. Else the field is absent.

The message then also has `installed`: the ids of all installed plugins, also of those that do not load and are not
in `plugins`.

The message then also has `available`, the catalog's plugins that are not installed, each in its highest version:

`[{id, version, description, grants, needs, program?, several?, commands: [{name, summary, keywords, title?}]}]`

A grant is `perm:<permission>` or `env:<NAME>`; the own program is only in `program`. `several` is `true` when more than
one catalog folder holds the id: such a plugin cannot be installed by its id. A catalog folder that cannot be read, and
a plugin in it that does not load, has a version that is not dotted numbers or has an own program whose command is not
printable, is left out and logged. A wrong `[catalog]` table is logged and gives an empty catalog.

## Installing plugins

With `--allow-install` (off by default, takes no value) a client may install, update, approve and remove plugins. Without it
each of `install`, `approve` and `remove` gets `not_allowed`, before the server reads or checks anything else.

```json
{"type": "install", "id": "i1", "plugin": "dev.dock.bgremove", "version": "0.1.0",
 "grants": ["perm:network", "perm:fs:write:cwd", "perm:fs:read:in", "env:DOCK_BGREMOVE_URL"],
 "program": {"command": "uv run --project server python server/src/serve.py", "port": 7868}}
```

A plugin is named by its id only and taken from the catalog; a folder is an unknown id. The request repeats what the user
was shown: `version`, and in `grants` everything the plugin asks for when it is not installed (`available[].grants`), or
only what is new for an update (`update.adds`); order and repeated entries do not matter. The server copies the plugin to
a private folder, compares the copy with the request and installs that copy. When id, version or grants differ, or the
`program` of the request is not the plugin's, or the version is not newer than the installed one, nothing is changed and
the answer is `stale`: list again and ask the user again. A plugin that several catalog folders hold is refused with
`change_failed`, and so is one whose id differs from an installed one only in upper and lower case.

`program` says that the user allowed the plugin's own program, with exactly this command and port as the list shows them.
Leave it out to install without that approval: dock then never starts the program, and `approve` with the same `program`
can allow it later without a reinstall. A program that has changed since the list is then not `stale`: the plugin is
installed and the program is not approved. An update keeps an approval that holds for the same command and port; for
another one it is lost, unless the request has the new `program`. An installed program whose command has unprintable
characters can only be approved in a terminal.

The request is answered by `changed`, or by `error` with its id. It runs beside the connection's run, and one change at a
time per connection (else `busy`). A change that has started is finished or undone, also when the client disconnects or
the server is stopped with one Ctrl-C. A second Ctrl-C ends the server at once, and what was being copied may stay behind
in the plugin's folder. A failed change leaves the installed version and its approval as they were. A change waits up to
30 seconds for one that another process or client makes, then it fails with `change_failed`.

`install` and `remove` get `in_use` while a run on this server uses the plugin, as its own or as one it needs, or while
another client changes it. A `run` of a plugin that is being changed, or that needs such a one, gets `in_use` too. Runs
in a terminal, a flow or the queue are not known to the server. The next request after the run's `done` or the change's
answer works.

An install does not build the plugin's image: the first run does. The client of that run then gets a `warn` message that
the plugin is being prepared, which can take minutes.

The server's log has one line for each change that was made: the id, the old and new version, the grants and whether the
own program is approved. For a removal it names what the plugin had, or `unknown` when it no longer loaded.

What the option gives away: **anyone who has the token** can install every plugin of the catalog with all it asks for,
have its image built, and have its own program started on the server's machine, outside the container and as the user of
the server. They can also remove every installed plugin. The server cannot tell whether a person saw the question. It takes
no folder and no path, so what can be installed is what the owner of the machine put in the catalog's folders.

## Removing plugins

```json
{"type": "remove", "id": "i2", "plugin": "dev.dock.bgremove"}
```

`remove` does what `dock plugin remove` does, under the rules for changes above: it stops the plugin's own program and
drops the plugin's folder, its image and its approval. The files it made, its data and its downloaded models stay. It works
for every installed plugin, also for one that no longer loads or that the catalog does not have; an id that is not installed
gets `unknown_plugin`. `changed` then has no `version`. Queued and scheduled flows that use a removed plugin fail.

A plugin whose folder cannot be moved aside gets `change_failed` and stays installed. Once it is moved and off the list the
plugin is removed: when some of its files cannot be deleted, the answer is still `changed`, and only the server's log names
the folder that is left. On a full disk the files are deleted first. When the list still cannot be written then, the answer
is `change_failed` and the plugin is listed without its files; remove it again when there is space. The image of a plugin
that no longer loads is not dropped.

## Picked files

With `--pick-files` (off by default, takes no value) a run may read files from anywhere on the machine, for the inputs
whose field in the `ui` section has the widget `file`. `picked` maps such an input to a list of absolute paths:

```json
{"type": "run", "id": "r1", "plugin": "dev.dock.subtitle", "command": "subtitle", "inputs": {"burn": true},
 "picked": {"video": ["/Users/ann/Movies/film.mp4"], "subs": ["/Users/ann/Downloads/film.srt"]}}
```

The plugin gets the files' names as the values of those inputs (a string for a `string` input, a list in the given order
for a `list` input) and an in folder that holds exactly the picked files, read-only. The `--in` folder is not mounted in
such a run, so a name typed for another input is looked for among the picked files only. When two names are equal,
ignoring case and Unicode form (`é` as one character or as `e` and an accent), the later one gets `-2`, `-3` and so on
before its extension; a name longer than 255 bytes is cut. `null` and `{}` mean the same as no `picked`.

The server does not enforce a field's `accept`: it is a hint for the client, which should check the extensions itself.

The run is refused with `bad_inputs`, before anything starts, when:

- the server runs without `--pick-files`;
- `picked` is not an object of lists of strings, names an input that is not declared with the widget `file`, or one that
  is also in `inputs`;
- a `string` input does not have exactly one path, a `list` input has none, or there are more than 100 files in all;
- a path is longer than 4096 bytes;
- a path is not absolute or, after following links, is not an existing regular file that the server can read;
- a path is in dock's own folder (`$DOCK_HOME`), as written or after following links;
- a path, after following links, is one of macOS's special paths: `/.vol/` (a file by its number, which hides its
  folder), `/.nofollow/` or `/.resolve/`;
- a path is not valid UTF-8 or holds a control character, or the name or the real path ends in whitespace, which the
  container runtime does not take.

The message holds the input, the file's name (cut when it is very long) and the reason, never its folder. The server's
log holds neither the names nor the paths of picked files.

The files are checked again right before the container starts, which can be minutes later when an image has to be built.
When one is gone by then, or a link, a folder or a file of dock's own folder is in its place, nothing is mounted and the
run ends with `done` code 1 and an `error` that says that a picked file changed. When the container runtime cannot mount
a file, the run ends with `done` code 1 as well.

A network drive that does not answer holds up the connection while its files are checked: the server reads no other
message of that connection until the drive answers, so this cannot be cancelled. Other connections go on.

What the option gives away:

- **Anyone who has the token** can read any file that the user of the server can read, except those in dock's own
  folder, by running a plugin that has a `file` input. The server cannot tell a path chosen in a dialog from one that
  another program sends. A hard link to a file in dock's folder is not recognised either.
- **The plugin** can read the picked files, not change them, and sees nothing next to them, with one exception: a plugin
  with `fs:write:cwd` has the out folder, as in every run, and can **read and change everything in it**. That includes a
  picked file that lies there and, when the server has no separate `--in`, the in folder's files, since the two are then
  one folder. dock never sends the plugin the path of a picked file's folder, but it can find each file's full path in
  the container's mount table (`/proc/self/mountinfo`).

## Result files

A run that ends with code 0 may carry `files: [{path, size}]` in `done`: the string `file` and then the strings in the
list `files` of the plugin's outputs, in that order and each file once. A relative name is resolved against the out
folder. `path` is absolute, with links resolved; `size` is in bytes. Only an existing regular file inside the out folder
(after following links) is listed; the server leaves out any other candidate and logs a count, without changing `code` or
`error`. At most 100 files are listed, and when there were more, `done` also has `more: true`. With no file to list, or a
non-zero `code`, `done` has neither key.

## Files of rows

`rows` is the data of a table of the plugin's list screen. When an action of the screen opens a column of that table,
the frame also has `files`: `{column: [path | null]}`, with one entry per row for each such column that the rows have. A
`path` is absolute, with links resolved; `null` means that there is no file to open. Unlike the cells, a `path` is not
cleaned, since it has to be the file's real one: a client cleans it before it shows it.

The name is taken as the plugin sent it, before cleaning; a relative one is looked up in each folder, the in folder
first. It is confirmed only when it is an existing regular file inside one of these folders after following links: the in
folder (else the out folder) for a plugin with `fs:read:in`, and the out folder for one with `fs:write:cwd`. The folders
are resolved once, before the run. A name of more than 4096 characters is not confirmed. There is no `files` in a run
with picked files, or for another plugin than the run's own.

## Error codes

| Code | When |
|---|---|
| `auth` | Missing or wrong token, or the first message was not `hello`. The connection closes. |
| `version` | `hello` asked for an unsupported version. The connection closes. |
| `unknown_plugin` | `run` named a plugin or command that is not installed, `install` an id that the catalog does not have, or `approve` or `remove` one that is not installed. |
| `bad_inputs` | `run` inputs are not an object, or do not fit the command's declared inputs (missing required, wrong type, unknown key, any input for a command that declares none), or the `picked` files are refused (see "Picked files"). Declared defaults are filled in. |
| `busy` | `run` while this connection already has an active run, or a change while it already has one under way. |
| `not_allowed` | `install`, `approve` or `remove`, and the server runs without `--allow-install`. |
| `stale` | `install` or `approve` does not match what the catalog or the installed plugin has now. Nothing was changed. |
| `in_use` | A run uses the plugin to install, update or remove, or the plugin to run (or one it needs) is being changed. The message names the plugin. |
| `change_failed` | An `install`, `approve` or `remove` could not be carried out, for the reason in the message. Nothing was changed, except as "Removing plugins" says for a full disk. |
| `capacity` | The server is already running `--max-runs` runs (a slot is taken when the run starts). |
| `bad_message` | Not JSON, not an object, unknown `type`, or missing fields. The connection stays open. |
| `internal` | The server failed while handling a message. Details stay in the server log; the connection stays open. |

## Disconnect

When the client disconnects, the server cancels the active run (as `cancel` would), releases any `ask` it waits on
(the plugin gets `{"eof": true}`), waits up to 10 seconds for it to stop, then stops its containers and frees its slot.
Frames the run still sends to the closed socket are dropped. A change that is under way is finished.

Error text sent to clients (`done.error`, `error.message`) has host folders replaced by `<dock>`. `done.files` and the
`files` of `rows` are the fields in which the server itself sends host paths; what a plugin writes in its messages may
hold paths too.
