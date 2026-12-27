"""dock <command> [args...]

Built-in commands manage plugins. Every other command is looked up in the
plugin index and forwarded, args untouched, to the plugin that owns it.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

from hostkit import __version__, approve, catalog, hubpins, isolation, lifecycle, server, uimsg
from hostkit.inputs import UsageError, parse_for
from hostkit.manifest import Manifest, ManifestError
from hostkit.store import Store, staged

from src.config import paths
from src.terminal.stdio import ask_stdin, tty
from src.terminal.term import Terminal
from src.ui.ui import live_mode, make_ui

SERVE_REMOVED = "dock: serve was removed; run commands with 'dock <command>' or 'dock shell'"

BUILTIN_HELP = """\
usage: dock <command> [args...]

built-in:
  help                      show this help
  version                   show dock version
  search <word>...          find installed commands by name, summary or keyword
  shell                     open the interactive dock> prompt (default on a terminal)
  plugin list               list installed plugins
  plugin info <id|path>     show a plugin's manifest details
  plugin install [--yes] <path|id>
                            install a plugin from a folder, or a catalog plugin by id
  plugin build <id>         (re)build a plugin's container image
  plugin remove <id>        uninstall a plugin
  plugin update [--dry-run] [--yes] [<id>...]
                            update installed plugins from the catalog
  status [--local] [--watch]
                            one screen of what dock is doing: this machine, servers, hosted apps, queue,
                            schedule, flow runs, paired machines, sent jobs (--local: skip the network;
                            --watch: redraw every 5 s)
  doctor [plugin-id...]     check the setup read-only: container runtime, config, disk, plugins (image, weights,
                            port), planner; a fix: line under each problem; exits 1 when a check failed
  clean [weights|runs|logs|leftovers ...] [--dry-run] [--yes] [--older-than N{m,h,d}]
                            show what dock keeps on disk (unpinned model weights, finished flow runs and queue
                            jobs, logs, images and data of removed plugins) with sizes, then delete it once you
                            agree (--yes: without asking; --older-than: only runs, jobs and logs older than that)
  server list               list the plugin servers dock started (id, port, pid, uptime, health)
  server stop <id>          stop a server dock started
  flow run [--yes] [--keep] <file|template> [name=value...]
                            run a flow (a file, or a template by name): several plugins' commands, in order
  flow check <file|template>
                            check a flow and show what it would do
  flow list                 list the flow templates and whether their plugins are installed
  flow resume [--yes] [--keep] [--from N] [run]
                            continue a failed or interrupted flow run (the newest, or the one named)
  flow runs                 list kept flow runs: name, status, steps done, age, label
  flow rm [--yes] <run> | --all
                            delete a kept flow run's folder and record (--all: every run that is not running)
  do [--yes] [--keep] [--] "<request>"
                            plan a flow from a request with a local model and your installed plugins, then run it
                            (needs the brain plugin)
  queue add [--retries N] <command> [args...]
                            queue a command to run later (checked now like a direct run);
                            --retries N (0-5) retries it automatically when it exits non-zero
  queue add [--yes] [--retries N] flow run [--keep] <file|template> [name=value...]
                            queue a flow: checked, shown and approved now, re-checked before it runs
  queue list                list queued jobs with status and exit code
  queue run [--watch] [--quiet]
                            run the queued jobs one at a time, in this terminal (Ctrl-C stops);
                            exits 0 when the queue is done, even if jobs failed (see queue list);
                            --watch waits for new jobs instead of exiting; each job ends with a line and a
                            desktop notification, and an empty queue with a summary (--quiet: no notifications)
  queue cancel <id>         cancel a queued job (stop a running one with Ctrl-C in the runner)
  queue retry [--fresh] <id>
                            queue a failed or cancelled job again, as a new job; a flow resumes from the
                            step that broke (--fresh starts it over)
  queue clear               delete done, failed and cancelled jobs and their logs
  schedule add (--at HH:MM | --daily HH:MM | --weekly DAYS HH:MM | --every N{m,h,d}) [--retries N] <command> [args...]
                            queue a command at a set time or on a repeat (macOS only)
  schedule add <timing> [--yes] [--retries N] flow run [--keep] <file|template> [name=value...]
                            schedule a flow: checked, shown and approved now, its own copy runs
  schedule list             list the schedules, their next run and last result, and whether the agent is on
  schedule rm <id>          delete a schedule (a job already queued or running stays)
  schedule on|off           start or stop the agent that runs due schedules with no terminal open
  mesh pair [--port 7900]   pair this machine with another on the LAN: shows a 6-digit code (valid 2 minutes)
                            and announces itself while it waits
  mesh join [--address host[:port]] [--name <name>]
                            pair with the machine showing a code (found on the LAN unless --address); the
                            code is asked for, so it stays out of the shell history
  mesh serve <server>... [--background] [--port 7900]
                            share model servers (installed plugins with a [server], or llm for Ollama)
                            with the paired machines; runs until Ctrl-C, or detached with --background
                            a paired machine gets full access to what is shared (for llm, the whole Ollama
                            API, pull and delete included); only private LAN addresses connect (Tailscale's
                            100.64.0.0/10 is refused); servers started for a peer keep running after stop
  mesh stop                 stop the background gateway
  mesh peers                list paired machines: name, fingerprint, address, online, shared servers
  mesh forget <peer>        unpair a machine, and drop the routes and consents that name it
  mesh use <server> <peer>  run a server (a plugin's short name, or llm) on a paired machine instead of here;
                            each plugin asks once before it uses the peer, and a run fails (no fallback to
                            this machine) while the peer is down; the plugin must be installed on both
  mesh use <server> --auto  pick the best online peer on every run (idle, then GPU, then free memory); asks
                            once per plugin and peer; never falls back to this machine
  mesh use <server> --local run it here again
  mesh routes               list the routes
  mesh share weights on|off|status
                            let paired machines copy the model weights of your installed plugins (default
                            off); each file is checked against the plugin's weights.lock.json; needs the
                            gateway running (dock mesh serve; with no server name it shares weights only)
  mesh pull <plugin>        copy a plugin's missing model weights from a paired machine that shares them
                            instead of the internet (command name or plugin id); exits 0 when nothing is
                            missing afterwards, else 1
  mesh share jobs on|off|status
                            let paired machines send you jobs to run here (default off); they run unattended
                            in the usual sandbox, one at a time, with your installed plugins; needs the gateway
                            running (dock mesh serve, which then also runs the jobs)
  jobs [list]               list the jobs sent to other machines: id, status, age, exit code
  jobs send [--on <peer>] [--in DIR] [--out DIR] <plugin command [args...]>
  jobs send [--on <peer>] [--in DIR] [--out DIR] flow run [--yes] <file|template> [name=value...]
                            run a command or flow on an idle paired machine that accepts jobs (--on picks it);
                            sends the files the arguments (or flow param values) name, plus all of --in DIR; the
                            flow is approved here
  jobs send [--on <peer>] [--in DIR] [--out DIR] --wait [--no-get] [--quiet] <command...>
                            also wait for the job, fetch its files and announce the end (see jobs watch)
  jobs watch [--no-get] [--quiet] [id...]
                            wait for jobs sent from here (all unfinished ones without ids); prints a line and posts
                            a desktop notification per end, fetches a done job's files (--no-get: not; --quiet: no
                            notification); exits 0 when all are done, 1 otherwise, 130 on Ctrl-C (nothing cancelled)
  jobs log <id> [--follow]  show a job's output (--follow waits for the end)
  jobs get <id> [--to DIR]  copy a finished job's output files to the --out folder it was sent with (or DIR)
  jobs cancel <id>          stop a job, or take it out of the peer's queue
  jobs retry [--fresh] <id> run a failed or cancelled job again on its peer; a flow resumes from the step
                            that broke (--fresh starts it over)
  jobs rm <id> [--force]    delete a finished job there and the record here (--force: even if the peer is down)
  host <folder> [--name <name>] [--port <port>] [--app mod:obj] [--cmd <command>] [--env K=V]... [--replace]
                [--rebuild] [--allow-root] [--yes]
                            run your own Python web API (FastAPI, Starlette, Flask, Django; a pyproject.toml,
                            requirements.txt or your own Dockerfile) in a sandboxed container, published on
                            127.0.0.1 only; the image is cached and rebuilt when the folder changes (--rebuild
                            forces it); a Dockerfile that runs as root is refused unless --allow-root; the
                            first build of a folder asks first (--yes answers it)
  host list                 list hosted apps: name, port, status, folder
  host logs <name> [-f] [--tail N]
                            show an app's output (-f follows)
  host stop <name>|--all    stop and remove a hosted app (or all of them)

options (before the command, e.g. `dock --out ~/o shell`):
  -v, --verbose             show plugin debug logs
  --out DIR                 the folder plugins with fs:write:cwd work in (default: the current folder;
                            or [paths] out in config.toml)
  --in DIR                  the folder plugins with fs:read:in read, read-only (default: the out folder;
                            or [paths] in); ignored when no plugin in the run reads it
"""


SHELL_HELP = """\
built-in:
  help                      show this help
  version                   show dock version
  search <word>...          find installed commands by name, summary or keyword
  status [--local] [--watch]
                            list running plugins with idle time, then machine, servers, hosted apps, queue,
                            schedule, flow runs, paired machines and sent jobs (--local: no network)
  doctor [plugin-id...]     check the setup read-only (runtime, config, disk, plugins, planner)
  clean [weights|runs|logs|leftovers ...] [--dry-run] [--yes] [--older-than N{m,h,d}]
                            show what dock keeps on disk with sizes; deletes only with --yes in the shell
  exit, quit                leave the shell (or press Ctrl-D)
  plugin list               list installed plugins
  plugin info <id|path>     show a plugin's manifest details
  plugin install [--yes] <path|id>
                            install a plugin from a folder, or a catalog plugin by id
  plugin build <id>         (re)build a plugin's container image
  plugin remove <id>        uninstall a plugin
  plugin update [--dry-run] [--yes] [<id>...]
                            update installed plugins from the catalog

slash commands (the same as the built-ins, after a "/"):
  /help /status /doctor /clean /version /plugin /search /exit /quit    as above
  /clear                    clear the screen
  /bg <command> [args...]   run a command in the background (at most 4)
  /servers                  list the plugin servers dock started
  /servers stop <id>        stop one of them (the ones this shell started also stop when it ends)
  /tasks                    list background tasks
  /cancel <id>              stop one background task
  /fg <id>                  answer the question a background task is waiting on
  /do <request>             have the planner make and run a flow from installed plugins
  /queue add <command> [args...]
                            queue a command (or [--yes] flow run <file|template> [name=value...]) for later
  /queue list               list queued jobs
  /queue run [--watch]      run the queued jobs here, one at a time (Ctrl-C stops)
  /queue cancel|retry <id>  cancel a queued job, or queue a failed or cancelled one again
  /queue clear              delete finished jobs and their logs
  /schedule add <timing> <command> [args...]
                            queue a command (or [--yes] flow run ...) at a set time or on a repeat
  /schedule list            list the schedules and whether the agent is on
  /schedule rm <id>         delete a schedule
  /schedule on|off          start or stop the agent

anything else runs a plugin command: <command> [args...]
"""


def cmd_help(store: Store, in_shell: bool = False) -> int:
    print(SHELL_HELP if in_shell else BUILTIN_HELP)
    idx = store.index()
    if idx:
        print("plugin commands:")
        for pid, entry in sorted(idx.items()):
            for name, summary in entry["commands"].items():
                print(f"  {uimsg.sanitize(name):<25} {uimsg.sanitize(summary)}  ({pid})")
    else:
        print("no plugins installed yet: dock plugin install <path>")
    return 0


def cmd_search(store: Store, args: list[str]) -> int:
    if not args or any(not a.strip() for a in args):
        print("usage: dock search <word>...", file=sys.stderr)
        return 2
    try:
        available = catalog.load(store)
    except (OSError, ManifestError) as e:  # a broken catalog config must not break installed plugins
        print(f"dock: catalog skipped: {uimsg.sanitize(str(e))}", file=sys.stderr)
        available = []
    matches = [m for m in catalog.search(store, args, available=available) if m.installed]
    if not matches:
        print(f"dock: no commands match '{' '.join(args)}'", file=sys.stderr)
        return 1
    for m in matches:
        print(search_line(m))
    return 0


def search_line(m: catalog.Match) -> str:
    """One row of `dock search` or a routing candidate; both list installed matches only."""
    status = "installed" + (f" (catalog has {m.catalog_version})" if m.catalog_version else "")
    return f"{m.name:<16} {m.summary}  {m.plugin} {m.version}  {status}"


def install_from(store: Store, folder: Path, server_granted: bool = False) -> int:
    m = store.install(folder, server_granted)
    hubpins.refresh(store)  # other dock homes' `clean` must keep what this plugin pins; never raises
    print(f"installed {m.id} {m.version}")
    if m.commands:
        print(f"  commands:    {', '.join(c.name for c in m.commands)}")
    if m.permissions:
        print(f"  permissions: {', '.join(m.permissions)}")
    if m.env:
        print(f"  env:         {', '.join(m.env)}")
    return 0


def installed_manifest(store: Store, plugin_id: str) -> Manifest | None:
    """The installed plugin's manifest, or None when it is not installed or cannot be read."""
    try:
        return store.get(plugin_id, any_api=True)
    except (ManifestError, OSError, KeyError):
        return None


def _approver(yes: bool, interactive: bool | None, ask: Callable[[str], str | None] | None,
              store: Store) -> approve.Approver:
    return approve.Approver(yes, tty() if interactive is None else interactive, ask or ask_stdin, store.notice)


def cmd_plugin_install(store: Store, args: list[str], stop: Callable[[str], object] | None = None,
                       interactive: bool | None = None, ask: Callable[[str], str | None] | None = None,
                       expect: Manifest | None = None, confirm: str | None = None) -> int:
    """Install a folder or catalog plugin; ask first when it asks for permissions or env it is not yet granted.

    `expect` is the manifest the caller showed: the folder must hold that id, version and those new grants.
    `confirm` is a question asked once, after the grants, whatever they are; only y/yes goes on (no --yes skips it)."""
    yes = "--yes" in args or "-y" in args
    rest = [a for a in args if a not in ("--yes", "-y")]
    for a in rest:
        if a.startswith("-"):
            print(f"dock: plugin install: unknown option '{a}'", file=sys.stderr)
            print(BUILTIN_HELP, file=sys.stderr)
            return 2
    if len(rest) != 1:
        print(BUILTIN_HELP, file=sys.stderr)
        return 2
    source = catalog.install_source(store, rest[0], paths.start_of(store))
    with staged(source) as folder:  # what is shown and approved is what gets installed
        new = Manifest.load(folder)
        index = store.index()
        installed = new.id in index
        old = installed_manifest(store, new.id) if installed else None
        server_new = approve.server_added(new, old, store)
        add = approve.added(new, old, store)
        if expect is not None and (new.id, new.version, add) != (expect.id, expect.version,
                                                                   approve.added(expect, old, store)):
            print(f"dock: {new.id} {new.version} is not what was shown ({expect.id} {expect.version}); not installed",
                  file=sys.stderr)
            return 1
        if confirm is not None:
            if installed:
                line = f"{new.id} {index[new.id]['version']} → {new.version} " + (f"adds: {', '.join(add)}" if add else "adds no permissions")
            else:
                line = f"{new.id} {new.version} " + (f"asks for: {', '.join(add)}" if add else "asks for no permissions")
            decision = _approver(False, interactive, ask, store).decide(line, confirm)
            if decision != "yes":
                print("not installed")
                return 1
        elif add:
            if installed:
                line = f"{new.id} {index[new.id]['version']} → {new.version} adds: {', '.join(add)}"
            else:
                line = f"{new.id} {new.version} asks for: {', '.join(add)}"
            decision = _approver(yes, interactive, ask, store).decide(line, "Install it? [y/N] ")
            if decision == "no":
                print("not installed")
                return 1
            if decision == "refused":
                return 1
        granted = new.server is not None and old is not None and store.server_granted(old) and not server_new
        if server_new:  # a typed yes to the list that held host:server grants it; --yes alone never does
            granted = _approver(yes, interactive, ask, store).server(new) if yes and confirm is None else True
        if stop is not None:
            stop(new.id)
        return install_from(store, folder, granted)


def cmd_plugin_update(store: Store, args: list[str], stop: Callable[[str], object] | None = None,
                      interactive: bool | None = None, ask: Callable[[str], str | None] | None = None) -> int:
    """Update installed plugins from the catalog; `stop(id)` runs right before each real update."""
    dry_run = "--dry-run" in args
    yes = "--yes" in args or "-y" in args
    ids = [a for a in args if a not in ("--dry-run", "--yes", "-y")]
    for a in ids:
        if a.startswith("-"):
            print(f"dock: plugin update: unknown option '{a}'", file=sys.stderr)
            print(BUILTIN_HELP, file=sys.stderr)
            return 2
    if not ids and not store.index():
        print("no plugins installed")
        return 0
    approver = _approver(yes, interactive, ask, store)
    failed = changed = False
    for c in catalog.check_updates(store, ids):
        if c.status == "update":
            try:
                if dry_run:
                    add = approve.added(Manifest.load(c.folder), installed_manifest(store, c.plugin_id), store)
                    print(f"would update {c.plugin_id} {c.old} → {c.new}" + (f" (adds: {', '.join(add)})" if add else ""))
                    changed = True
                    continue
                with staged(c.folder) as folder:  # what is shown and approved is what gets installed
                    before = installed_manifest(store, c.plugin_id)
                    new_manifest = Manifest.load(folder)
                    add = approve.added(new_manifest, before, store)
                    server_new = approve.server_added(new_manifest, before, store)
                    granted = new_manifest.server is not None and before is not None \
                        and store.server_granted(before) and not server_new  # unchanged: keep the grant
                    if add:
                        line = f"{c.plugin_id} {c.old} → {c.new} adds: {', '.join(add)}"
                        decision = approver.decide(line, "Update it? [y/N] ")
                        if decision == "no":
                            print(f"skipped {c.plugin_id}: new permissions not approved")
                            changed = True
                            continue
                        if decision == "refused":
                            failed = True
                            continue
                    if server_new:  # asked about; --yes alone never grants it
                        granted = approver.server(new_manifest) if approver.yes else True
                    if stop is not None:
                        stop(c.plugin_id)
                    old, m = store.update(c.plugin_id, folder, granted)
            except (ManifestError, OSError) as e:  # shutil.Error is an OSError
                print(f"dock: {c.plugin_id}: {e}", file=sys.stderr)
                failed = True
                continue
            hubpins.refresh(store)
            print(f"updated {c.plugin_id} {old} → {m.version}")
            changed = True
        elif c.status == "current":
            if ids:
                print(f"{c.plugin_id} {c.old} is up to date")
        elif c.status == "skip":
            print(f"dock: {c.message}; skipped", file=sys.stderr)
        else:
            print(f"dock: {c.message}", file=sys.stderr)
            failed = True
    if not ids and not changed and not failed:
        print("all plugins up to date")
    return 1 if failed else 0


def cmd_server(store: Store, args: list[str]) -> int:
    """`server list` and `server stop <id>`: the servers dock started for plugins' [server]."""
    if args == ["list"]:
        lines = server.list_lines(store)
        print("\n".join(lines) if lines else "no servers started by dock")
        return 0
    if len(args) == 2 and args[0] == "stop":
        if server.stop(store, args[1]):
            print(f"stopped {args[1]}")
            return 0
        if all(e["id"] != args[1] for e in server.running(store)):  # else a notice has said why it still runs
            print(f"no server started by dock for {uimsg.sanitize(args[1])}", file=sys.stderr)
        return 1
    print("usage: dock server list | dock server stop <id>", file=sys.stderr)
    return 2


def cmd_plugin(store: Store, args: list[str]) -> int:
    sub = args[0] if args else "list"
    if sub == "update":
        return cmd_plugin_update(store, args[1:])
    if sub == "list":
        idx = store.index()
        if not idx:
            print("no plugins installed")
        for pid, e in sorted(idx.items()):
            parts = []
            if e["commands"]:
                parts.append("commands: " + ", ".join(e["commands"]))
            print(f"{pid:<22} {e['version']:<8} {'  '.join(parts)}")
        return 0
    if sub == "install":
        return cmd_plugin_install(store, args[1:])
    if sub == "remove" and len(args) == 2:
        store.remove(args[1])
        hubpins.refresh(store)  # its revisions stay in `seen`: clean may delete them once no home pins them
        print(f"removed {args[1]}")
        return 0
    if sub == "build" and len(args) == 2:
        tag = isolation.build(store, store.get(args[1]))
        print(f"built {tag}")
        return 0
    if sub == "info" and len(args) == 2:
        index = store.index()
        installed = args[1] in index
        if installed:
            m = store.get(args[1])
        else:  # a folder, or the id of a catalog plugin: read its plugin.toml, nothing is installed
            m = Manifest.load(catalog.install_source(store, args[1], paths.start_of(store)))
        print(f"id:          {m.id}\nversion:     {m.version}\nprotocol:    v{m.api_version}")
        print(f"description: {m.description}")
        print(f"commands:    {', '.join(c.name for c in m.commands) or '-'}")
        print(f"permissions: {', '.join(m.permissions) or '-'}")
        print(f"env:         {', '.join(m.env) or '-'}")
        print(f"keywords:    {'; '.join(f'{c.name}: ' + ', '.join(c.keywords) for c in m.commands if c.keywords) or '-'}")
        print(f"runtime:     {isolation.describe(store, m)}")
        print(f"location:    {m.root}")
        if not installed:
            there = index.get(m.id)
            print(f"installed:   yes, {there['version']} ({there['path']})" if there
                  else f"installed:   no ({m.root})")
        return 0
    print(BUILTIN_HELP, file=sys.stderr)
    return 2


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    verbose = False
    flag_in = flag_out = None
    store = Store()
    try:
        while argv:  # -v, --in and --out in any order, up to the subcommand
            if argv[0] in ("-v", "--verbose"):
                verbose = True
                argv.pop(0)
                continue
            got_in, got_out, rest = paths.take_flags(argv)
            if rest == argv:
                break
            for flag, new, old in (("--in", got_in, flag_in), ("--out", got_out, flag_out)):
                if new is not None and old is not None:
                    raise ManifestError(f"{flag} given more than once")
            flag_in, flag_out, argv = got_in or flag_in, got_out or flag_out, rest
        if argv in (["schedule", "check"], ["schedule", "list"], ["schedule", "off"]):
            dirs = None  # schedules have their own folders: a bad [paths] must not stop the agent, or stopping it
        elif argv[:1] and argv[0] in ("help", "-h", "--help", "version", "--version", "doctor", "clean"):
            dirs = None  # these need no folders (doctor reports a bad [paths] itself), so it must not block them
            if argv[0] in ("doctor", "clean") and (flag_in or flag_out):
                print(f"dock: {argv[0]} ignores --in/--out", file=sys.stderr)
        else:
            dirs = paths.resolve(store, flag_in, flag_out)
    except ManifestError as e:
        print(f"dock: {e}", file=sys.stderr)
        return 1
    if dirs is not None and dirs.out_source != "current folder":
        try:
            os.chdir(dirs.out_dir)  # every later os.getcwd()/Path.cwd() (the mounted folder) is the out folder
        except OSError as e:
            print(f"dock: {dirs.out_source} {dirs.out_dir}: cannot enter it: {e.strerror or e}", file=sys.stderr)
            return 1
    store.dirs = dirs
    command = ""
    try:
        if argv[:1] == ["shell"] or (not argv and sys.stdin.isatty()):
            from src.commands import shell

            return shell.start(store, verbose)
        if argv[:1] == ["serve"]:
            print(SERVE_REMOVED, file=sys.stderr)
            return 1
        if not argv or argv[0] in ("help", "-h", "--help"):
            return cmd_help(store)
        if argv[0] in ("version", "--version"):
            print(f"dock {__version__}")
            return 0
        if argv[0] == "plugin":
            return cmd_plugin(store, argv[1:])
        if argv[0] == "search":
            return cmd_search(store, argv[1:])
        if argv[0] == "server":
            return cmd_server(store, argv[1:])
        if argv[0] == "flow":
            from src.commands import flow

            return flow.cmd_flow(store, argv[1:], verbose=verbose)
        if argv[0] == "do":
            from src.commands import flow

            return flow.cmd_do(store, argv[1:], verbose=verbose)
        if argv[0] == "queue":
            from src.commands import queue

            return queue.cmd_queue(store, argv[1:], verbose=verbose)
        if argv[0] == "schedule":
            from src.commands import schedule

            return schedule.cmd_schedule(store, argv[1:])
        if argv[0] == "mesh":
            from src.commands import mesh

            return mesh.cmd_mesh(store, argv[1:])
        if argv[0] == "jobs":
            from src.commands import jobs

            return jobs.cmd_jobs(store, argv[1:], verbose=verbose)
        if argv[0] == "host":
            from src.commands import host

            return host.cmd_host(store, argv[1:])
        if argv[0] == "status":
            from src.commands import status

            return status.cmd_status(store, argv[1:])
        if argv[0] == "doctor":
            from src.commands import doctor

            return doctor.cmd_doctor(store, argv[1:])
        if argv[0] == "clean":
            from src.commands import clean

            return clean.cmd_clean(store, argv[1:])

        manifest, command = store.resolve(argv[0])
        parse_for(manifest, command, argv[1:])  # a bad invocation must start no process
        paths.warn_if_in_unused(store, [manifest])
        isolation.sweep(store)
        term = Terminal() if live_mode() else None  # live areas are drawn on it; given back on every way out
        if term is not None:
            term.install()
        try:
            return lifecycle.run(store, manifest, command, argv[1:], lambda pid: make_ui(pid, verbose, term), verbose=verbose,
                                 approver=_approver(False, None, None, store))
        finally:
            if term is not None:
                term.close()
    except ManifestError as e:
        print(f"dock: {e}", file=sys.stderr)
        return 1
    except UsageError as e:
        print(f"dock: {command}: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
