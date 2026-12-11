"""No CLI test may post a real desktop notification: the notifier is replaced by a recorder for every test."""

import pytest
from hostkit import notify


@pytest.fixture(autouse=True)
def notified(monkeypatch):
    """The (title, body) of every notification a test caused; the fake notifier reports it was not shown."""
    seen: list[tuple[str, str]] = []

    def record(title, body, **_):
        seen.append((title, body))
        return False

    monkeypatch.setattr(notify, "desktop", record)
    return seen
