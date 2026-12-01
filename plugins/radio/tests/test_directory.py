"""The Radio Browser client against a local stand-in directory server."""

import json
import os
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from clients import directory
from plugkit.cancel import Call, Failure

ITEMS = [
    {"name": "Jazz \x1b[31mFM\x1b[0m", "url": "http://plain", "url_resolved": "http://resolved/stream", "countrycode": "GB",
     "country": "The UK", "tags": "jazz,soul", "bitrate": 128},
    {"name": "Fallback", "url": "https://only.url/x", "url_resolved": "", "country": "", "tags": "", "bitrate": 0},
    {"name": "Ftp", "url": "ftp://x/y", "url_resolved": "ftp://x/y", "bitrate": 1},
    {"name": "No url", "url": "", "url_resolved": ""},
    {"name": "Bad bitrate", "url": "http://b", "url_resolved": "http://b", "bitrate": "fast"},
    {"name": 5, "url": "http://b", "url_resolved": "http://b"},
    "junk",
]


class Fake:
    """Answers every GET with `body` (bytes) and records the requests."""

    def __init__(self, body=None, status=200, headers=None, delay=0):
        self.requests = []
        headers = {"Content-Type": "application/json"} if headers is None else headers
        data = json.dumps(ITEMS).encode() if body is None else body
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.requests.append((self.path, dict(self.headers)))
                if delay:
                    time.sleep(delay)
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def dead_url():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}"


class Search(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.addCleanup(self.fake.close)

    def test_query_and_mapping(self):
        # Bug caught: a wrong query parameter, a missing User-Agent, or an unsafe/ill-typed entry getting through.
        got = directory.search(Call(), "jazz", "gb", "soul", mirrors=[self.fake.url])
        (path, headers), = self.fake.requests
        parts = urlsplit(path)
        self.assertEqual(parts.path, "/json/stations/search")
        self.assertEqual({k: v[0] for k, v in parse_qs(parts.query).items()}, {
            "name": "jazz", "countrycode": "GB", "tag": "soul", "hidebroken": "true", "order": "clickcount",
            "reverse": "true", "limit": "20"})
        self.assertEqual(headers["User-Agent"], "dock-radio/0.1")
        self.assertEqual(got, [
            {"name": "Jazz FM", "url": "http://resolved/stream", "country": "The UK", "tags": "jazz,soul", "bitrate": 128},
            {"name": "Fallback", "url": "https://only.url/x", "country": "", "tags": "", "bitrate": 0},
        ])

    def test_a_long_country_is_sent_as_country(self):
        # Bug caught: a country name sent as countrycode (or a code as a name) matches nothing.
        directory.search(Call(), "", "Germany", None, mirrors=[self.fake.url])
        query = parse_qs(urlsplit(self.fake.requests[0][0]).query)
        self.assertEqual(query["country"], ["Germany"])
        self.assertNotIn("countrycode", query)
        self.assertNotIn("name", query)

    def test_the_directory_variable_is_the_only_base(self):
        # Bug caught: the variable is ignored, or a failure falls back to the public mirrors.
        with mock.patch.dict(os.environ, {"DOCK_RADIO_DIRECTORY": self.fake.url}):
            self.assertEqual(len(directory.search(Call(), "x", None, None)), 2)
        with mock.patch.dict(os.environ, {"DOCK_RADIO_DIRECTORY": dead_url()}), self.assertRaises(Failure) as cm:
            directory.search(Call(), "x", None, None)
        self.assertIn("station directory", str(cm.exception))

    def test_the_next_mirror_answers_when_the_first_refuses(self):
        # Bug caught: one dead mirror fails the whole search.
        self.assertEqual(len(directory.search(Call(), "x", None, None, mirrors=[dead_url(), self.fake.url])), 2)

    def test_a_reply_over_the_cap_is_refused(self):
        # Bug caught: an endless reply is read into memory.
        with mock.patch.object(directory, "MAX_REPLY", 50), self.assertRaises(Failure):
            directory.search(Call(), "x", None, None, mirrors=[self.fake.url])

    def test_a_reply_that_is_not_a_list_is_refused(self):
        # Bug caught: an object reply crashes the plugin with a traceback instead of a message.
        fake = Fake(b'{"a": 1}')
        self.addCleanup(fake.close)
        with self.assertRaises(Failure):
            directory.search(Call(), "x", None, None, mirrors=[fake.url])


class Mirrors(unittest.TestCase):
    def test_the_mirror_list_gives_https_bases(self):
        # Bug caught: names are used without a scheme, or a name with odd characters becomes a URL.
        fake = Fake(b'[{"name": "a.api.radio-browser.info"}, {"name": "b/evil"}, {"nope": 1}, '
                    b'{"name": "C.API.radio-browser.info"}]')
        self.addCleanup(fake.close)
        self.assertEqual(directory.bases(Call(), servers_url=fake.url + "/json/servers"),
                         ["https://a.api.radio-browser.info", "https://c.api.radio-browser.info"])

    def test_mirror_names_outside_the_directory_domain_are_dropped(self):
        # Bug caught: a poisoned list sends requests to an internal address or another host.
        bad = ["10.0.0.5", "localhost", "169.254.169.254", "evil.com", "a@b.api.radio-browser.info", "a:80",
               "x.api.radio-browser.info.evil.com", "a" * 250 + ".api.radio-browser.info"]
        fake = Fake(json.dumps([{"name": n} for n in bad + ["de2.api.radio-browser.info"]]).encode())
        self.addCleanup(fake.close)
        self.assertEqual(directory.bases(Call(), servers_url=fake.url + "/json/servers"),
                         ["https://de2.api.radio-browser.info"])
        only_bad = Fake(json.dumps([{"name": n} for n in bad]).encode())
        self.addCleanup(only_bad.close)
        self.assertEqual(directory.bases(Call(), servers_url=only_bad.url + "/json/servers"),
                         ["https://de1.api.radio-browser.info"])

    def test_a_failing_list_falls_back_to_the_default_mirror(self):
        # Bug caught: a failing list lookup leaves no mirror to try.
        self.assertEqual(directory.bases(Call(), servers_url=dead_url() + "/json/servers"),
                         ["https://de1.api.radio-browser.info"])


class Safety(unittest.TestCase):
    def test_a_bad_directory_variable_is_refused_naming_it(self):
        # Bug caught: DOCK_RADIO_DIRECTORY with a file, ftp, userinfo or query URL is used as is.
        for url in ("ftp://x", "file:///etc", "https://u:p@h", "https://h/?q", "https://h/#f", "https://h:99999", "http://"):
            with self.subTest(url), mock.patch.dict(os.environ, {"DOCK_RADIO_DIRECTORY": url}):
                with self.assertRaises(Failure) as cm:
                    directory.search(Call(), "x", None, None)
                self.assertIn("DOCK_RADIO_DIRECTORY", str(cm.exception))
                self.assertNotIn("cannot reach", str(cm.exception))

    def test_the_opener_has_no_file_ftp_or_data_handlers(self):
        # Bug caught: the default opener would read file: and ftp: URLs.
        names = {type(h).__name__ for h in directory.OPENER.handlers}
        self.assertFalse(names & {"FileHandler", "FTPHandler", "DataHandler"}, names)

    def test_plain_http_is_refused_unless_it_came_from_the_override(self):
        # Bug caught: a public mirror or list is fetched over http.
        fake = Fake()
        self.addCleanup(fake.close)
        with self.assertRaises(Failure):
            directory.fetch(fake.url)
        self.assertEqual(fake.requests, [])

    def test_a_redirect_is_not_followed(self):
        # Bug caught: a 302 sends the request on to its Location (a way into the local network).
        target = Fake()
        self.addCleanup(target.close)
        redirect = Fake(b"[]", status=302, headers={"Location": target.url + "/x", "Content-Type": "application/json"})
        self.addCleanup(redirect.close)
        with self.assertRaises(Failure) as cm:
            directory.search(Call(), "x", None, None, mirrors=[redirect.url])
        self.assertIn("station directory", str(cm.exception))
        self.assertEqual(target.requests, [])

    def test_an_unexpected_status_or_content_type_is_refused(self):
        # Bug caught: an error page or HTML body is parsed as a station list.
        for status, headers in ((500, {"Content-Type": "application/json"}), (200, {"Content-Type": "text/html"}),
                                (200, {})):
            with self.subTest(status=status, headers=headers):
                fake = Fake(status=status, headers=headers)
                self.addCleanup(fake.close)
                with self.assertRaises(Failure):
                    directory.search(Call(), "x", None, None, mirrors=[fake.url])

    def test_a_json_content_type_with_parameters_is_accepted(self):
        # Bug caught: "application/json; charset=utf-8" is rejected.
        fake = Fake(headers={"Content-Type": "application/json; charset=utf-8"})
        self.addCleanup(fake.close)
        self.assertEqual(len(directory.search(Call(), "x", None, None, mirrors=[fake.url])), 2)
