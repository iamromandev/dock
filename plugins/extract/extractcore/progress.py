"""Progress bars of an unpack, at most a few a second."""

import time

from dock_plugin import ui

BAR_EVERY = 0.25  # seconds between progress bars (4 a second; the final bar makes it at most 5)


class Progress:
    def __init__(self, total):
        self.total = total
        self.done = 0
        self.last = 0.0

    def update(self, n):
        self.done += n
        now = time.monotonic()
        if now - self.last >= BAR_EVERY:
            self.last = now
            ui.bar(self.percent())

    def percent(self):
        if not self.total:
            return None
        return min(99, int(self.done * 100 / self.total))
