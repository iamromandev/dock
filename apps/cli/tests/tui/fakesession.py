"""A stand-in for hostkit's Session, for the tests of background tasks."""

import threading
import time


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


class FakeSession:
    """Stands in for hostkit's Session: invoke() runs `script(ui, session)` between ui.begin() and ui.end(), and
    cancel() counts only once the invoke has begun (a cancel from before begin() is stale, as in the real one)."""

    def __init__(self, ui_factory, script, gate=None, close_error=None, stubborn=False):
        self.ui, self.script, self.gate = ui_factory("p"), script, gate
        self.close_error = close_error  # close() raises it
        self.stubborn = stubborn        # a cancel does not change the exit code
        self.begun, self.cancelled, self.closed = False, threading.Event(), False

    def invoke(self, manifest, command, args):
        if self.gate is not None:
            self.gate.wait(5)
        self.begun = True  # Session.begin() comes before ui.begin(): a cancel from now on counts
        self.ui.begin()
        try:
            code = self.script(self.ui, self)
        except KeyboardInterrupt:  # the real Session ends a run its UI interrupted with 130
            code = 130
        finally:
            self.ui.end()
        return 130 if self.cancelled.is_set() and not self.stubborn else code

    def cancel(self):
        if self.begun:
            self.cancelled.set()

    def close(self):
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


def hold_until_cancelled(code):
    def script(ui, session):
        session.cancelled.wait(5)
        return code
    return script
