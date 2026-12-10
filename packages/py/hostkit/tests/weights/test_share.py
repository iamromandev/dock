"""The `share weights` setting: off by default, stored 0600, read again by a fresh process."""

import stat

import pytest
from hostkit.mesh.share import ShareSettings
from hostkit.mesh.wire import MeshError


def test_sharing_is_off_by_default_persists_when_turned_on_and_the_file_is_private(store):
    # bug: default on, a setting kept only in memory, or a world-readable file
    assert ShareSettings(store).weights() is False
    ShareSettings(store).set_weights(True)
    fresh = ShareSettings(store)
    assert fresh.weights() is True
    assert stat.S_IMODE(fresh.path.stat().st_mode) == 0o600
    fresh.set_weights(False)
    assert ShareSettings(store).weights() is False


@pytest.mark.parametrize("text", ["not json", '{"weights": "yes"}', "[]"])
def test_a_damaged_setting_file_is_an_error_naming_it(store, text):
    # bug: a damaged file read as "on" (sharing by accident) or as "off" without a word
    s = ShareSettings(store)
    s.set_weights(False)
    s.path.write_text(text)
    with pytest.raises(MeshError, match=r"share\.json"):
        s.weights()
