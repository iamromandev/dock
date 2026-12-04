"""The settings SearXNG gets and the port the server binds."""

import json
import os
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import pytest
import serve

SRC = Path(__file__).resolve().parent.parent / "src"


def test_settings_are_local_json_and_news_only():
    # catches: a limiter left on, a public bind, no json format, or a non-news engine kept
    s = serve.build_settings("k" * 32)
    assert s["server"]["bind_address"] == "127.0.0.1"
    assert s["server"]["limiter"] is False
    assert s["server"]["secret_key"] == "k" * 32
    assert s["search"]["formats"] == ["html", "json"]
    assert s["use_default_settings"]["engines"]["keep_only"] == [*serve.NEWS_ENGINES, *serve.NETWORK_ENGINES]
    enabled = [e["name"] for e in s["engines"] if e["disabled"] is False]
    assert enabled == list(serve.NEWS_ENGINES)
    assert all(e["disabled"] is True for e in s["engines"] if e["name"] in serve.NETWORK_ENGINES)


def test_port_defaults_and_accepts_a_valid_value():
    # catches: a wrong default or a value that is not turned into an int
    assert serve.parse_port(None) == 7866
    assert serve.parse_port("") == 7866
    assert serve.parse_port("8123") == 8123


@pytest.mark.parametrize("bad", ["abc", "0", "1023", "65536", "-1", "78.5", "7866 x"])
def test_port_refuses_bad_or_out_of_range(bad):
    # catches: a bad PORT silently falling back or binding a privileged port
    with pytest.raises(ValueError):
        serve.parse_port(bad)


def test_settings_file_is_written_as_yaml_in_the_given_folder(tmp_path):
    # catches: settings written somewhere else or not loadable by SearXNG's yaml reader
    import yaml

    path = serve.write_settings(tmp_path, serve.build_settings("s" * 32))
    assert path == tmp_path / "settings.yml"
    assert yaml.safe_load(path.read_text())["search"]["formats"] == ["html", "json"]


def _online():
    try:
        socket.create_connection(("duckduckgo.com", 443), timeout=3).close()
    except OSError:
        return False
    return True


@pytest.mark.skipif(not _online(), reason="no network")
def test_server_answers_a_json_search():
    # catches: a server that starts but does not serve json search results
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    p = subprocess.Popen([sys.executable, str(SRC / "serve.py")], env={**os.environ, "PORT": str(port)})
    try:
        url = f"http://127.0.0.1:{port}/search?" + urllib.parse.urlencode(
            {"q": "technology", "format": "json", "categories": "news"}
        )
        for _ in range(60):
            try:
                with urllib.request.urlopen(url, timeout=30) as r:
                    data = json.load(r)
                break
            except OSError:
                time.sleep(1)
        else:
            pytest.fail("server did not answer")
        assert "results" in data
    finally:
        p.terminate()
        p.wait(10)


@pytest.mark.parametrize("host, code", [("127.0.0.1:7866", 200), ("localhost", 200),
                                        ("host.docker.internal:7866", 200), ("evil.com", 403),
                                        ("127.0.0.1.evil.com:80", 403), ("", 403)])
def test_host_guard_allows_only_local_names(host, code):
    # catches: DNS-rebinding access through a foreign Host header
    seen = []
    app = serve.host_guard(lambda environ, start: (start("200 OK", []), [b"ok"])[1])
    body = b"".join(app({"HTTP_HOST": host}, lambda status, headers: seen.append(status)))
    assert seen[0].startswith(str(code)) and (body == b"ok") == (code == 200)


def test_busy_port_exits_with_a_clear_message(monkeypatch):
    # catches: a traceback or a silent clash when the port is taken
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        monkeypatch.setenv("PORT", str(sock.getsockname()[1]))
        monkeypatch.delenv("DOCK_SERVER_PORT", raising=False)
        with pytest.raises(SystemExit, match=r"news server: port \d+ is already in use"):
            serve.main()


def test_searxng_loads_the_generated_settings_offline(tmp_path):
    # catches: settings SearXNG rejects (bad engine names, missing network); no search is made
    path = serve.write_settings(tmp_path, serve.build_settings(serve.make_secret()))
    code = ("from searx.webapp import app\n"
            "r = app.test_client().get('/config')\n"
            "print(r.status_code, sorted(e['name'] for e in r.get_json()['engines'] if e['enabled']))")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                       env={**os.environ, "SEARXNG_SETTINGS_PATH": str(path)})
    assert p.returncode == 0, p.stderr[-800:]
    assert p.stdout.startswith("200") and "wikinews" in p.stdout
