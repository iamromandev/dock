"""dock flow run|check <file or template>, dock flow list: load, check, show, ask, then run a flow's steps in one Session."""

from __future__ import annotations

import json
import os
import shutil
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from hostkit import approve, flow, flowruns, isolation, templates, uimsg
from hostkit.inputs import InputSpec, UsageError, check_values
from hostkit.lifecycle import Session
from hostkit.manifest import ManifestError
from hostkit.process import PluginError
from hostkit.store import Store

from src.config import paths
from src.terminal.stdio import ask_stdin, tty
from src.ui.ui import make_ui

BRAIN_ID = "dev.dock.brain"

USAGE = """\
usage: dock flow run [--yes] [--keep] <file|template> [name=value...]
       dock flow check <file|template>
       dock flow list
       dock flow resume [--yes] [--keep] [--from N] [run]
       dock flow runs
       dock flow rm [--yes] <run> | --all
       dock do [--yes] [--keep] "<request>"
"""

DO_USAGE = """\
usage: dock do [--yes] [--keep] [--] "<request>"
  a request that starts with '-' goes after --, e.g. dock do -- "-5 degrees"
  only installed plugins are used; install others first with: dock plugin install <id>
"""


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def parse_params(f: flow.Flow, items: list[str]) -> dict:
    """name=value args typed by the flow's params; raises UsageError."""
    given: dict = {}
    for item in items:
        name, eq, value = item.partition("=")
        if not eq:
            raise UsageError(f"'{item}' is not name=value")
        if name not in f.params:
            raise UsageError(f"unknown param '{name}'")
        if name in given:
            raise UsageError(f"param '{name}' given more than once")
        if f.params[name]["type"] == "bool":
            if value not in ("true", "false"):
                raise UsageError(f"param '{name}' must be true or false, got '{value}'")
            given[name] = value == "true"
        else:
            given[name] = value
    return typed_params(f, given)


def typed_params(f: flow.Flow, given: dict) -> dict:
    """`given` (name -> value) checked against the flow's params: unknown, missing required or wrong type raise UsageError."""
    specs = [InputSpec(n, p["type"], p["required"]) for n, p in f.params.items()]
    return check_values(specs, given)


def _warn(msg: str) -> None:
    _err(f"dock: {uimsg.sanitize(msg)}")


def _list(store: Store) -> int:
    found = templates.load_all(store, _warn)
    if not found:
        print("no templates")
        return 0
    s = uimsg.sanitize
    for name in sorted(found):
        t = found[name]
        assert t.flow.template is not None
        print(f"{s(name)}  {s(t.flow.template['description'])}")
        params = ", ".join(f"{s(n)} ({p['type']}, {'required' if p['required'] else 'optional'})"
                           for n, p in t.flow.params.items())
        print(f"  params: {params or 'none'}")
        gone = templates.missing(t, store)
        print("  available" if not gone else f"  missing: {', '.join(s(pid) for pid in gone)}")
    return 0


def _load(path: Path) -> flow.Flow:
    return flow.load_toml(path)


def _save_path(source: Path, cwd: Path) -> Path:
    stem = source.name.removesuffix(".toml").removesuffix(".flow")
    return cwd / f"{stem}.flow.toml"


def _session_runner(store: Store, session: Session) -> flow.StepRunner:
    def call(plugin_id: str, command: str, inputs: dict | None) -> dict:
        return session.invoke_inputs(store.get(plugin_id), command, inputs)

    return call


def _show(lines: list[str], out=None) -> None:
    for line in lines:
        print(line, file=out or sys.stderr)


def confirm(f: flow.Flow, source: Path, cwd: Path, yes: bool, interactive: bool | None,
            ask: Callable[[str], str | None] | None, params: dict | None = None,
            question: str = "Run this flow? [y/N/s] ", declined: str = "flow not run", save: bool = True) -> bool:
    """Ask `question` (y / N / s to save the flow first, with `params` put into it; no s without `save`).
    Declined, refused or EOF is False; Ctrl-C propagates."""
    if yes:
        return True
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stderr.isatty()
    if not interactive:
        _err("dock: flow: needs a terminal to ask on; rerun with --yes to approve")
        return False
    ask = ask or ask_stdin
    while True:
        answer = ask(question)
        word = answer.strip().lower() if answer is not None else ""
        if word in ("y", "yes"):
            return True
        if word != "s" or not save:
            _err(declined)
            return False
        target = _save_path(source, cwd)
        if target.exists():
            _err(f"dock: flow: {uimsg.sanitize(str(target))} exists; not overwritten")
            continue
        try:
            text = flow.to_toml(flow.bind(f, params) if params else f)
            with open(target, "x", encoding="utf-8") as fh:  # "x": never overwrite, never follow a symlink
                fh.write(text)
        except (OSError, UnicodeError) as e:
            _err(f"dock: flow: cannot save {uimsg.sanitize(str(target))}: {uimsg.sanitize(str(e))}")
            continue
        _err(f"saved {uimsg.sanitize(str(target))}")


def cmd_flow(store: Store, args: list[str], runner: flow.StepRunner | None = None, interactive: bool | None = None,
             ask: Callable[[str], str | None] | None = None, cwd: Path | None = None, verbose: bool = False) -> int:
    """`runner` replaces the real Session (tests); `interactive` and `ask` replace the terminal."""
    if not args or args[0] not in ("run", "check", "list", "resume", "runs", "rm"):
        print(USAGE, file=sys.stderr, end="")
        return 2
    sub = args[0]
    if sub in ("resume", "runs", "rm"):
        from src.commands import flow_runs  # imports this module: not at the top

        if sub == "runs":
            return flow_runs.cmd_runs(store, args[1:])
        if sub == "rm":
            return flow_runs.cmd_rm(store, args[1:], interactive, ask)
        return flow_runs.cmd_resume(store, args[1:], runner, interactive, ask, verbose)
    if sub == "list":
        if len(args) != 1:
            print(USAGE, file=sys.stderr, end="")
            return 2
        return _list(store)
    picked: str | None = None
    if sub == "run":
        # The queue and mesh runners pick the run's name before they start this process and keep it in their job
        # record. Popped at once so no step or later command inherits it; empty counts as unset. Never replaced by
        # another name: the parent's record would point at nothing.
        picked = os.environ.pop(RUN_NAME_ENV, None) or None
        if picked is not None:
            try:
                flowruns.check_name(picked)
            except flowruns.RunError:
                return _cannot_use(picked)
    plan = prepare(store, sub, args[1:])
    if isinstance(plan, int):
        return plan
    if sub == "check":
        _show(flow.render(plan.f, store, params=plan.params), sys.stdout)
        return 0
    show_plan(store, plan)
    cwd = cwd or paths.start_of(store)  # a saved plan goes next to where dock was started
    try:
        if not confirm(plan.f, plan.path, cwd, plan.yes, interactive, ask, plan.params):
            return 1
    except KeyboardInterrupt:
        _err("")
        return 130
    return _run(plan.f, plan.params, store, runner, verbose, plan.keep, _label(plan.rest), picked)


@dataclass
class Plan:
    """A loaded, bound and checked flow, ready to show and approve."""

    f: flow.Flow
    params: dict
    path: Path  # the file it came from (a template's own file for a template)
    template: bool  # the name given was a template's, not a file's
    yes: bool
    keep: bool
    rest: list[str]  # <file|template> [name=value...]


def prepare(store: Store, sub: str, args: list[str], start: Path | None = None,
            err: Callable[[str], None] = _err) -> Plan | int:
    """What `dock flow <sub> <args>` does before anything is shown: parse, load the file or template (a path is
    taken against `start`, by default the folder dock started in), bind params and check. Problems go to `err`;
    the exit code is returned instead of a Plan."""
    yes = sub == "run" and any(a in ("--yes", "-y") for a in args)
    keep = sub == "run" and "--keep" in args
    rest = [a for a in args if not (sub == "run" and a in ("--yes", "-y", "--keep"))]
    for a in rest:
        if a.startswith("-"):
            err(f"dock: flow {sub}: unknown option '{a}'")
            return 2
    if not rest or (sub == "check" and len(rest) != 1):
        err(USAGE.rstrip())
        return 2
    path = (start or paths.start_of(store)) / rest[0]  # against the folder dock started in, not the out folder
    t = None
    try:
        f = None
        if not path.is_file() and templates.NAME.fullmatch(rest[0]):  # a local file always wins
            t = templates.find(store, rest[0], _warn)
            if t is not None:
                path, f = t.path, t.flow
        if t is None and not path.is_file():
            err(f"dock: flow: no file or template named '{uimsg.sanitize(rest[0])}'")
            return 1
        if f is None:
            f = _load(path)
    except (flow.FlowError, OSError) as e:
        err(f"dock: flow: {uimsg.sanitize(str(e))}")
        return 1
    params: dict = {}
    if sub == "run":
        try:
            params = parse_params(f, rest[1:])
        except UsageError as e:
            err(f"dock: flow run: {uimsg.sanitize(str(e))}")
            return 2
    missing = _missing(f, store)
    if missing:
        for pid in missing:
            err(missing_message(f"flow {sub}", pid))
        return 1
    errors = flow.check(f, store, params if sub == "run" else None)
    if errors:
        for e in errors:
            err(f"dock: flow: {uimsg.sanitize(str(e))}")
        return 1
    return Plan(f, params, path, t is not None, yes, keep, rest)


def show_plan(store: Store, plan: Plan) -> None:
    """The steps and permissions on stderr, and the --in warning: what the approval question is about."""
    _show(flow.render(plan.f, store, params=plan.params))
    paths.warn_if_in_unused(store, [store.get(pid) for pid in dict.fromkeys(s.plugin for s in plan.f.steps)])


def _hint(name: str) -> str:
    return f"resume with: dock flow resume {name}"


RECORD_ERRORS = (OSError, flowruns.RunError, ValueError, RecursionError)


RUN_NAME_ENV = "DOCK_RUN_NAME"


def _new_work_folder(store: Store, name: str | None = None) -> tuple[Path, flowruns.Lock]:
    """A fresh private folder under <dock home>/flows, named by UTC time and a random suffix (or `name`, picked by
    the parent that started this process), and its held lock."""
    return flowruns.Runs(store.home).new(name)


def _cannot_use(name: str) -> int:
    _err(f"dock: flow: run name {uimsg.sanitize(name[:80])} cannot be used")
    return 1


def _label(rest: list[str]) -> str:
    """The record's label: the file's base name (a queue or mesh job runs a snapshot under the dock home) or the
    template name, then each param as `name=…` (a value may be a secret)."""
    return " ".join([Path(rest[0]).name, *(f"{item.partition('=')[0]}=…" for item in rest[1:])])[: flowruns.MAX_LABEL]


def _begin(store: Store, name: str, f: flow.Flow, params: dict, label: str, kind: str, keep: bool) -> bool:
    """Write the run's record. False (and a warning) when it cannot be written: the run goes ahead, unresumable."""
    dirs = store.dirs
    try:
        flowruns.Runs(store.home).begin(
            name,
            label=label,
            kind=kind,
            flow_text=flow.to_toml(f),
            params=params,
            in_dir=str(dirs.in_dir) if dirs is not None and dirs.in_dir is not None else None,
            out_dir=str(dirs.out_dir) if dirs is not None else os.getcwd(),
            in_source=dirs.in_source if dirs is not None else "current folder",
            out_source=dirs.out_source if dirs is not None else "current folder",
            start_dir=str(paths.start_of(store)),
            keep=keep,
        )
    except RECORD_ERRORS as e:
        _err(f"dock: flow: cannot record the run; it cannot be resumed: {uimsg.sanitize(str(e))}")
        return False
    return True


def _finish(store: Store, name: str, status: str, step: int | None = None, reason: str | None = None) -> None:
    try:
        flowruns.Runs(store.home).finish(name, status, step, reason)
    except RECORD_ERRORS as e:
        _err(f"warning: the run could not be recorded as {status}: {uimsg.sanitize(str(e))}")


def _discard(store: Store, work: Path) -> None:
    """Remove a work folder that nothing was run in, and its record and lock file."""
    shutil.rmtree(work, ignore_errors=True)
    try:
        flowruns.Runs(store.home).forget(work.name)
    except RECORD_ERRORS:
        pass  # an inert leftover file


def _interrupted(store: Store, work: Path, recorded: bool) -> int:
    if recorded:
        _finish(store, work.name, "interrupted")
    _err(f"work folder kept: {uimsg.sanitize(str(work))}")
    if recorded:
        _err(_hint(work.name))
    return 130


def _open(store: Store, runner: flow.StepRunner | None, verbose: bool, work: Path):
    """The step runner and the Session behind it (None when `runner` is a test's replacement)."""
    if runner is not None:
        return runner, None
    isolation.sweep(store)
    session = Session(store, lambda pid: make_ui(pid, verbose), verbose=verbose, work_dir=work,
                      approver=approve.Approver(False, tty(), ask_stdin))  # asks before a plugin uses a peer
    session.begin()  # one operation for the whole flow: a cancel() before it is stale, one after it stops the flow
    return _session_runner(store, session), session


def _run(f: flow.Flow, params: dict, store: Store, runner: flow.StepRunner | None, verbose: bool,
         keep: bool = False, label: str = "", name: str | None = None) -> int:
    try:
        work, lock = _new_work_folder(store, name)
    except flowruns.RunError as e:
        if name is not None:
            return _cannot_use(name)
        _err(f"dock: flow: cannot create the work folder: {uimsg.sanitize(str(e))}")
        return 1
    except OSError as e:
        _err(f"dock: flow: cannot create the work folder: {uimsg.sanitize(str(e))}")
        return 1
    session: Session | None = None
    recorded = False
    try:
        _err(f"work folder: {uimsg.sanitize(str(work))}")
        recorded = _begin(store, work.name, f, params, label, "run", keep)
        runner, session = _open(store, runner, verbose, work)
        return _execute(f, params, store, runner, work, keep, session, recorded=recorded)
    except KeyboardInterrupt:
        return _interrupted(store, work, recorded)
    finally:
        try:
            if session is not None:
                session.close()
        finally:
            lock.release()


def _execute(f: flow.Flow, params: dict, store: Store, runner: flow.StepRunner, work: Path, keep: bool,
             session: Session | None = None, *, recorded: bool = False, first: int = 1,
             earlier: Sequence[dict] = ()) -> int:
    shown = uimsg.sanitize(str(work))
    runs = flowruns.Runs(store.home)

    def step_done(n: int, outputs: dict) -> None:
        try:
            warning = runs.step_done(work.name, n, outputs)
        except RECORD_ERRORS as e:
            _err(f"warning: step {n} was not recorded: {uimsg.sanitize(str(e))}")
            return
        if warning:
            _err(uimsg.sanitize(warning))

    result = flow.run(f, params, runner, work, lambda line: _err(uimsg.sanitize(line)), store,
                      (lambda: session.cancelled) if session is not None else None,
                      first=first, earlier=earlier, step_done=step_done if recorded else None)
    if result.ok and not keep:
        _discard(store, work)
    elif recorded:
        if result.ok:
            _finish(store, work.name, "done")
        else:
            _finish(store, work.name, "interrupted" if result.interrupted else "failed", result.failed_step,
                    result.reason)
    if not result.ok:
        _err(f"kept {shown}")
        if recorded:
            _err(_hint(work.name))
    if result.ok and keep:
        _err(f"kept {shown}")
    if result.ok:
        _err(f"flow done ({result.done}/{len(f.steps)})")
        return 0
    if result.interrupted:
        _err(f"flow interrupted at step {result.failed_step}")
        return 130
    _err(f"flow failed at step {result.failed_step}: {uimsg.sanitize(result.reason or '')}")
    return 1


# dock do ---------------------------------------------------------------------------
def _catalog_command(c) -> dict:
    inputs = None if c.inputs is None else [{"name": i.name, "type": i.type, "required": bool(i.required)} for i in c.inputs]
    return {"name": c.name, "summary": c.summary, "inputs": inputs}


def _catalog_template(t: templates.Template) -> dict:
    assert t.flow.template is not None
    return {"name": t.name, "description": t.flow.template["description"], "keywords": list(t.flow.template["keywords"]),
            "params": {n: {"type": p["type"], "required": p["required"]} for n, p in t.flow.params.items()}}


def _uses_brain(f: flow.Flow) -> bool:
    return any(step.plugin == BRAIN_ID for step in f.steps)


def write_catalog(store: Store, work: Path, found: dict[str, templates.Template] | None = None) -> Path:
    """<work>/catalog.json: what the brain may use. Installed plugins only, no brain; templates whose plugins are all installed.
    A plugin whose manifest does not load is left out with a warning, and so are the templates that use it."""
    plugins, bad = [], set()
    for pid in sorted(store.index()):
        if pid == BRAIN_ID:
            continue
        try:
            m = store.get(pid)
        except ManifestError as e:
            _warn(f"do: {pid} is left out: {e}")
            bad.add(pid)
            continue
        plugins.append({"id": m.id, "description": m.description, "permissions": list(m.permissions),
                        "commands": [_catalog_command(c) for c in m.commands]})
    path = work / "catalog.json"
    usable = [_catalog_template(t) for _, t in sorted((found or {}).items())
              if not templates.missing(t, store) and not _uses_brain(t.flow) and not any(s.plugin in bad for s in t.flow.steps)]
    path.write_text(json.dumps({"plugins": plugins, "templates": usable}, indent=1), encoding="utf-8")
    return path


def missing_message(cmd: str, pid: str) -> str:
    return f"dock: {cmd}: {uimsg.sanitize(pid)} is not installed; run: dock plugin install {uimsg.sanitize(pid)}"


def _plan(store: Store, runner: flow.StepRunner, prompt: str, catalog: Path,
          found: dict[str, templates.Template] | None = None) -> tuple[flow.Flow, dict]:
    """Ask the brain for a flow (or a template and its params) and check it; returns the flow and its params.
    Raises FlowError with the reason when it cannot be used.

    A flow that uses a plugin that is not installed is returned unchecked: cmd_do says what to install."""
    try:
        result = runner(BRAIN_ID, "plan", {"prompt": prompt, "catalog": str(catalog)})
    except (PluginError, ManifestError) as e:
        raise flow.FlowError(None, str(e)) from e
    code = result.get("exit_code", 0)
    if code != 0:
        raise flow.FlowError(None, f"the brain failed (exit code {code})")
    if "flow" not in result:
        raise flow.FlowError(None, "the brain gave no flow")
    answer = result["flow"]
    if isinstance(answer, dict) and "template" in answer:
        return _from_template(store, answer, found or {})
    f = flow.from_json(answer)
    if any(p["required"] for p in f.params.values()):
        raise flow.FlowError(None, "the flow declares required params, and a planned flow has none to give")
    if _uses_brain(f):
        raise flow.FlowError(None, "a step may not use the brain")
    if _missing(f, store):
        return f, {}
    errors = flow.check(f, store, {})
    if errors:
        raise flow.FlowError(None, "; ".join(str(e) for e in errors))
    return f, {}


def _from_template(store: Store, answer: dict, found: dict[str, templates.Template]) -> tuple[flow.Flow, dict]:
    if "steps" in answer:
        raise flow.FlowError(None, "the answer has both a template and steps")
    name = answer["template"]
    t = found.get(name) if isinstance(name, str) else None
    if t is None or templates.missing(t, store):
        raise flow.FlowError(None, f"unknown or unavailable template '{name}'")
    if _uses_brain(t.flow):
        raise flow.FlowError(None, "a step may not use the brain")
    given = answer.get("params", {})
    if not isinstance(given, dict):
        raise flow.FlowError(None, "template params must be an object")
    try:
        params = typed_params(t.flow, given)
    except UsageError as e:
        raise flow.FlowError(None, str(e)) from e
    errors = flow.check(t.flow, store, params)
    if errors:
        raise flow.FlowError(None, "; ".join(str(e) for e in errors))
    return t.flow, params


def _missing(f: flow.Flow, store: Store) -> list[str]:
    """Plugin ids the flow uses that are not installed, in step order, once each."""
    index = store.index()
    return [pid for pid in dict.fromkeys(s.plugin for s in f.steps) if pid not in index]


def _stop_brain(session: Session | None) -> None:
    if session is not None:
        session.stop_plugin(BRAIN_ID)


def cmd_do(store: Store, args: list[str], runner: flow.StepRunner | None = None, interactive: bool | None = None,
           ask: Callable[[str], str | None] | None = None, cwd: Path | None = None, verbose: bool = False) -> int:
    """`dock do "<request>"`: the brain makes a flow, which is shown, approved and run like `dock flow run`.

    `runner` replaces the real Session for the brain and the steps alike (tests)."""
    opts, tail = args[:], []
    if "--" in args:
        i = args.index("--")
        opts, tail = args[:i], args[i + 1:]
    yes = any(a in ("--yes", "-y") for a in opts)
    keep = "--keep" in opts
    rest = [a for a in opts if a not in ("--yes", "-y", "--keep")]
    for a in rest:
        if a.startswith("-"):
            _err(f"dock: do: unknown option '{a}'")
            return 2
    rest += tail
    if len(rest) != 1 or not rest[0].strip():
        print(DO_USAGE, file=sys.stderr, end="")
        return 2
    try:
        store.get(BRAIN_ID)
    except ManifestError:
        _err("dock: do: the brain plugin is not installed; run: dock plugin install plugins/brain")
        return 1
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stderr.isatty()
    lock: flowruns.Lock | None = None
    made: Path | None = None
    try:
        found = templates.load_all(store, _warn)
        work, lock = _new_work_folder(store)
        made = work
        catalog_file = write_catalog(store, work, found)
    except (OSError, ManifestError, flowruns.RunError) as e:
        if lock is not None:
            lock.release()
        if made is not None:
            _discard(store, made)  # nothing ran: folder, lock file and record go
        _err(f"dock: do: cannot prepare the work folder: {uimsg.sanitize(str(e))}")
        return 1
    session: Session | None = None
    recorded = False
    try:
        shown = uimsg.sanitize(str(work))
        _err(f"work folder: {shown}")
        runner, session = _open(store, runner, verbose, work)
        try:
            f, params = _plan(store, runner, rest[0], catalog_file, found)
        except flow.FlowError as e:
            _stop_brain(session)
            _discard(store, work)  # no step ran: it only held catalog.json
            _err(f"dock: do: brain could not make a flow: {uimsg.sanitize(str(e))}")
            return 1
        _stop_brain(session)  # it has the llm permission and the work mount: not while the steps run
        missing = _missing(f, store)
        if missing:  # dock only runs installed plugins: nothing is installed here
            for pid in missing:
                _err(missing_message("do", pid))
            _discard(store, work)
            return 1
        errors = flow.check(f, store, params)
        if errors:
            _discard(store, work)
            _err(f"dock: do: the plugins changed since the plan: {uimsg.sanitize('; '.join(str(e) for e in errors))}")
            return 1
        _show(flow.render(f, store, params=params))
        paths.warn_if_in_unused(store, [store.get(pid) for pid in dict.fromkeys(s.plugin for s in f.steps)])
        if not confirm(f, Path("plan.flow.toml"), cwd or paths.start_of(store), yes, interactive, ask, params):
            _discard(store, work)
            return 1
        recorded = _begin(store, work.name, f, params, "do: " + rest[0], "do", keep)  # only an approved plan
        return _execute(f, params, store, runner, work, keep, session, recorded=recorded)
    except KeyboardInterrupt:
        return _interrupted(store, work, recorded)
    finally:
        try:
            if session is not None:
                session.close()
        finally:
            lock.release()
