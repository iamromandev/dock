"""search.searx against a local fake http.server."""

import json
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest

from search import searx


@pytest.fixture
def server():
    state: dict = {"status": 200, "body": b"{}", "delay": 0, "paths": []}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            state["paths"].append(self.path)
            time.sleep(state["delay"])
            try:
                self.send_response(state["status"])
                self.send_header("Content-Length", str(len(state["body"])))
                self.end_headers()
                self.wfile.write(state["body"])
            except OSError:
                pass

        def log_message(self, format, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{httpd.server_port}"
    yield state
    httpd.shutdown()
    httpd.server_close()


def reply(server, **doc):
    server["body"] = json.dumps(doc).encode()


def test_query_params_and_parsed_items(server):
    # catches: wrong params, unencoded query, items not mapped
    reply(server, results=[{"title": "T", "url": "https://Ex.com/a", "content": "c",
                            "publishedDate": "2026-12-03T10:00:00"}],
          unresponsive_engines=[["brave", "timeout"]])
    res = searx.search(server["url"], "a&b c", 24)
    q = parse_qs(urlsplit(server["paths"][0]).query)
    assert q == {"q": ["a&b c"], "categories": ["news"], "format": ["json"], "time_range": ["day"]}
    assert res.unresponsive == ["brave"]
    (item,) = res.items
    assert (item.title, item.url, item.content, item.domain) == ("T", "https://Ex.com/a", "c", "ex.com")
    assert item.published == datetime(2026, 12, 3, 10, tzinfo=UTC)


def test_week_range_over_24h(server):
    # catches: time_range always day
    searx.search(server["url"], "x", 25)
    assert "time_range=week" in server["paths"][0]


def test_server_down():
    # catches: raw OSError instead of a clear message
    with pytest.raises(searx.SearchError, match=r"http://127\.0\.0\.1:9.*not running"):
        searx.search("http://127.0.0.1:9", "x", 24)


def test_http_error(server):
    # catches: an error status parsed as results
    server["status"] = 500
    with pytest.raises(searx.SearchError, match="HTTP 500"):
        searx.search(server["url"], "x", 24)


def test_timeout(server, monkeypatch):
    # catches: no timeout
    monkeypatch.setattr(searx, "TIMEOUT", 0.3)
    server["delay"] = 1.5
    with pytest.raises(searx.SearchError, match="timed out"):
        searx.search(server["url"], "x", 24)


def test_too_large(server):
    # catches: unbounded read
    server["body"] = b" " * (6 * 1024 * 1024)
    with pytest.raises(searx.SearchError, match="too large"):
        searx.search(server["url"], "x", 24)


@pytest.mark.parametrize("body", [b"not json", b"[1]", b'{"results": 5}'])
def test_bad_json(server, body):
    # catches: JSONDecodeError or a wrong shape leaking
    server["body"] = body
    with pytest.raises(searx.SearchError, match="not valid"):
        searx.search(server["url"], "x", 24)


@pytest.mark.parametrize("text, want", [
    ("2026-12-03T10:00:00Z", datetime(2026, 12, 3, 10, tzinfo=UTC)),
    ("2026-12-03T12:00:00+02:00", datetime(2026, 12, 3, 10, tzinfo=UTC)),
    ("2026-12-03T10:00:00", datetime(2026, 12, 3, 10, tzinfo=UTC)),
    ("2026-12-03", datetime(2026, 12, 3, 12, tzinfo=UTC)),
    ("0001-01-01T00:00:00+05:00", None), ("9999-12-31T23:59:59-05:00", None),
    ("yesterday", None), (None, None), (5, None),
])
def test_date_parsing(text, want):
    # catches: naive datetimes, crashes on junk
    assert searx.parse_date(text) == want


@pytest.mark.parametrize("value", ["ftp://x", "localhost:7866", "http://", "not a url", "http://h:99999"])
def test_bad_searx_url_variable_refused(monkeypatch, value):
    # catches: a malformed DOCK_NEWS_SEARX_URL reaching the connection code
    monkeypatch.setenv(searx.URL_VAR, value)
    with pytest.raises(searx.SearchError, match="DOCK_NEWS_SEARX_URL is not a valid http"):
        searx.base_url()
