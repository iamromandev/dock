"""No test here touches the user's launchd: the default LaunchAgents folder is a temporary one and a real launchctl
call fails the test. `launchctl` is a fake one."""

import pytest

from hostkit import launchd


@pytest.fixture(autouse=True)
def no_launchd(monkeypatch, tmp_path):
    def refuse(argv, timeout):
        pytest.fail(f"a real launchctl call: {argv}")

    monkeypatch.setattr(launchd, "AGENTS_DIR", tmp_path / "LaunchAgents")
    monkeypatch.setattr(launchd, "run_bounded", refuse)


class Launchctl:
    """One label: `lingers` is how many `print` calls still find it after a bootout; `refuses` is what a bootstrap
    that fails prints; `on_bootout` runs as the bootout arrives."""

    def __init__(self):
        self.loaded = False
        self.lingers = 0
        self.refuses = None
        self.on_bootout = lambda: None
        self.calls = []
        self._left = None

    def __call__(self, argv, timeout):
        verb = argv[1]
        self.calls.append(verb)
        if verb == "print":
            if self._left is not None:
                if self._left <= 0:
                    self.loaded, self._left = False, None
                else:
                    self._left -= 1
            return (0, "state = running") if self.loaded else (113, "Could not find service")
        if verb == "bootout":
            self.on_bootout()
            self._left = self.lingers
            return 0, ""
        assert verb == "bootstrap"
        if self.refuses is not None:
            return 5, self.refuses
        assert not self.loaded, "bootstrap while the old agent is still there"
        self.loaded = True
        return 0, ""


@pytest.fixture
def launchctl():
    return Launchctl()
