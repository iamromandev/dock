"""Fixtures for the job-watch CLI tests: hostkit's job calls and the desktop notifier are replaced, nothing runs for real."""

import pytest
from watchkit import Fake


@pytest.fixture
def fake(monkeypatch):
    return Fake(monkeypatch)
