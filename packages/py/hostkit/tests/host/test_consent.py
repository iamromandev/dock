"""The first build of a folder asks once; the answer is remembered in <home>/host/consent.json (0600)."""

import json
import stat

import pytest
from hostkit.approve import Approver
from hostkit.host import consent
from hostkit.host.errors import HostError


def approver(yes=False, interactive=False, answers=()):
    asked = []
    queue = list(answers)

    def ask(q):
        asked.append(q)
        return queue.pop(0)

    a = Approver(yes, interactive, ask, notice=lambda _: None)
    a.asked = asked
    return a


def test_without_a_terminal_and_without_yes_the_build_is_refused_and_nothing_is_stored(tmp_path):
    # bug: a script builds (runs installs with network) an unknown folder unasked
    with pytest.raises(HostError, match=r"terminal.*--yes"):
        consent.ensure(tmp_path / "home", tmp_path, approver())
    assert not (tmp_path / "home" / "host" / "consent.json").exists()


def test_yes_allows_is_remembered_with_mode_0600_and_is_not_asked_again(tmp_path):
    # bug: the answer is not stored, the file is world-readable, or the question repeats
    home, folder = tmp_path / "home", tmp_path / "proj"
    folder.mkdir()
    consent.ensure(home, folder, approver(yes=True))
    path = home / "host" / "consent.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert list(json.loads(path.read_text())) == [str(folder.resolve())]
    consent.ensure(home, folder, approver())   # would be refused if it asked


def test_a_typed_yes_allows_and_anything_else_declines_and_stores_nothing(tmp_path):
    # bug: a "n" or an empty answer counts as consent
    home = tmp_path / "home"
    a = approver(interactive=True, answers=["n"])
    with pytest.raises(HostError, match="declined"):
        consent.ensure(home, tmp_path, a)
    assert "dependency installs" in a.asked[0] and "network" in a.asked[0]
    assert not (home / "host" / "consent.json").exists()
    consent.ensure(home, tmp_path, approver(interactive=True, answers=["y"]))
    assert (home / "host" / "consent.json").exists()
