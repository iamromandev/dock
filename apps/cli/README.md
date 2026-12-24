# dock CLI

A tiny CLI host where every feature is a plugin. A plugin is any program, in
any language, that speaks the [dock protocol](../../protocol/PROTOCOL.md):
JSON-RPC 2.0 over stdin/stdout, one message per line. Every plugin runs in a
container.

### Behaviour change: dock runs plugins only in a container

dock used to run a plugin as a native process, a WebAssembly module or (opt-in) a container. Now every plugin runs
with `<runtime> run -i --rm` in a container, and nothing else. Removed:

- native runs (`[run].any` and the per-platform `[run]` entries) and WASM runs (`[run].wasm`, the `wasmtime` runner);
- HTTP through dock (`[capabilities].http`, the `http` request, `[http]` in `config.toml`);
- the `network:listen` permission and `requires_permission`;
- capabilities and providers (`provides`, `requires`, the `call` request, `[providers]` in `config.toml`);
- provision and unprovision, with their crash recovery (`[lifecycle].provision`, the `state/` markers);
- `ended_by_cancel` and the progress transfer fields (`done`, `total`, `speed`, `name`, `phase`, `uploaded`, `peers`);
  progress is `{percent, message}`;
- the bundled `chat`, `llm`, `download` and `image` plugins. Only `dm` (and the `brain` that `dock do` uses) is left.

A plugin whose `[run]` is not exactly `container = { ... }`, or that uses a removed key, fails at install with a
message that names the problem. A `config.toml` with an `[isolation]`, `[wasm]`, `[http]` or `[providers]` table fails
too, and a `config.toml` that does not parse is always fatal. `[isolation]` became `[container]`:

```toml
[container]
runtime = "docker"      # a command name or an absolute path; without it dock uses docker, then podman
```

`enabled` and `plugins` are gone: every plugin is always in a container.

Leftovers in `~/.dock` are not read any more. `~/.dock/state` is unused. A `~/.dock/wasm` folder from WASM installs is
read-only; delete it with `chmod -R u+w ~/.dock/wasm && rm -rf ~/.dock/wasm`.

```
src/ (Python host)
 ├─ main.py       parse argv, built-ins, forward everything else
 ├─ store.py      ~/.dock: install, index, resolve command -> plugin
 ├─ manifest.py   plugin.toml: commands, permissions, how to build and run the container
 ├─ isolation.py  the container runner: image build, `run` argv, cwd checks, cleanup of dead containers
 ├─ lifecycle.py  session: start plugins, invoke, cancel, stop
 ├─ process.py    container process + JSON-RPC client, one shared inbox per session
 ├─ shell.py      the interactive dock> prompt
 ├─ editor.py     the inline shell's line editor (keys.py reads the keys)
 ├─ live.py       the live renderer: layout, in-place redraw, forms (term.py owns the terminal)
 └─ ui.py         the host owns the terminal: output, logs, bars, tables, panels, prompts, forms (plain text)
        │  stdio (through `<runtime> run -i`)
   └─ dm (Python)      download a URL, a .torrent or a magnet link into the current folder
```

## Try it

Needs [uv](https://docs.astral.sh/uv/) (it installs Python 3.15.2) and Docker or Podman (running). Run the `uv`
commands from `apps/cli/`; the `moon` ones work from anywhere in the repository (from its root, the `cli-*` make
targets, such as `make cli-test`, do the same).

```sh
uv sync
uv run dock plugin install ../../plugins/dm   # install a plugin into ~/.dock (the image is built on first use)
uv run dock help
uv run dock dm --list ./some.torrent           # a command of the installed plugin
moon run cli:test             # tests in throwaway DOCK_HOMEs; they need Docker (or podman)
```

`uv run dock` runs the `dock` command from the project environment. Run it from `apps/cli/`: the plugins live at the
repository root, so their paths are `../../plugins/dm` from there. dock is not published as a wheel. To run `dock`
from any folder, `make cli-install` (from the repository root) installs this checkout as the editable uv tool
`dock-cli`, so `git pull` upgrades it; rerun it after dependency changes or after moving the checkout. If `dock` is
not found, run `uv tool update-shell` and open a new shell. `make cli-uninstall` removes it. Plugin paths are
relative to where you run it (`dock plugin install ~/projects/github/dock/plugins/dm`); installed plugins are in
`~/.dock` either way. Set `DOCK_HOME` to use another plugin folder.

With no container runtime, a command that starts a plugin fails with `dock: no container runtime found (install
docker or podman, or set [container] runtime in <config>)` (exit 1). `help`, `version`, `plugin list` and
`plugin info` still work (`plugin info` shows `runtime: none found ...`).

`moon run cli:test` needs a running runtime and stops at once with one line if there is none. `DOCK_TEST_RUNTIME` overrides
the runtime the tests use. Test modules that start no plugin (such as the unit classes in `tests/test_inputs.py`)
run without one. The first run builds a few small fixture images, which can take minutes; later runs reuse them.
On macOS the test folders must be in a path the Docker VM shares (`/Users` by default); if mounts come up empty, set
`TMPDIR` to a folder under `/Users`.

### Interactive shell

`uv run dock shell` (or bare `dock` on a terminal) opens a `dock>` prompt.
Each line is an operation, split with shell-style quoting: `dm --list ./some.torrent`.
Plugins stay running between operations.
Built-ins: `help`, `version`, `plugin ...`, `search ...`, `status`, `exit`/`quit` (or Ctrl-D).
`status` lists the running plugins with their idle time and the container runtime they run in.
Tab completes commands, `plugin` subcommands and installed plugin ids.
History is kept in `~/.dock/history` (last 1000 lines); set `DOCK_NO_READLINE=1`
to run without readline (no history saved; in the line-based fallback, used when stdin or stderr is not a
terminal or with `DOCK_PLAIN=1`, no Tab completion either).
A plugin idle longer than `idle_timeout` seconds (default 300) is stopped
before each prompt and again when a line is entered (so a long wait at the
prompt counts), and restarts on demand; set it in `~/.dock/config.toml`:

```toml
[shell]
idle_timeout = 300   # seconds; 0 = never stop idle plugins
```

On the inline prompt, `/bg <command> [args...]` runs a command in the background (at most 4, each with its own
plugin session), `/tasks` lists them, `/cancel <id>` stops one, and `/fg <id>` answers a question a task is waiting
on. Their output appears above the prompt as `[id] ...` lines and their status in the status bar. Leaving the shell
(`exit`, Ctrl-D) asks first while tasks run, then cancels them and waits for their containers to stop; a task that
does not stop in time is named. SIGHUP and SIGTERM end the shell the same way as exit: tasks are cancelled, plugins
and servers stopped. Only SIGKILL or a crash leaves containers for the next-start sweep.

Servers dock started for plugins (see "Plugin servers") are the shell's to stop: every server started while the
shell ran, by the prompt or by a `/bg` task, is stopped when it ends, whichever way: `exit`, Ctrl-D, an error in the
loop, SIGTERM or SIGHUP (SIGTERM to the server's process group, SIGKILL after 5 s). `/servers` lists the servers
dock started and `/servers stop <id>` stops one. A shell ended by a signal exits with 128 plus the signal number (143 for SIGTERM, 129
for SIGHUP).

Ctrl-C cancels the running operation and returns to the prompt. A non-zero exit
code is printed as `exit <n>`. Every plugin is stopped on exit.
`dock shell` also works without a terminal: lines are read from stdin, so
`printf 'plugin list\nstatus\n' | uv run dock shell` runs them in one session.

`/schedule ...` does the same as `dock schedule ...` (see Schedule below).

#### Live and plain output

dock draws in one of two ways, chosen once per process:

- **Live**: stderr is a terminal and `TERM` is set and not `dumb`. `dock` and `dock shell` open the inline shell
  (the prompt sits at the bottom, the output scrolls above it), and every command, one-shot or in the shell, shows its
  bars, tables and panels in place below the text, then leaves their final state in the scrollback.
  Forms are answered with the keys, and a list to pick from (`pick`) by typing its numbers, such as `1,3-5`. Nothing is shown in colour only; the one colour is a bold panel title, and
  `NO_COLOR=1` turns it off.
- **Plain**: stderr is redirected or piped, `TERM` is `dumb` or unset, or `DOCK_PLAIN=1`. dock prints text only, with no
  escape codes: a bar prints one line when it is done or when the command ends, a table or panel prints once as aligned
  text, a form asks numbered questions on stderr and reads the answers from stdin, and a `pick` prints a numbered list
  there and reads the chosen numbers from stdin. In this mode `dock` and
  `dock shell` run the line-based shell (readline, as before).

Keys at the inline prompt:

| Key | Does |
|---|---|
| Left, Right, Home, End (Ctrl-B, Ctrl-F, Ctrl-A, Ctrl-E) | move the cursor |
| Backspace, Delete (Ctrl-D) | delete before or at the cursor |
| Ctrl-K, Ctrl-U, Ctrl-W | delete to the end of the line, to the start, the word before the cursor |
| Up, Down | previous and next history entry (what you were typing is kept) |
| Tab | complete; with several matches they are listed below the prompt |
| Ctrl-C | clear the line |
| Ctrl-D on an empty line | exit |
| Ctrl-L | clear the screen |
| Ctrl-Z | suspend dock; `fg` brings it back and redraws |

While a command runs the prompt is hidden and keys are ignored, except Ctrl-C (cancel) and Ctrl-Z, and the answers
to a form or a `pick`. A terminal that cannot be restored is the thing to report as a bug: dock restores the settings, shows the
cursor and erases what it drew on normal exit, Ctrl-D, an error, SIGTERM, SIGHUP, SIGQUIT (Ctrl-\) and Ctrl-Z. In a background job (`dock ... &`) it leaves the
terminal's modes alone. If the live drawing ever
misbehaves in your terminal, `DOCK_PLAIN=1` turns it off. A resize redraws at the new width; when the window is made
narrower, dock climbs over the old lines as many rows as a reflowing terminal made of them. A terminal that does
not reflow may lose a line or two above the drawing.

Behaviour change: bare `dock` on a terminal now opens the shell instead of
printing help (`dock help` still prints it; piped stdin still prints help).

Behaviour change: a command that declares typed inputs has its arguments checked
by dock before the plugin starts (usage errors exit 2). A value of several words
must be quoted, and a non-number for an `int` input is dock's "must be an integer"
error. dock reads anything starting with `-` as a flag, so a negative number goes
after `--`.

### Find plugins before installing

dock can read the `plugin.toml` of plugins that are not installed, from local catalog folders you list in
`~/.dock/config.toml`. It only reads the manifests: nothing is built, started or copied.

```toml
[catalog]
paths = ["~/projects/github/dock/plugin", "/opt/dock-plugins"]
```

Each entry is an absolute path or starts with `~` (a relative path is an error, as is any other key in `[catalog]`).
An entry that holds a `plugin.toml` is one plugin; otherwise each immediate subfolder with a `plugin.toml` is one
plugin (deeper folders are not searched). A missing entry, or a plugin whose manifest does not load, is skipped with
a warning. After the `[catalog]` paths, dock also reads the `plugins/` folder of the checkout it runs from (the
built-in plugins; skipped silently when there is none, as in a packaged install), so `search`, hints and
`dock plugin install <id>` find them with no config. When an id is in both, the `[catalog]` copy wins.

`dock do "<request>"` gives the brain only your installed plugins, and dock never installs a plugin while it plans,
routes or runs: install the plugins you need first with `dock plugin install`. If the planned flow names a plugin that
is not installed, dock prints `dock plugin install <id>` for it and exits 1 before showing the flow. `dock flow run`
and `dock flow check` do the same. Only `dock plugin install` and `dock plugin update` read the catalog to add plugins.

#### Flow templates

`dock flow run <name> [param=value...]` and `dock flow check <name>` also take the name of a template: a flow file with
a `[template]` table (`description`, optional `keywords`). A file in the current folder with that name wins over a
template. Built-in templates live in the checkout's `templates/` folder; yours go in `~/.dock/templates/<name>.toml`
(`$DOCK_HOME/templates`) and win on the same name. `dock flow list` prints each template, its params and whether
it is `available` or which plugins are `missing`. `dock do` offers the available templates to the brain, which may answer
with one and its params instead of planning steps. Run, check, render and approval are the same as for any flow.

A command may list `keywords` in its `[[commands]]` entry (a list of non-empty strings) so people can find it:

```toml
[[commands]]
name = "greet"
summary = "Greet someone: greet [name]"
keywords = ["greet", "welcome"]
```

`dock search <word>...` (also in the shell) lists the commands of installed plugins for which every word
is a case-insensitive part of the command's name, summary or one of its keywords. It reads commands only, not plugin
ids or descriptions. One line per command, sorted by name then plugin id, with the plugin id and version and either
`installed` (plus `catalog has <version>` when the catalog holds another version). Catalog-only commands are not
listed. Exit 0 with a match, 1 with none, 2 without a word.

When a command is not installed but a catalog plugin has it, the "unknown command" error names that plugin and how to
install it (`dev.dock.dm 0.2.0 in the catalog has it (installed: 0.1.0)` when that plugin is installed at another
version); nothing is installed or started. `dock plugin install <id>` installs a catalog plugin by its id (an
existing folder is still a path; an id found in several catalog folders must be installed by path), and
`dock plugin info <id|path>` shows a plugin's manifest, with its keywords and `installed: no (<folder>)` (or
`installed: yes, <version> (<path>)` when that plugin id is installed), without installing it. Running a command of an installed plugin never reads the catalog.

### Update plugins from the catalog

`dock plugin update [--dry-run] [--yes] [<id>...]` (also in the shell) compares installed plugins with the catalog and
installs the newer ones. Without ids it checks every installed plugin; with ids, only those. It needs `[catalog]`
paths in `config.toml`.

Versions must be dotted numbers (`0.10.0`, `1.2`); they are compared part by part as integers and trailing zeros are
ignored (`1.0` equals `1.0.0`). A plugin is updated only when the catalog version is strictly newer. When several
catalog folders hold the same id, the highest version wins; if two or more folders tie for the highest, that plugin
is an error naming each folder and nothing changes. A catalog copy whose version is not dotted numbers is ignored
with a warning, and so is an installed plugin with such a version (an error when you named it).

An update installs the catalog copy like `dock plugin install <folder>`, then removes the old version's folder
under `plugin/<id>/` and, best effort, its `dock/<id>:<old>` image. A copy that cannot be installed leaves the old
version in place. In the shell, a running copy of the plugin is stopped just before it is updated.

`--dry-run` (before or after the ids) prints `would update <id> <old> → <new>` and changes nothing. Output is
`updated <id> <old> → <new>` per plugin, `all plugins up to date` when nothing was newer, and `<id> <version> is up to
date` for a named current plugin. A named id that is not installed or not in the catalog is an error. Plugins are
processed in id order and one failure does not stop the others. Exit 0 when all went well, 1 when any failed, 2 for an
unknown option.

### Schedule

`dock schedule` runs a command or flow at a set time or on a repeat, with no terminal open (macOS only):

```
dock schedule add --daily 07:30 dm url=https://example.com/a.zip
dock schedule add --weekly mon,fri 18:00 --retries 2 dm url=https://example.com/a.zip
dock schedule add --every 6h --yes flow run backup.flow.toml
dock schedule add --at 02:00 --yes flow run reel topic="baby story"
dock schedule list
dock schedule rm 2
dock schedule on
dock schedule off
```

- `add` saves a schedule; `list` shows each one with its next run and last result; `rm` deletes one (a job already
  queued or running stays). `on` starts the agent that runs them, and `off` stops it.
- If the Mac slept or was shut down past one or more times, each schedule runs once, late.
- `off` keeps the schedules. Times that pass while it is off do not run later. A job the agent is running is cancelled,
  and queued ones stay.
- `on` saves your `PATH`, `LANG`, `LC_*`, `TZ` and `DOCK_*` settings, but leaves out secrets. Run it again after you
  change one.
- macOS may ask to let Python use your folders, and may ask again after a Python upgrade.
- Docker (or Podman) must be running.
- After `dock plugin update`, scheduled flows that use the updated plugin fail until you remove and add them again.
- `dock status` has a `schedule` section, and `dock doctor` checks that the agent is on, that its dock path exists and
  that it checked lately.

See Schedule in the [root README](../../README.md#schedule) for the details.

### Choosing the folders: `--out`, `--in` and `[paths]`

```
dock [-v] [--in DIR] [--out DIR] <command> ...      e.g.  dock --out ~/out shell
```

Options go **before** the command; one after it (such as `dock dm --out x`) belongs to the plugin. `--out DIR`
replaces the current folder for plugins with `fs:write:cwd`: dock creates it (with parents), mounts it read-write and
runs the plugin there, and a `dock shell` or `dock do` started with it uses it throughout. The same settings can live in
`$DOCK_HOME/config.toml`; a flag beats the file, the file beats the current folder:

```toml
[paths]
in  = "~/inbox"     # mounted read-only for plugins with fs:read:in
out = "~/dock-out"
```

Values must be absolute or start with `~`; an unknown key, a non-string, a relative path or `in`/`out` outside `[paths]`
is an error naming the file. The out folder gets the same refusals as the current folder (the filesystem root, your home
directory, anything above it, the dock home), naming `--out` or `[paths] out`. When it is set, permission prompts show
`fs:write:cwd → ~/dock-out`. With neither a flag nor `[paths]`, nothing changes.

`--in DIR` is the folder plugins with the `fs:read:in` permission can read: it is mounted **read-only** at the same
path and the plugin is told it in `invoke.in_dir`. Without `--in` it is the out folder. It must exist and gets the same
refusals as `--out`. Run-time prompts show `fs:read:in → ~/inbox (read-only)`. The one exception: when the in folder is
the out folder and the plugin also has `fs:write:cwd`, the folder is mounted read-write and the prompt says
`fs:read:in → ~/o (same folder as fs:write:cwd, read-write)`. A `[paths] in` is checked when a plugin with `fs:read:in`
launches, not at startup, so a stale one fails only those plugins (the message names `[paths] in`). If `--in` is given
and no plugin in the run declares `fs:read:in`, dock says `dock: --in ignored: no plugin in this run reads it` once on
stderr and goes on (not in `dock shell`, which stays silent; a `[paths] in` default never warns). The read-only mount
is recursive only on Docker 25 or newer with Linux kernel 5.12 or newer; on older systems a mount inside the in folder
may stay writable.

### Permission prompts

A plugin's `[capabilities]` can ask for `permissions` (only `network`, `fs:write:cwd` and `fs:read:in` exist; any other entry, or a
value that is not a list of strings, makes the manifest invalid and the install fail) and `env` (host variables passed into
its container). `dock plugin install [--yes] <path|id>` and `dock plugin update` (also in the shell) ask before they
grant them. The request is listed on stderr, in this order: `network`, `fs:write:cwd`, `fs:read:in`, then
`env <NAME>` per variable:

```
dev.example.tool 0.1.0 asks for: network, env MY_API_KEY
Install it? [y/N]
```

`y` or `yes` (any case) approves; anything else, an empty answer or end of input declines (`not installed`, exit 1;
an update prints `skipped <id>: new permissions not approved`, keeps the old version and is not a failure). Ctrl-C
cancels. Nothing is written to `~/.dock` and no container runtime is called before approval; the plugin folder is copied once
into a private temporary folder, and the request shown and the files installed both come from that copy, so changing
the source while the question is open cannot add grants. A plugin that asks for nothing
installs without a question.

When the plugin is already installed, only grants it did not have are asked, as `<id> <old> → <new> adds: <grants>`;
an update asks per plugin right before it updates it, and dropped grants need no approval. `update --dry-run` shows
`(adds: <grants>)` on the `would update` lines and never asks.

`-y` or `--yes` (any position) approves without asking; the request is still printed. Without a terminal (stdin or stderr is not
a TTY, which includes a piped `dock shell`) dock never reads stdin: without `--yes` it prints
`dock: <request>; rerun with --yes to approve` and installs nothing for that plugin (exit 1).

**Behaviour change:** scripts and CI that install a plugin with permissions or env without a terminal now need
`--yes`. Installs of plugins that ask for nothing (such as `dm`) are unchanged.

### Plugin servers

A plugin whose work needs a program on the host (a model server, the radio player) declares it in `plugin.toml`:

```toml
[server]
cmd = "uv"                                   # a program on PATH, or a path inside the plugin folder (bin/serve)
args = ["run", "--project", "server", "python", "server/src/serve.py"]
port = 7864                                  # 1024-65535; the server listens on 127.0.0.1:<port>
health = "/health"                           # optional, default /health: must answer 200 when it is up
start_timeout = 30                           # optional, default 60 (1-1800): seconds to wait for it to answer
```

dock gives the server `DOCK_SERVER_PORT` (the `port` above), so it listens where the plugin's container looks.
It runs in the plugin folder with a short allowlist of variables (`PATH`, `HOME`, `USER`, `LOGNAME`, `LANG`,
`TMPDIR`, `LC_*`) plus the `DOCK_*` names the plugin lists in `[capabilities] env`; nothing else from your
environment.

**The grant.** Running a program on the host is a permission of its own, `host:server`, shown at install and update
as `host:server (<command line> on port <port>)`. It names the exact command line and port. `--yes` never grants it:
only a typed `y` does (without a terminal the plugin installs without it, and dock says to rerun interactively).
If the command, the arguments or the port change in an update, it is asked again. Without the grant dock never
starts the server.

**Auto-start.** Before a command of such a plugin runs, dock asks `health` on the port. If it answers 200, nothing
starts (a server you started yourself is used, and never stopped by dock). Otherwise dock starts the granted
command, says `starting <name> server… (log: <path>)`, and waits up to `start_timeout` seconds for it. Its output
goes to `~/.dock/logs/<plugin id>-server.log`. A server that exits, never answers, or finds the port taken by
something else is an error that names the log. What dock started is recorded in `~/.dock/servers.json` (id, pid,
process group, port, start time); a record whose process is gone is dropped.

**Servers of other plugins.** A plugin that calls another plugin's server lists that plugin's id in `uses_servers` in its `plugin.toml`. dock then checks and starts those granted servers, in order, before the plugin runs; it asks for no new grant. If one is not installed, has no server, or was never approved, the run exits 1 and says to run `dock plugin install <id>`.

**Stopping.** `dock <command>` from outside the shell leaves the server it started running, so the next command is
fast; stop it with `dock server stop <id>`. The shell stops what it started when it ends (see "Interactive shell").
`dock plugin remove` and `dock plugin update` stop the plugin's server too.

```
dock server list           one line per server dock started: id, port, pid, uptime (3m12s), health (ok / not answering)
dock server stop <id>      stop one: prints "stopped <id>"; an id dock started no server for exits 1
```

With none running, `server list` prints `no servers started by dock`. In the shell the same are `/servers` and
`/servers stop <id>`.

### Mesh: use another machine's servers

Machines on the same LAN can lend each other their model servers. The plugin has to be **installed on both machines**
(the one that runs the server, and the one that borrows it: dock reads the server's port from the local copy). `llm`
(Ollama) needs no plugin on the serving side.

```
dock mesh pair [--port 7900]      on one machine: shows a 6-digit code (valid 2 minutes) and waits
dock mesh join [--address host[:port]] [--name <name>]
                                  on the other: finds the pairing machine and asks for the code (without echo)
dock mesh peers                   paired machines: name, fingerprint, address, online, what each shares
dock mesh serve <server>... [--background] [--port 7900]
                                  share installed plugin servers (their short name, e.g. `transcribe`) or `llm`
dock mesh stop                    stop the background gateway
dock mesh use <server> <peer>     run <server> on <peer> instead of here
dock mesh use <server> --auto     run <server> on the best online peer, picked on every run
dock mesh use <server> --local    run it here again
dock mesh routes                  list the routes (server and peer, or `auto`)
dock mesh forget <peer>           unpair, and drop that peer's routes and consents
dock mesh share weights on|off|status
                                  let paired machines copy your plugins' model weights (default off)
dock mesh share jobs on|off|status
                                  let paired machines send you jobs to run here (default off; see "Running jobs")
dock mesh pull <plugin>           copy a plugin's missing model weights from a paired machine (command name or id)
```

**Routing.** `dock mesh use <server> <peer>` sets one route per server name (a plugin's short name, or `llm`),
stored in `~/.dock/mesh/routes.json` (mode 0600). A plugin that uses a routed server no longer starts it here: dock
listens on the server's usual port on `127.0.0.1` for the length of the run only (it is stopped when the run ends, and
checked again before the next one), and each connection the plugin makes
(through `host.docker.internal`) is carried over TLS to the peer's server. For `llm` the port is `11534`, so a local
Ollama on `11434` can keep running, and the llm plugin gets `DOCK_LLM_URL=http://host.docker.internal:11534`.
If a route is set and the peer is down, not sharing the server, or the port is taken here, the run fails and says
which; it never falls back to a server on this machine. Remove the route to go local. A route remembers the
fingerprint of the peer it was set for: if that peer is forgotten and another machine is paired under the same name,
runs fail until you run `dock mesh use <server> <peer>` again. A plugin that is itself the routed server, run directly
(`dock <command>` of that plugin), still starts its server on this machine; only plugins that use it are routed.
If `mesh/routes.json` is damaged every run that uses a server fails (it never reads as "no routes"): repair the file, or
delete it and set the routes again.

**Servers that stay here.** A plugin with `local_only = true` in its `[server]` is never shared or routed:
`dock mesh serve` and `dock mesh use` say that it only works on this machine. A route that already exists for its name
(set before the plugin became `local_only`, or for another plugin with the same short name) is not followed: a plugin
that uses the server stops with that message until you run `dock mesh use <server> --local`. Jobs from paired machines
that run it, or a plugin that uses its server, are refused too (see "Running jobs").

**Details.** `dock mesh peers` shows, under each online peer, what it reports: GPU (cuda, mps or none, its name and
memory), free and total memory, cpus, OS and architecture, its dock version, and for each server it shares whether it
is running and how many mesh sessions use it (`idle`, `n sessions`, `stopped`). A value a peer cannot detect shows as
`?`. A peer running an older dock does not answer this and shows `details unknown`; it is still listed and usable.

**Automatic routing.** `dock mesh use <server> --auto` (kept in `mesh/auto.json` under the dock home, `DOCK_HOME`, default `~/.dock`, beside `routes.json`; `use <server> <peer>` or
`--local` replaces it, and `dock mesh forget` leaves it) asks every paired peer at once on each run and picks the best
online peer that shares the server: not busy first, then the best GPU (cuda, mps, none, unknown), then the most free
memory, then the lowest round trip, then the name. Peers with an older dock rank after every peer that reports details.
It says which peer it chose (`lipsync: on gpubox (auto: cuda, idle)`) and keeps it for that run (for `llm`, for the
session's forwarder, and every `llm.chat` is checked against it). It never picks this machine: if no peer is online,
sharing the server and allowed, the run fails and names each peer with the reason. Consent is asked once per plugin,
server and peer, and a "no" moves on to the next peer. Without a terminal it uses the best peer already allowed, says
which better one it skipped, and fails with a hint to run once in a terminal when none is allowed. "Idle" counts mesh
sessions only; free memory is a hint, not a guarantee.

**Consent.** The first time a plugin would use a server on a peer, dock asks `Allow <plugin id> to use the <server>
server on <peer>? [y/N]` and keeps the answer per plugin, server and peer (and the peer's fingerprint); the plugin
that calls `llm.chat` is asked in its own name, and checked on every chat. `--yes` never answers it. Without a terminal
(a queued job, a pipe) a first use fails with a message saying so: run it once as a one-shot `dock <command>` to be
asked. The live `dock shell` and `dock server` do not ask either. While a routed run is active, any local process and
any container with network access can reach that peer's server through the forwarder's port.

### Sharing model weights

A plugin that lists its model files in `[weights]` of its `plugin.toml` (and ships a generated `weights.lock.json` with
the size and hash of every file) can get them from a paired machine on your LAN instead of the internet.

- `dock mesh share weights on` lets paired machines copy the weights of your installed plugins; `off` stops it at the
  next request, `status` shows the setting. It is **off by default**, stored in `~/.dock/mesh/share.json` (mode 0600).
  Sharing only works while the gateway runs: `dock mesh serve --background` (with no server name it shares weights only).
- `dock mesh pull <plugin>` (command name or plugin id, e.g. `bgremove`) asks every paired peer which of the plugin's
  files it has, picks the one that has them all (else the most, then the fastest), and copies what is missing, with a
  progress line on a terminal. It prints `bgremove: 5 files, 170.3 MB from studio (4.2 s)`, `bgremove: already present`
  (nothing is asked of any peer), or `bgremove: no sharing peer has these weights; they will download from the internet
  on first use`, then one `skipped <path>: <reason>` line per file it could not copy (when peers answered but nothing
  could be copied it says `bgremove: nothing could be copied` first). A file a peer refuses (`not available`) is
  skipped and the peer's other files are still taken; any other failure moves on to the next peer. Exit 0 when nothing
  is missing afterwards, else 1.
- Every file is checked against the plugin's lock (size, then sha256, or the git blob sha1 for small Hugging Face files)
  while it is written to a temporary file, and moved into place only when it matches: a corrupt or cut-off copy leaves
  nothing behind (`hash mismatch`). A peer is only asked for "file number N of the lock", never for a name or a path,
  and the size it announces must equal the lock's.
- The sharing side sends a file only when it was hashed against the lock (done in the background when the gateway
  starts), still has the size and modification time it had then, and lies inside the plugin's weights folder; both
  machines need the plugin installed with the same `weights.lock.json` (otherwise: `different weights`). A peer on an
  older dock answers `unknown op` and is skipped.
- Right after `dock mesh serve` starts, the background check may still be running, so a pull may see fewer files for a
  short time (the peer offers only what it has checked so far); pull again a little later. The check does not run
  while sharing is off, and starts on the first request after you turn it on.
- A sharing machine serves at most 4 weight copies at once (2 per peer; more are answered `busy` and the puller tries
  the next peer) and ends a copy that averages under 64 KiB/s after its first 30 seconds. A lock with more than 12000
  files cannot be shared (the lock tool warns, a pull reports `too many files to share`).
- Hugging Face files go to `~/.cache/huggingface/hub` (the folder dock's servers read; `HF_HOME` is ignored), in the
  layout `from_pretrained(..., revision=<pinned revision>)` finds. Other files go to the folder the plugin declares
  (for example `DOCK_LIPSYNC_CACHE`, default `~/.cache/dock/lipsync`).
- Before a plugin's server starts, dock also copies missing files from a sharing peer by itself (`[mesh] weights_timeout`
  in `~/.dock/config.toml`, seconds, default 600, `0` turns it off). It says nothing when you have no paired machine,
  and "no paired machine had them" at most once per run.
- Plugins pin the exact model revision their files were locked at. If you already cached another revision of a model
  (an older dock, or a newer `main`), the pinned one is not in your cache yet: it downloads once, unless a paired
  machine shares it, in which case the automatic copy (or `dock mesh pull <plugin>`) fetches it from there instead.
- Large Hugging Face files that a recent `huggingface_hub` stores in the shared `hub/blobs` folder are found and shared
  too; any other link leaving the model's own folder is ignored.
- A paired machine that can copy your weights can read those files: turn sharing on only for models you are free to share.

### Running jobs on another machine

`dock jobs` sends a long plugin command or flow to an idle paired machine, which runs it while you do something else;
you list it, read its output and fetch its files later. The commands are in the root [README](../../README.md#running-jobs-on-another-machine).
This section is the machine that **receives** jobs.

- `dock mesh share jobs on` lets paired machines send you jobs; `off` refuses new ones at the next request and stops
  running queued ones from starting (they stay queued), `status` shows the setting and how many jobs are queued and
  running (`status` only reads: it makes no folder). It is **off by default**, stored with the weights setting in
  `~/.dock/mesh/share.json` (mode 0600). Jobs only run while the gateway runs: `dock mesh serve --background` (with no
  server name it shares whichever of jobs and weights is on);
  turning sharing on needs no restart, but the gateway must have been started by a `dock` it can find
  (`dock mesh serve` warns when it cannot).
- Jobs are kept **outside the dock home**, in `~/.dock-jobs/<number>/` (mode 0700: the job, `in/`, `out/`, `flow.toml`
  and `log`; the folder is `<DOCK_HOME>-jobs`, beside the dock home, and also holds the `next` counter). It has to be
  outside because dock refuses to mount any folder inside or above the dock home, and a job's `--in`/`--out` are
  mounted. Choose another place with `[mesh] jobs_dir = "~/somewhere"` in `~/.dock/config.toml` (absolute, `~`
  allowed); a folder that is the dock home, inside or above it, your home, above it, relative or a symlink is refused
  with the reason (the same check runs when `mesh serve` starts with jobs on, which then refuses to start; with jobs
  off a bad folder is only mentioned in the gateway log and nothing is created). Changing `jobs_dir` needs a gateway
  restart, and jobs queued in the old folder are not picked up. `share.json`, `sent.json` and the rest stay in
  `~/.dock/mesh/`. Jobs run
  one at a time, as a `dock` command started by the gateway, with no terminal and no input (`stdin` is empty). A
  plugin that asks for consent or input is refused or sees end of input, so the job fails with the reason in its log
  instead of waiting. Plugin permissions are your own: the usual sandbox applies, and a flow runs only if its permissions
  here equal the ones the sender approved.
- Limits: 2 GB and 1000 files of input per job, 20 queued jobs per sender (100 in all), 10 GiB of finished jobs kept per
  sender (the oldest finished ones are deleted to make room), finished jobs deleted after 7 days, an upload that stops for
  10 minutes deleted, a log capped at 64 MiB (it ends with `dock: log truncated`), and at least 1 GiB of free disk left.
  Only new or changed files under the job's `out/` folder come back to the sender (a flow's work folder is not kept,
  `--keep` is refused).
- A job is only accepted when every plugin it needs is installed here **at the same version**; it fails (`plugin X is now
  1.2`) if that changes before it starts. A sender sees and controls only its own jobs. If the gateway stops while one
  runs, it ends as `failed` (`interrupted`) after the restart; queued jobs still run.
- A job that runs a plugin whose server is `local_only`, or a plugin that uses such a server, is refused (`plugin X only
  runs on its own machine`), as a command or as a step of a flow. This is checked when it arrives, before every start (a
  retry included) and again before each plugin starts. A job is also refused while a plugin it runs cannot be loaded,
  for example during a reinstall; retry it then.
- **Security.** A paired machine can make yours run any installed plugin command (except those of a `local_only`
  plugin or of one that uses its server) with arguments and files it chooses, in the plugin's normal sandbox and with
  your plugins' permissions, unattended. Only pair and turn this on for machines you trust. Senders are identified by the
  pinned certificate of the pairing, not by name; `dock mesh forget <peer>` makes its queued jobs fail (`sender is no
  longer paired`). File names are checked (no `..`, absolute paths or links), sizes and hashes are checked on both
  sides, and `jobs log`, `get` and `list` only show a sender its own jobs.

**Security.**
- A paired machine gets **full access to everything it is shared**; for `llm` that is the whole Ollama API, pull and
  delete included.
- Only private LAN addresses connect (loopback, 10/8, 172.16/12, 192.168/16, link-local); Tailscale's `100.64.0.0/10`
  is refused. Do not pair on a network you do not trust.
- Pairing needs the 6-digit code shown on the other machine; five wrong tries close the window. Type it only into
  `dock mesh join`.
- A server the gateway starts for a peer keeps running after `dock mesh stop`.
- `dock mesh forget <peer>` ends its sessions within about two seconds and removes its routes and consents.

### Host your own API

`dock host` runs your own Python web API from a folder in a sandboxed container, on `127.0.0.1` only.

```
dock host ./my-api                      # build and start; prints the URL
dock host ./my-api --name api --port 9001 --env KEY=value
dock host list                          # name, port, status (running, exited N), folder
dock host logs api [-f] [--tail 50]
dock host stop api                      # or: dock host stop --all
```

Options: `--name` (default: the folder name), `--port` (default: a free one), `--app mod:obj`, `--cmd <command>`,
`--env K=V` (repeatable), `--replace` (replace a running app of that name), `--rebuild` (force a build), `--allow-root`, `--yes`.

**Detection.** A `pyproject.toml` (installed with uv, using `uv.lock` when present) or a `requirements.txt` is
required. The app is found by reading `main.py`, `app.py`, `app/main.py`, `src/*/main.py` and `*/wsgi.py` (never
running them): FastAPI and Starlette are served by uvicorn, Flask and Django by gunicorn. Name the app with
`--app main:app` when there are several, or run any command with `--cmd` (it must listen on port 8000).

**Your own Dockerfile.** If the folder has a `Dockerfile` it is built as it is, with the folder as the context and
its own `.dockerignore`; secret-looking files (`.env*`, `*.pem`, `*.key`, `.netrc`, `.git`) that it does not
exclude are named in a warning before the build. An image that would run as root (`USER root`, `0`, `0:0`,
`root:<group>`) is refused unless you pass `--allow-root`, which runs it as root with a warning. A `VOLUME` the
image declares stays writable despite the read-only filesystem (a warning names the paths); it is removed
with the app. `--app` is refused; `--cmd` replaces the image's CMD. The container port is the lowest
tcp port the image `EXPOSE`s (8000 if none; the choice is printed), published on `127.0.0.1:<port>`. An image's
`USER` is kept; without one the app runs as 10001:10001 and a warning says the image might not support it.

**Caching.** The image is tagged `dock-host/<name>:<hash>` of the generator version (with the pinned uv image
version), the Dockerfile, the dependency files (`pyproject.toml`, `uv.lock`, `requirements.txt`), the folder's full
path and a fingerprint of the build context (the path, size and modification time of every file the ignore rules
let through). Changing code, or building another folder of the same name, therefore builds again; otherwise the
image is reused and a note says so, and the image's folder label is checked too. `--rebuild` only forces a build.
Older images of the app are removed after a successful start, and the image of a start that failed is removed.

**Consent.** The first time a plugin would use a server on a peer, dock asks `Allow <plugin id> to use the <server>
server on <peer>? [y/N]` and keeps the answer per plugin, server and peer (and the peer's fingerprint); the plugin
that calls `llm.chat` is asked in its own name, and checked on every chat. `--yes` never answers it. Without a terminal
(a queued job, a pipe) a first use fails with a message saying so: run it once as a one-shot `dock <command>` to be
asked. The live `dock shell` and `dock server` do not ask either. While a routed run is active, any local process and
any container with network access can reach that peer's server through the forwarder's port.

**Security.**
- A paired machine gets **full access to everything it is shared**; for `llm` that is the whole Ollama API, pull and
  delete included.
- Only private LAN addresses connect (loopback, 10/8, 172.16/12, 192.168/16, link-local); Tailscale's `100.64.0.0/10`
  is refused. Do not pair on a network you do not trust.
- Pairing needs the 6-digit code shown on the other machine; five wrong tries close the window. Type it only into
  `dock mesh join`.
- A server the gateway starts for a peer keeps running after `dock mesh stop`.
- `dock mesh forget <peer>` ends its sessions within about two seconds and removes its routes and consents.

### Host your own API

`dock host` runs your own Python web API from a folder in a sandboxed container, on `127.0.0.1` only.

```
dock host ./my-api                      # build and start; prints the URL
dock host ./my-api --name api --port 9001 --env KEY=value
dock host list                          # name, port, status (running, exited N), folder
dock host logs api [-f] [--tail 50]
dock host stop api                      # or: dock host stop --all
```

Options: `--name` (default: the folder name), `--port` (default: a free one), `--app mod:obj`, `--cmd <command>`,
`--env K=V` (repeatable), `--replace` (replace a running app of that name), `--rebuild` (force a build), `--allow-root`, `--yes`.

**Detection.** A `pyproject.toml` (installed with uv, using `uv.lock` when present) or a `requirements.txt` is
required. The app is found by reading `main.py`, `app.py`, `app/main.py`, `src/*/main.py` and `*/wsgi.py` (never
running them): FastAPI and Starlette are served by uvicorn, Flask and Django by gunicorn. Name the app with
`--app main:app` when there are several, or run any command with `--cmd` (it must listen on port 8000).

**Your own Dockerfile.** If the folder has a `Dockerfile` it is built as it is, with the folder as the context and
its own `.dockerignore`; secret-looking files (`.env*`, `*.pem`, `*.key`, `.netrc`, `.git`) that it does not
exclude are named in a warning before the build. An image that would run as root (`USER root`, `0`, `0:0`,
`root:<group>`) is refused unless you pass `--allow-root`, which runs it as root with a warning. A `VOLUME` the
image declares stays writable despite the read-only filesystem (a warning names the paths); it is removed
with the app. `--app` is refused; `--cmd` replaces the image's CMD. The container port is the lowest
tcp port the image `EXPOSE`s (8000 if none; the choice is printed), published on `127.0.0.1:<port>`. An image's
`USER` is kept; without one the app runs as 10001:10001 and a warning says the image might not support it.

**Caching.** The image is tagged `dock-host/<name>:<hash>` of the generator version, the Dockerfile and the
dependency files (`pyproject.toml`, `uv.lock`, `requirements.txt`). When that image exists the build is skipped
and a note says so. The app code is copied into the image, so after changing code pass `--rebuild`. Older images
of the app are removed after a successful build.

**Consent.** The first build of a folder runs its dependency installs (and its Dockerfile) with network access,
so `dock host` asks first. `--yes` answers it; without a terminal and without `--yes` it is refused. The answer is
remembered per folder in `<dock home>/host/consent.json`.

**Generated builds.** The folder's `.dockerignore` is joined with `.venv`, `__pycache__`, `.git*`, `.env`, `.env.*`,
`*.pem`, `*.key` and `.netrc`, so those are not copied into the image (an app that reads a `.env` file there must be
given the values with `--env`).

**Sandbox.** Non-root user, all capabilities dropped, `no-new-privileges`, read-only root filesystem with a
writable `/tmp`, no restart policy, published on `127.0.0.1` only. The app sees only the `--env` values you give,
never your own environment.

**Limits.** Tested with Docker; Podman is untested. The ignore file of a generated build needs BuildKit (the classic
builder sends the ignored files along; they only make the image bigger). Code is copied into the image; an app that
writes outside `/tmp` fails (a declared `VOLUME` aside); a crashed app stays `exited N` in `dock host list`
and is not restarted.

### dm

`dm` is a bundled plugin (`dev.dock.dm`) that downloads one http(s) URL, the content of a `.torrent` file, or a magnet link into the current folder:

```sh
uv run dock plugin install ../../plugins/dm  # by path, or `uv run dock plugin install dev.dock.dm` from the catalog
uv run dock dm https://example.com/file.tar.gz
uv run dock dm https://example.com/file.tar.gz -o name.tar.gz     # a file name, or a path in an existing subfolder
uv run dock dm https://example.com/file.tar.gz -d downloads       # an existing subfolder; the name comes from the URL
uv run dock dm ubuntu.torrent                                     # a .torrent file in the current folder
uv run dock dm dataset.torrent -d downloads --stall-seconds 60    # same -o and -d rules; give up sooner
uv run dock dm "magnet:?xt=urn:btih:<hash>&tr=<tracker>"          # a magnet link (quote it: the shell sees `&`)
uv run dock dm https://example.com/file.tar.gz --no-resume        # throw an old partial away, start from zero
uv run dock dm pack.torrent --list                                # list a torrent's files (see Choosing files)
```

The install prompt shows `network, fs:write:cwd`: `network` to fetch the URL, `fs:write:cwd` to save the file in
the folder you run it from.

- It never overwrites: an existing `name.ext` gives `name (1).ext`, `name (2).ext`, and so on.
- The download goes to a hidden `.name.<key>.dm-part` file first and is moved into place only when complete, so a
  partial file is never visible. On Ctrl-C or a failure that may succeed on a retry it is kept and the next run
  continues it (see [Resume](#resume)); on any other failure it is removed.
- URL credentials, the query and the fragment are never printed.
- `-o` and `-d` cannot leave the current folder, and `-o` with `-d` together is a usage error (exit 2).
- Like every plugin with `fs:write:cwd`, it will not run in your home folder itself (dock's cwd rule).

#### Torrents

An argument that ends in `.torrent` (any case) and names an existing file inside the current folder is a torrent;
`dm https://example.com/x.torrent` still downloads that file over HTTP. A `.torrent` outside the current folder
is not visible to `dm` (only the current folder is mounted in its container), so it is treated like any other argument
and fails as an invalid URL.

```
$ uv run dock dm ubuntu.torrent
saved ubuntu-24.04.iso (2.6 GB, 1 file)
$ uv run dock dm dataset.torrent -d downloads
saved downloads/dataset (1) (310.5 MB, 42 files)      # downloads/dataset already existed
```

- **Supported:** v1 torrents with one file or many, from HTTP(S) and UDP trackers (`announce` and `announce-list`).
  Magnet links are covered [below](#magnet-links), and the DHT [here](#the-dht). Peer exchange is receive-only (see
  [below](#the-dht)). Not supported yet: v2-only torrents, choosing files, and `.torrent` files given as a URL.
- **One file or a folder:** a single-file torrent saves one file; a multi-file torrent saves a folder with the
  torrent's name and its files in it, empty files included. The `(1)`, `(2)` naming of an existing name applies to
  both, and `-o` names the file or the folder. Paths in the torrent that would leave the folder (`..`, absolute
  paths, a file that is also a folder) are refused, so nothing is written outside the target.
- **Every piece is checked** against the torrent's hashes before it is stored. A peer that sends a bad piece or data
  nobody asked for is dropped and not contacted again. As for HTTP, the work happens in a hidden `.dm-part` file or
  folder that is moved into place only when complete; an interrupted torrent can be resumed (see [Resume](#resume)).
- **Outbound only, nothing listens.** `dm` connects to the peers the tracker gives it and never opens a port, so
  swarms where most peers cannot accept connections can be slow, or have no reachable peers at all.
- **It uploads while it runs.** To the peers it has connected to, `dm` serves the pieces it has verified (four
  unchoke slots plus one rotating every 10 seconds) until the download ends. Peers and trackers therefore see your
  IP address. There is no seeding after the download completes: every connection closes.
- **Stalls:** with no verified piece for 120 seconds and no connected peer it fails with `no peers found`; with
  peers connected but still nothing for 300 seconds, `stalled: no progress for 5 minutes`. `--stall-seconds N`
  (at least 1) sets the first time; the second is 2.5 times it.
- **Errors** are one line, prefixed with the torrent name, for example `dm: data.torrent: no peers found`,
  `tracker error: <reason>`, `invalid torrent: unsafe path`, `invalid torrent: conflicting paths`, or
  `cannot write to <folder>: <reason>`. Exit code 1, as for a failed HTTP download.
- **The live view:** in a terminal a torrent shows a bar for each of the 8 largest unfinished files (at most 28
  files get one in a run), a total bar, a small panel (download and upload speed, peers connected of known, ETA,
  ratio) and a table of up to 10 peers with their address, client and speeds. It updates at most 5 times a second.
  Piped (`dm x.torrent 2>log`), each finished file and the total print one line, followed once by the final panel and
  peers table. A magnet link shows `fetching metadata` as a bar without a percentage until the metadata arrives.
- **Privacy:** tracker URLs are never printed, and peer addresses appear only in that peers table (on your screen, or
  in the piped stderr), never in logs or errors (except with `-v`). A login in a
  tracker URL (`user:pass@host`) is stripped and not sent, so trackers that require one will not work.
- **Private and loopback addresses:** trackers and peers from a tracker or a magnet on private, link-local or loopback
  addresses are contacted like any other BitTorrent client does (the DHT is stricter, see [below](#the-dht)); a
  torrent can therefore make `dm` open connections to hosts on your network.
- **Limits:** a torrent file over 10 MB, more than 100,000 files or about a million pieces, or very deep paths are refused; memory
  stays bounded (a 512 MiB download peaks well under 200 MB).

#### Magnet links

An argument that starts with `magnet:?` (any case) is a magnet link. `dm` fetches the torrent's metadata (its
info dictionary) from peers, checks it against the info-hash in the link, and then downloads exactly as for a
`.torrent` file: same naming (the torrent's own name, or `-o`), `-d`, piece checks, resume, serving while it runs and
stall rules. Quote the link: it contains `&`.

```
$ uv run dock dm "magnet:?xt=urn:btih:c9e15763f722f23e98a29decdfae341b98d53056&dn=Linux+ISO&tr=udp%3A%2F%2Ftracker.example%3A6969"
saved Linux ISO (2.0 GB, 1 file)
saved Linux ISO.torrent
```

- **Supported parameters:** `xt=urn:btih:` with a 40-character hex or 32-character base32 info-hash (any case);
  `tr` trackers (`http`, `https` and `udp`; other schemes are ignored) and `x.pe=host:port` peers (an IPv4 address,
  `[IPv6]` or a host name; invalid ones are ignored). `dn` is read but never used as a file name or printed. Other
  parameters are ignored. A link with no usable `xt`, with several different info-hashes, or whose only topic is a v2
  hash (`urn:btmh:`) fails with `invalid magnet link` or `v2-only magnet links are not supported`.
- **A link with only an info-hash works.** `dm` looks for peers in the [DHT](#the-dht) as well as through the link's
  trackers and `x.pe` peers. With `--no-dht`, a link with neither a tracker nor a peer fails at once, before any
  network use: `dm: magnet c9e15763…: magnet link has no trackers or peers (and the DHT is off)`.
- **Metadata fetch.** While it looks for peers the progress line reads `finding peers (DHT)` (when nothing else has
  found one yet), then `fetching metadata · N peers` with no percentage. The metadata is accepted only when its SHA-1 equals the info-hash, and the same limits as for a
  `.torrent` apply (at most 10 MiB, safe paths, file and piece limits). A peer that sends a wrong size, a wrong
  block or data nobody asked for is dropped. The stall rules apply (`no peers found`, `stalled: ...`).
- **Output and privacy.** A magnet is named in messages only as `magnet <first 8 hex digits>…`, never by the link,
  its name, tracker URLs or peer addresses.
- **The saved `.torrent`.** After a successful download `dm` also writes `<name>.torrent` next to it (with `-o x`,
  `x.torrent`), never over an existing file (`name (1).torrent`, and so on), and prints `saved <name>.torrent`.
  It holds the fetched metadata and the link's tracker URLs exactly as given, all in one tier. **A tracker URL
  can contain a passkey or another secret; it is written to that file as is.** If the file cannot be written `dm`
  warns `could not save <name>.torrent: <reason>` and still exits 0 with the download in place.
- **Resume.** The partial and its resume key are the same as for the `.torrent` of that info-hash, so a magnet
  continues a partial that `dm file.torrent` started and the other way round. Once the metadata is verified and the
  partial exists, `dm` stores the metadata in a hidden `.dm.<key>.dm-meta` file beside it; the next run reads it
  (only if its SHA-1 still equals the info-hash, otherwise it is deleted and fetched again) and asks no peer for
  metadata. `--no-resume` deletes the partial and that file. It is deleted on success, and when the partial is
  (a failure before any piece was verified); Ctrl-C keeps both.
- **Serving the metadata.** Once it has verified the metadata `dm` also hands it to peers that ask for it on its
  connections (up to 8 queued requests per peer); before that it answers such requests with a rejection.

#### The DHT

For every torrent and magnet that is not private, `dm` also looks for peers in the BitTorrent DHT (BEP 5), next to
the trackers and `x.pe` peers. This is what lets a magnet that has only an info-hash download, and it finds extra
peers for a torrent whose trackers are dead. While no peer is connected and no tracker has answered, the progress
reads `finding peers (DHT)`. It looks again every 5 minutes, or after 60 seconds when fewer than 5 peers are
connected, and stops when the download ends or is cancelled. With the DHT on, a torrent whose trackers all fail
no longer fails at once: it waits for the stall time (`--stall-seconds`) and then ends with `no peers found`.

```
$ uv run dock dm "magnet:?xt=urn:btih:c9e15763f722f23e98a29decdfae341b98d53056"      # no tracker: the DHT finds peers
$ uv run dock dm --no-dht file.torrent                                                # trackers and x.pe peers only
```

- **`--no-dht`** turns it off for that run: no DHT traffic and the node cache is neither read nor written. A magnet
  with no tracker and no peer then fails at once with `(and the DHT is off)`.
- **Private torrents** (`private` set in the torrent, BEP 27) never use the DHT, even without `--no-dht`. For a
  magnet this is known only once the metadata has arrived: the DHT lookups stop then, and the peers only they had
  found, which are not yet connected, are dropped.
- **Read-only, no port.** `dm` is a read-only DHT node (BEP 43): it only asks, with the `get_peers` query, never
  answers a node, never announces and never opens a listening port. It sends from one UDP port the system picks and
  accepts only the replies to its own queries. Work is bounded: at most 8 queries in flight, 300 per lookup and 50
  datagrams a second; replies are size-checked, parsed strictly and capped; and nodes or peers on private,
  link-local, loopback or reserved addresses are never used from the DHT.
- **Bootstrap hosts.** A lookup starts from the nodes in the cache (below) and from `router.bittorrent.com:6881`,
  `dht.transmissionbt.com:6881` and `router.utorrent.com:6881`. Their names are resolved by your system's resolver.
- **The node cache.** After a download that found peers through the DHT, `dm` keeps up to 200 DHT node addresses (and
  ids) that answered, in `~/.dock/data/dev.dock.dm/dht-nodes.dat` (6 KiB at most; `DOCK_HOME` replaces `~/.dock`).
  It holds no info-hash and no peer, and leaves out nodes close to the info-hash you looked up. A missing,
  oversized, malformed or symlinked file is ignored and replaced; a folder `dm` cannot write to is skipped silently.
  Delete the file at any time to start fresh.
- **Privacy.** The bootstrap hosts and the DHT nodes `dm` asks learn your IP address and the info-hash you are looking
  for; peers found there learn your IP address, as with any BitTorrent client. Use `--no-dht` to avoid that. Node and
  peer addresses are never written to a log, an output line or an error; peers appear only in the peers table.
- **Peer exchange (PEX, BEP 11).** `dm` also takes the peers that connected peers name in their `ut_pex` messages
  (at most 50 per message, one message per peer per minute). It never sends any. PEX stays on with `--no-dht` and is
  off for private torrents.

#### Resume

An interrupted `dm` keeps what it has, and running the same command again in the same folder continues from there.

- **What is kept, and when.** On Ctrl-C, and on failures a retry may fix: a dropped or closed connection, a timeout,
  HTTP 408, 429 and 5xx, a full disk, and for torrents `no peers found`, `stalled` and tracker errors. Everything
  else removes the partial: other HTTP 4xx (404 and so on), an invalid URL or torrent, an unwritable folder, and
  any failure before the first byte was written. For torrents, a failure that a retry may fix also removes the
  partial when no piece has been verified yet (`no peers found` on a first run leaves nothing); Ctrl-C always keeps it.
  A completed download leaves nothing behind.
- **Automatic.** Run the same command (the same URL, or the same torrent, with the same `-o` or `-d`) in the same
  folder and `dm` finds its partial by name. It prints `resuming from 1.9 GB of 4.0 GB` and fetches only the rest.
  A different URL, `-o` name or folder never touches or uses another download's partial.
- **`--no-resume`** deletes the matching partial and starts from zero.
- **HTTP.** `dm` asks for the remaining bytes with a `Range` request that is conditional on the ETag or
  Last-Modified date it saw first, and re-fetches the last 1 MiB of what it already holds (an OS crash can tear
  the end of a file). A partial of 1 MiB or less is not worth resuming and starts over. If the server has no strong ETag (a `W/` one does not count) and no Last-Modified, or does
  not know the length, the download cannot be resumed and starts over with `cannot resume: starting over`. The
  same happens when the file changed on the server or the server ignores ranges: the partial is replaced, never
  mixed with new content.
- **Torrents.** On resume `dm` re-checks every piece already on disk against the torrent's hashes
  (`checking existing data`; about 1-2 seconds per GB), counts only the pieces that pass, and asks peers for the
  rest. A partial whose files do not match the torrent (missing, extra or wrong-sized files, a symlink) is deleted
  and the download starts over. A magnet link resumes the same way and also reuses its stored metadata (see
  [Magnet links](#magnet-links)).
- **What is left in the folder.** Hidden items next to the download, named `.<name>.<key>.dm-part` (the file or
  folder), `.<name>.<key>.dm-resume` (HTTP only, a few bytes: the length and the validator, never the URL or any
  credentials) and `.<name>.<key>.dm-lock` (`.dm.<key>.dm-lock` for a torrent; only while `dm` runs, or after
  it was killed), and for a magnet `.dm.<key>.dm-meta` (the torrent's metadata, up to 10 MiB, never the link).
  Partials made by `dm` 0.2.0 have a random name and are not resumed. To delete leftovers, including after a force-kill:
  `find . -maxdepth 1 \( -name '.*.dm-part' -o -name '.*.dm-resume' -o -name '.*.dm-lock' -o -name '.*.dm-meta' -o -name '.*.dm-meta.*.tmp' \) -exec rm -r {} +`
  (works in bash and zsh; it removes every `dm` partial, record, lock and stored metadata in the current folder, so run it only
  when nothing is downloading there).
- **Sizes.** A torrent partial shows its full size at once (the files are sparse), so `ls` and `du` differ until
  it is filled.
- **One at a time.** A second identical `dm` in the same folder fails at once with
  `already being downloaded in this folder`. In `dock shell` this message can appear for a moment right after
  Ctrl-C, while the cancelled download is still letting go of its partial; run it again.

#### Choosing files

A torrent or magnet link can be listed and downloaded in part:

```sh
uv run dock dm pack.torrent --list                       # numbered files with sizes and a total; downloads nothing
uv run dock dm pack.torrent --only 1,3-4                 # file numbers and ranges (1-based, torrent order)
uv run dock dm pack.torrent --only 'sub/*.mkv,poster.png'  # globs on the path inside the item
uv run dock dm pack.torrent --only 'sub/*' --skip '*.txt'  # --skip applies after --only
uv run dock dm "magnet:?xt=urn:btih:<hash>&tr=<tracker>" --list --skip '*.nfo'   # fetches the metadata, then lists
```

- **`--list`** prints `#  size  path` for each file and `N files, <size>`. With `--only` or `--skip` it lists the
  picked files, keeping their numbers in the whole torrent. A `.torrent` is listed without any network, lock or
  partial. A magnet fetches only its metadata (or reuses the stored one) and writes nothing.
- **Picks** are comma-separated: a number (`3`), a range (`2-5`) or a glob. The path is the one inside the item, such
  as `S01E01.mkv` or `extras/poster.png`, matched in full and case-sensitively; `*` and `?` match any characters
  (also `/`), and `[,]` matches a comma. A pick that matches nothing, a number out of range, a bad range or an empty
  selection is an error before anything is created or requested.
- **What is downloaded.** Only the pieces that touch a picked file. Bytes of unpicked files inside those pieces
  are kept in a hidden `.dm-side` folder inside the partial, and are removed before the download is moved into place:
  unpicked files and folders never appear in the result. The `saved` line counts the picked files.
- **Resume.** The flags of each run decide the selection. An interrupted selected download resumes with the same
  selection, a different one or none: files already on disk move between their place and the hidden side folder, and
  verified data from an earlier, wider selection is reused. `dm` 0.7.0 partials resume with a selection too. A layout
  that is not what `dm` left (extra entries, links, wrong sizes) is replaced, as before (`cannot resume: starting over`).
- A finished download is never changed: running `dm` again with other picks makes a new numbered sibling.
- `--only`, `--skip` and `--list` are for torrents and magnets; with an http(s) URL they are an error.

### How plugins run

Every plugin runs in a container, started as `<runtime> run -i --rm`, so the stdio protocol and warm plugins in
the shell work as for any child process. It gets only what the declared permissions allow:

| Restriction | Detail |
|-------------|--------|
| Network | `--network none` unless the plugin declares `network` |
| Files | read-only root, writable `/tmp`; the plugin's data dir is mounted read-write at the same path; your current directory is mounted read-write only with `fs:write:cwd` (see below) |
| Environment | only `LANG`, `TZ` (if set), `HOME=/tmp`, `DOCK_PLUGIN_ID`, `DOCK_API_VERSION`, and the variables the plugin lists in `[capabilities] env` (see below); nothing else from your environment, not even `PATH` (the image's own is used) |
| Privileges | `--cap-drop ALL`, `no-new-privileges`, run as your uid:gid |
| Images | `--pull never`: a run never downloads anything; only `dock plugin build` and the first-use build do |

dock refuses to start a plugin that declares `fs:write:cwd` when the current directory is the filesystem root, your
home directory, any folder above your home directory, or the dock home (`~/.dock`) or a folder inside or above it.
Paths are compared the way the filesystem does (case-insensitive on macOS). A data dir or a mounted current
directory whose path contains `:`, `,` or `"` is refused too: such a path cannot be written in a `--mount` option.

The runtime is `docker` from `PATH`, then `podman`, or the one you set in `~/.dock/config.toml`:

```toml
[container]
runtime = "podman"      # a command name looked up on PATH, or an absolute path
```

A relative path such as `./docker` is refused (a plugin folder could ship its own). A configured runtime that is
missing is an error: dock never falls back to another one. An unknown key or a misspelt table name (`[containr]`) is
an error too, and so is a `config.toml` that does not parse. `config.toml` takes `[container]`, `[catalog]
paths` (see "Find plugins before installing"), and `[shell] idle_timeout`; `[isolation]`, `[wasm]`, `[http]`, `[providers]` and `[serve]` are errors with a
message that says what replaced them.

A plugin that needs more of your environment, such as an API key, lists the variable names in its manifest:

```toml
[capabilities]
permissions = ["network"]
env = ["MY_API_KEY", "MY_API_URL"]
```

Each listed name that is set on the host reaches the container; one that is not
set is left out. Values are never put on the runtime's command line (dock passes
a bare `-e NAME` and the runtime reads the value from its own environment), so
they do not show up in the process list. Names must look like `MY_VAR` and may
not be ones dock sets itself (`HOME`, `PATH`, `LANG`, `TZ`, `DOCK_PLUGIN_ID`,
`DOCK_API_VERSION`). `dock plugin info <id>` shows the names on an `env:` line (`-` when there are none) and a
`runtime:` line such as `docker (no network, no cwd access)`.

**Images.** The image `dock/<id>:<version>` is built from the installed plugin folder on first use (dock prints
`dock: building image ...`, and the build log goes to `~/.dock/logs/<id>.log`) and reused afterwards.
`dock plugin build <id>` (re)builds it on demand, for example after editing the Dockerfile without a version bump.
Reinstalling a plugin, or `dock plugin remove`, drops its image, so the next run rebuilds it from the new files. A
first install into a `DOCK_HOME` that has no such plugin does not drop anything, so if you edit a plugin without
bumping its version and install it into a fresh home, an image from an earlier install can still be used: run
`dock plugin build <id>`. When dock cannot ask a runtime to drop an old image, it warns that the image may be stale.

Dock removes a plugin's container whenever it stops or kills the plugin, and at
startup removes containers left by dock processes that died (labelled
`dev.dock.owner=<hostname>:<pid>`; only those of this machine whose pid is gone,
never on Windows). That cleanup is best effort, not a guarantee: if the runtime
is unreachable at that moment, a container can remain until a later start.
The startup sweep gives the runtime at most 5 seconds.

Things to know:

- Image builds run with the runtime's default network access and without any
  of the restrictions above, and run the Dockerfile's instructions as written;
  only install plugins whose Dockerfile you trust. Base images (such as `python:3.15.2-slim`)
  are not pinned to a digest.
- The build context is the whole installed plugin folder, so anything in it is sent to
  the runtime; give your plugin a `.dockerignore` for what the image does not need.
- On SELinux hosts, bind mounts need the `:z` or `:Z` option, which dock does not
  add, so the plugin cannot read its mounts there.
- On macOS the runtime's VM shares the files: Docker Desktop shares `/Users` by default, otherwise
  the plugin sees an empty directory.
- A new plugin version builds a new image and old `dock/*` images of other
  versions are not deleted (`docker image rm` them).

## What the example demonstrates

| Idea | Where |
|---|---|
| Language independence | Same protocol for any language; the plugin is whatever its image runs |
| Lazy discovery | `dock help` reads `index.json`; no plugin is started |
| Namespacing and collisions | ids are `vendor.name`; on a clash use `dock dev.dock.dm:dm` |
| Ctrl-C | Host sends `cancel`, then force-kills the container after a grace period |
| Host owns the UI | Plugins never print; they send `output` / `log` / `bar` / `table` / `panel` / `clear` / `prompt_user` / `form` / `pick` |
| Isolation | A plugin crash is an error message, not a host crash; stderr goes to `~/.dock/logs/`; the container only sees what its permissions allow |

## Write a plugin

1. A folder with `plugin.toml`, a `Dockerfile` that puts the plugin at `/plugin`, and a `.dockerignore`:

   ```toml
   id = "you.thing"
   version = "0.1.0"
   api_version = "2"
   [run]
   container = { cmd = "python3", args = ["/plugin/main.py"] }  # dockerfile = "Dockerfile" by default
   [[commands]]
   name = "thing"
   summary = "Does the thing"
   ```

   ```dockerfile
   FROM python:3.15.2-slim
   COPY . /plugin
   ```

   `[run]` must hold exactly `container`; any other key fails the install. The image `dock/<id>:<version>` is
   built from the Dockerfile, so `id` and `version` may only hold letters, digits, `.`, `_` and `-`.
   Permissions are `network`, `fs:write:cwd` and `fs:read:in`, under `[capabilities] permissions`; both are enforced by the
   container (see "How plugins run").

   A command can declare typed inputs; dock then parses and checks the args
   before starting the plugin and sends them as `inputs` with `invoke`
   (see `protocol/PROTOCOL.md`, "Typed inputs"):

   ```toml
   [[commands]]
   name = "fetch"
   summary = "fetch <url> [--retries n]"
   inputs = [
     { name = "url",     type = "string", required = true },
     { name = "retries", type = "int",    flag = "--retries", default = 3 },
   ]
   ```

   Types are `string`, `int`, `bool` and `list`. A `bool` is a flag that is `false`
   unless given, so it takes neither `default` nor `required`. A `list` (of strings)
   is positional, takes no `default`, `flag` or `short`, appears at most once and must
   be the last positional; it takes the rest of the positional arguments.

2. A program that answers `initialize`, `invoke` and `shutdown` on stdio
   (follow `plugins/brain/main.py` at the repository root, in any language).
3. `dock plugin install ./thing`. The image is built on the first run, or with `dock plugin build you.thing`.
4. A container sees only a fixed environment. To receive host variables, list their
   names: `[capabilities] env = ["MY_API_KEY"]` (see "How plugins run").

## Not in this example yet

Remote registry and `dock plugin install <name>`, checksums and signatures. See
`protocol/PROTOCOL.md` for the parts that are fixed and the versioning rule for adding them.
