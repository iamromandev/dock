"""Which plugins the server's runs use and which are being changed, so that a run and a change never meet."""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Iterable


class Uses:
    """One for the whole server. One lock around both tables: of a run and a change at once, one is refused."""

    def __init__(self):
        self._lock = threading.Lock()
        self._running: Counter[str] = Counter()  # plugin id -> how many runs use it
        self._changing: set[str] = set()

    def run(self, ids: Iterable[str]) -> Hold | str:
        """Claim plugins for a run; or the id of one that is being changed."""
        hold = Hold(self, changes=False)
        return hold.add(ids) or hold

    def change(self, plugin_id: str) -> Hold | str:
        """Claim a plugin to change it; or its id when a run uses it or it is being changed already."""
        hold = Hold(self, changes=True)
        with self._lock:
            if self._running[plugin_id] or plugin_id in self._changing:
                return plugin_id
            self._changing.add(plugin_id)
            hold.ids.add(plugin_id)
        return hold


class Hold:
    """What one run or one change has claimed, until `release`."""

    def __init__(self, uses: Uses, changes: bool):
        self._uses = uses
        self._changes = changes
        self.ids: set[str] = set()

    def add(self, ids: Iterable[str]) -> str | None:
        """Claim more plugins for a run; the id of one that is being changed, and then none of them is claimed."""
        uses, wanted = self._uses, set(ids)
        with uses._lock:
            for plugin_id in sorted(wanted):
                if plugin_id in uses._changing:
                    return plugin_id
            uses._running.update(wanted - self.ids)
            self.ids |= wanted
        return None

    def release(self) -> None:
        """Give everything back; a second call does nothing."""
        uses = self._uses
        with uses._lock:
            ids, self.ids = self.ids, set()
            if self._changes:
                uses._changing -= ids
                return
            for plugin_id in ids:
                uses._running[plugin_id] -= 1
                if not uses._running[plugin_id]:
                    del uses._running[plugin_id]
