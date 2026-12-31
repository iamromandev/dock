"""[app]: the list screen a client draws for a plugin. Checked when the manifest is loaded; what clients get holds
only known keys, so that a manifest written for a newer dock still installs."""

from __future__ import annotations

import re

from hostkit.cleantext import sanitize
from hostkit.inputs import InputSpec
from hostkit.uispec import text

MAX_TEXT = 64
MAX_LINE = 300
MAX_TABS = 6
MAX_FILTERS = 4
MAX_BUTTONS = 3
MAX_TABLES = 16
MAX_COLUMNS = 64
_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")
_INT64 = range(-(2**63), 2**63)  # clients read the numbers as 64 bits


def app_from_toml(raw: object, commands: list) -> dict | None:
    """The checked [app] section, also its wire form; None for a screen this dock does not know.
    `commands`: the plugin's manifest.Command list. ValueError names the place and the wrong name."""
    app = _Table(raw, "app")
    if app.required("screen", str, "a string") != "list":
        return None
    out: dict = {"title": app.text("title"), "screen": "list", "command": app.required("command", str, "a string")}
    command = next((c for c in commands if c.name == out["command"]), None)
    if command is None:
        raise app.fail(f"'command': the plugin has no command {_quoted(out['command'])}")
    runs = _Runs(command.name, command.inputs or [])
    tables = out["tables"] = _tables(app)
    if "start" in app.raw:
        out["start"] = runs.check(app, "start")
    filters = _filters(app, tables, runs) if "filters" in app.raw else {}
    if "search" in app.raw:
        search = app.table("search")
        out["search"] = {"label": search.text("label"), "run": runs.check(search, "run", {"text", *filters})}
    if filters:
        out["filters"] = filters
    out["tabs"] = [_tab(tab, tables, runs) for tab in app.tables("tabs", MAX_TABS, required=True)]
    if "status" in app.raw:
        out["status"] = _status(app.table("status"), tables, runs)
    return out


def opens(app: dict | None) -> dict[str, set[str]]:
    """For each table of a checked section, the columns that name a file an action opens."""
    out: dict[str, set[str]] = {}
    for tab in (app or {}).get("tabs", []):
        actions = [*tab["buttons"], *([tab["click"]] if "click" in tab else [])]
        if columns := {a["open"] for a in actions if "open" in a}:
            out.setdefault(tab["table"], set()).update(columns)
    return out


def _quoted(name: str) -> str:
    return f"'{sanitize(name)}'"


class _Table:
    """A table of the section, with its place for the messages."""

    def __init__(self, raw: object, place: str):
        self.place = place
        if not isinstance(raw, dict):
            raise self.fail("must be a table")
        self.raw = raw

    def fail(self, reason: str) -> ValueError:
        return ValueError(f"{self.place}: {reason}")

    def required(self, key: str, kind: type, what: str):
        if key not in self.raw:
            raise self.fail(f"'{key}' is missing")
        value = self.raw[key]
        if not isinstance(value, kind):
            raise self.fail(f"'{key}' must be {what}")
        return value

    def text(self, key: str, limit: int = MAX_TEXT) -> str:
        if key not in self.raw:
            raise self.fail(f"'{key}' is missing")
        return text(self.raw[key], f"'{key}'", limit, self.fail)

    def table(self, key: str) -> _Table:
        if key not in self.raw:
            raise self.fail(f"'{key}' is missing")
        return _Table(self.raw[key], f"{self.place}: {key}")

    def tables(self, key: str, most: int, *, required: bool = False) -> list[_Table]:
        """An array of tables; `required` also asks for at least one."""
        value = self.required(key, list, "a list") if required else self.raw.get(key, [])
        if not isinstance(value, list):
            raise self.fail(f"'{key}' must be a list")
        if len(value) > most or (required and not value):
            raise self.fail(f"'{key}' must have {1 if required else 0} to {most} entries")
        return [_Table(item, f"{self.place}: {key.removesuffix('s')} {n}") for n, item in enumerate(value, 1)]


class _Runs:
    """Checks a run against the inputs of the section's command."""

    def __init__(self, command: str, inputs: list[InputSpec]):
        self.command = command
        self.specs = {s.name: s for s in inputs}

    def check(self, holder: _Table, key: str, names: set[str] | None = None) -> dict:
        """`names`: the placeholders the run may hold."""
        run = holder.table(key)
        for name, value in run.raw.items():
            spec = self.specs.get(name)
            if spec is None:
                raise run.fail(f"command {_quoted(self.command)} has no input {_quoted(name)}")
            self._value(run, spec, value, names or set())
        for spec in self.specs.values():
            if spec.required and spec.name not in run.raw:
                raise run.fail(f"the required input {_quoted(spec.name)} is missing")
        return dict(run.raw)

    @staticmethod
    def _value(run: _Table, spec: InputSpec, value: object, names: set[str]) -> None:
        where = f"input {_quoted(spec.name)}"
        if spec.type == "bool":
            ok = isinstance(value, bool)
        elif spec.type == "list":
            ok = isinstance(value, list) and all(isinstance(v, str) for v in value)
        elif spec.type == "int":
            ok = (type(value) is int and value in _INT64) or (
                isinstance(value, str) and _PLACEHOLDER.search(value) is not None
            )
        else:
            ok = isinstance(value, str)
        if not ok:
            raise run.fail(f"{where} must be {spec.type}")
        for item in value if isinstance(value, list) else [value]:
            if not isinstance(item, str):
                continue
            if not item.strip() or sanitize(item) != item:
                raise run.fail(f"{where} must not be empty or hold control or bidi characters")
            if spec.type == "list" and _PLACEHOLDER.search(item):
                raise run.fail(f"{where}: a list input takes no placeholder")
            _placeholders(run, where, item, names)


def _placeholders(holder: _Table, where: str, value: str, names: set[str]) -> None:
    for name in _PLACEHOLDER.findall(value):
        if name not in names:
            raise holder.fail(f"{where}: {{{sanitize(name)}}} can not be used here")


def _template(holder: _Table, key: str, columns: set[str]) -> str:
    value = holder.text(key, MAX_LINE)
    _placeholders(holder, f"'{key}'", value, columns)
    return value


def _tables(app: _Table) -> dict[str, list[str]]:
    tables = app.table("tables")
    if not 0 < len(tables.raw) <= MAX_TABLES:
        raise app.fail(f"'tables' must have 1 to {MAX_TABLES} entries")
    out = {}
    for name, columns in tables.raw.items():
        where = _quoted(name)
        text(name, f"the name {where}", MAX_TEXT, tables.fail)
        if not isinstance(columns, list) or not 0 < len(columns) <= MAX_COLUMNS:
            raise tables.fail(f"{where} must be a list of 1 to {MAX_COLUMNS} column names")
        for column in columns:
            text(column, f"each column of {where}", MAX_TEXT, tables.fail)
        if len(set(columns)) != len(columns):
            raise tables.fail(f"{where} lists a column twice")
        out[name] = list(columns)
    return out


def _table_name(holder: _Table, tables: dict) -> str:
    name = holder.required("table", str, "a string")
    if name not in tables:
        raise holder.fail(f"'table': {_quoted(name)} is not declared in 'tables'")
    return name


def _column(holder: _Table, key: str, table: str, tables: dict) -> str:
    name = holder.required(key, str, "a string")
    if name not in tables[table]:
        raise holder.fail(f"'{key}': the table {_quoted(table)} has no column {_quoted(name)}")
    return name


def _filters(app: _Table, tables: dict, runs: _Runs) -> dict:
    filters = app.table("filters")
    if len(filters.raw) > MAX_FILTERS:
        raise app.fail(f"'filters' must have at most {MAX_FILTERS} entries")
    out = {}
    for name in filters.raw:
        text(name, f"the name {_quoted(name)}", MAX_TEXT, filters.fail)
        if name == "text":
            raise filters.fail("a filter can not be named 'text': it is the search box")
        entry = filters.table(name)
        clean: dict = {"label": entry.text("label")}
        out[name] = clean
        if "suggest" in entry.raw:
            suggest = entry.table("suggest")
            table = _table_name(suggest, tables)
            clean["suggest"] = {
                "table": table,
                "column": _column(suggest, "column", table, tables),
                "run": runs.check(suggest, "run"),
            }
    return out


def _action(holder: _Table, table: str, tables: dict, runs: _Runs) -> dict:
    """A click or a row's button: it runs the command with the row's values, or opens the file a column names."""
    if ("run" in holder.raw) == ("open" in holder.raw):
        raise holder.fail("needs one of 'run' and 'open'")
    if "open" in holder.raw:
        return {"open": _column(holder, "open", table, tables)}
    return {"run": runs.check(holder, "run", set(tables[table]))}


def _run_button(holder: _Table, runs: _Runs, names: set[str] | None = None) -> dict:
    if "open" in holder.raw:
        raise holder.fail("'open' can not be used here, only 'run'")
    return {"label": holder.text("label"), "run": runs.check(holder, "run", names)}


def _tab(tab: _Table, tables: dict, runs: _Runs) -> dict:
    title = tab.text("title")
    table = _table_name(tab, tables)
    columns = set(tables[table])
    out: dict = {"title": title, "table": table, "line": _template(tab, "line", columns)}
    if "detail" in tab.raw:
        out["detail"] = _template(tab, "detail", columns)
    for key in ("hint", "empty"):
        if key in tab.raw:
            out[key] = tab.text(key, MAX_LINE)
    if "open_run" in tab.raw:
        out["open_run"] = runs.check(tab, "open_run")
    if "click" in tab.raw:
        out["click"] = _action(tab.table("click"), table, tables, runs)
    out["buttons"] = [
        {"label": b.text("label"), **_action(b, table, tables, runs)} for b in tab.tables("buttons", MAX_BUTTONS)
    ]
    out["actions"] = [_run_button(a, runs) for a in tab.tables("actions", MAX_BUTTONS)]
    return out


def _status(status: _Table, tables: dict, runs: _Runs) -> dict:
    table = _table_name(status, tables)
    columns = set(tables[table])
    out = {"table": table, "line": _template(status, "line", columns), "empty": status.text("empty", MAX_LINE)}
    if "button" in status.raw:
        out["button"] = _run_button(status.table("button"), runs, columns)
    return out
