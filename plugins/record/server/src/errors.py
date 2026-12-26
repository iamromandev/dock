"""What the helper refuses, and the little it may log."""

import sys


class Refusal(Exception):
    """A request that gets no result: the HTTP status, and the reason in words for the user."""

    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status, self.reason = status, reason


def log(error: BaseException | None, where: str):
    """Logs only the kind of error: its message or traceback could name a file or a microphone."""
    print(f"dock record helper: {type(error).__name__} in {where}", file=sys.stderr, flush=True)
