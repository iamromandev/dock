"""The host UI for a remote client: plugin messages become `ui` frames.

Params go through the same host uimsg helpers as the CLI, so every client gets cleaned, normalised params. An
invalid message raises uimsg.Invalid, which the host turns into -32602 (requests) or a log line (notifications).
"""

from __future__ import annotations

from collections.abc import Callable

from hostkit import uimsg

from src.client.asks import Asks
from src.client.rowfiles import confirm
from src.wire import protocol


class RemoteUI:
    def __init__(
        self,
        send: Callable[[dict], None],
        run_id: str,
        asks: Asks | None = None,
        opens: dict[str, set[str]] | None = None,
        roots: list[str] | tuple = (),
    ):
        """`opens`: for each table of the plugin's screen, the columns that name a file to open; only files inside
        `roots` (real paths) are confirmed."""
        self._send = send
        self.run_id = run_id
        self.asks = asks
        self.opens = opens or {}
        self.roots = list(roots)

    def _ui(self, method: str, params: dict) -> None:
        self._send(protocol.ui(self.run_id, method, params))

    def begin(self) -> None:
        pass

    def end(self) -> None:
        pass

    def output(self, p: dict) -> None:
        self._ui("output", {"text": uimsg.sanitize(str(p.get("text", "")), newlines=True, tabs=True)})

    def log(self, p: dict) -> None:
        level = uimsg.sanitize(str(p.get("level", "info")))
        self._ui("log", {"level": level, "message": uimsg.sanitize(str(p.get("message", "")), newlines=True)})

    def bar(self, p: dict) -> None:
        self._ui("bar", uimsg.bar(p))

    def table(self, p: dict) -> None:
        self._ui("table", uimsg.table(p))

    def rows(self, p: dict) -> None:
        data = uimsg.rows(p)
        opened = self.opens.get(data["id"], set())
        files = {  # by the name as the plugin sent it: the cleaned one that is shown can be that of no file
            column: confirm([str(row[i]) for row in p["rows"]], self.roots)
            for i, column in enumerate(data["columns"])
            if column in opened
        }
        self._ui("rows", {**data, "files": files} if files else data)

    def panel(self, p: dict) -> None:
        self._ui("panel", uimsg.panel(p))

    def clear(self, p: dict) -> None:
        self._ui("clear", uimsg.clear(p))

    def warn(self, message: str) -> None:
        self._ui("warn", {"message": message})

    def _ask(self, method: str, params: dict) -> dict:
        if self.asks is None:
            return {"eof": True}
        return self.asks.ask(self._send, lambda n: protocol.ask(self.run_id, n, method, params))

    def prompt_user(self, p: dict) -> dict:
        params = {"prompt": uimsg.sanitize(str(p.get("prompt", "> ")))}
        if p.get("kind") == "confirm":  # a yes or no question; any other value counts as absent
            params["kind"] = "confirm"
        elif p.get("kind") == "button":
            params |= uimsg.button(p)
        return self._ask("prompt_user", params)

    def form(self, p: dict) -> dict:
        """The client sees display text only (`choices`, `default`) and answers a choice with its displayed text; the
        plugin gets the raw value back, mapped here."""
        data = uimsg.form(p)
        fields = {f["name"]: f for f in data["fields"]}
        shown = {**data, "fields": [{k: v for k, v in f.items() if k not in ("values", "raw_default")}
                                    for f in data["fields"]]}
        result = self._ask("form", shown)
        values = result.get("values")
        if isinstance(values, dict):
            for name, v in values.items():
                f = fields.get(name)
                if f is not None and f["type"] == "choice":
                    if v not in f["choices"]:
                        raise uimsg.Invalid(f"no valid answer for {name}")
                    values[name] = f["values"][f["choices"].index(v)]
        return result

    def pick(self, p: dict) -> dict:
        """The client gets the cleaned list; its answer is checked against that list before the plugin sees it."""
        data = uimsg.pick(p)
        return uimsg.pick_answer(data, self._ask("pick", data))

    def handlers(self) -> dict:
        return {
            "output": self.output,
            "log": self.log,
            "bar": self.bar,
            "table": self.table,
            "panel": self.panel,
            "clear": self.clear,
            "rows": self.rows,
            "prompt_user": self.prompt_user,
            "form": self.form,
            "pick": self.pick,
        }
