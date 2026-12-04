"""audio.narrate: the wording of a failed connection."""

import socket

import pytest

from audio import narrate
from plugkit import cancel
from plugkit.cancel import Failure


def test_an_unreachable_server_is_told_with_the_start_hint():
    # catches: net.request rewording its failure so the plugin's own message (UNREACHABLE prefix) is lost
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with pytest.raises(Failure) as e:
        narrate.speak(f"http://127.0.0.1:{port}", "hello", "af_heart", cancel.Call())
    assert f"narrate server not reachable at http://127.0.0.1:{port}; start it with" in str(e.value)
    assert "dock narrate" in str(e.value) and narrate.URL_VAR in str(e.value)
