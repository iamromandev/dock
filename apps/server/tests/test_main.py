import logging
import socket
from unittest import mock

import pytest

from src import main


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCK_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DOCK_SERVER_TOKEN", "t")
    monkeypatch.chdir(tmp_path)
    logger = logging.getLogger("websockets")
    level = logger.level
    yield
    logger.setLevel(level)


def test_port_in_use_prints_one_line_and_exits_1(env, capsys):
    # bug: a bind failure ends in a traceback instead of "dock-server: ..." and exit code 1
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        code = main.main(["--port", str(busy.getsockname()[1])])
    err = capsys.readouterr().err
    assert code == 1 and err.startswith("dock-server: ") and "Traceback" not in err and len(err.splitlines()) == 1


@pytest.mark.parametrize("argv", [[], ["--pick-files"], ["--allow-install"]])
def test_the_start_is_logged_with_what_an_option_gives_away(env, monkeypatch, caplog, argv):
    # bug: the server's owner is not told that runs may read any file, or that a client may install plugins
    monkeypatch.setattr(main.server, "serve", lambda cfg, store: mock.MagicMock())
    caplog.set_level(logging.INFO)
    assert main.main(["--port", "0", *argv]) == 0
    assert "listening on" in caplog.text
    for option, gives in (("--pick-files", "read any file"), ("--allow-install", "install plugins of the catalog")):
        said = [m for m in caplog.messages if f"{option} is on" in m and gives in m]
        assert len(said) == (option in argv)


def test_websockets_logger_is_capped_at_warning(env):
    # bug: websockets logs frame payloads (the token) at DEBUG when the root level is lowered
    main.main(["--max-runs", "0"])
    assert logging.getLogger("websockets").level == logging.WARNING
