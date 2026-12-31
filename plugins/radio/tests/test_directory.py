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
UUID = "960761d9-0601-11e8-ae97-52543be04c81"
OTHER_UUID = "960761da-0601-11e8-ae97-52543be04c81"
ABSENT_UUID = "960761db-0601-11e8-ae97-52543be04c81"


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
            {"id": "", "name": "Jazz FM", "url": "http://resolved/stream", "country": "The UK", "tags": "jazz,soul",
             "bitrate": 128},
            {"id": "", "name": "Fallback", "url": "https://only.url/x", "country": "", "tags": "", "bitrate": 0},
        ])

    def test_a_station_keeps_only_an_id_that_is_a_uuid(self):
        # Bug caught: any text of the directory becomes an id that later goes into a URL.
        item = {"name": "A", "url": "http://a"}
        got = [directory.station(dict(item, stationuuid=v))["id"] for v in (UUID, "../x", UUID + "&a=1", 5, None)]
        self.assertEqual(got, [UUID, "", "", "", ""])

    def test_by_id_gives_only_the_station_with_that_id(self):
        # Bug caught: the first reply is taken although it is another station, or the id is not sent.
        item = {"name": "A", "url": "http://a", "stationuuid": UUID}
        fake = Fake(json.dumps([dict(item, name="Other", stationuuid=OTHER_UUID), item]).encode())
        self.addCleanup(fake.close)
        self.assertEqual(directory.by_id(Call(), UUID, mirrors=[fake.url])["name"], "A")
        self.assertEqual(fake.requests[0][0], f"/json/stations/byuuid?uuids={UUID}")
        self.assertIsNone(directory.by_id(Call(), ABSENT_UUID, mirrors=[fake.url]))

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


class Channels(unittest.TestCase):
    def ask(self, body, *args):
        fake = Fake(body)
        self.addCleanup(fake.close)
        got = directory.channels(Call(), *args, mirrors=[fake.url])
        return got, fake.requests

    def test_path_and_query_per_kind_with_and_without_a_word(self):
        # Bug caught: wrong endpoint, or the word sent as a path filter (the live /json/countries/<word> answers []
        # even for "Germany"), or no limit with a word (the live tags list then stops at 1000 of 11,451).
        base = {"order": "stationcount", "reverse": "true", "hidebroken": "true"}
        cases = [(("tags",), "/json/tags", {**base, "limit": "30"}),
                 (("countries",), "/json/countries", {**base, "limit": "30"}),
                 (("languages",), "/json/languages", {**base, "limit": "30"}),
                 (("tags", "jazz"), "/json/tags", {**base, "limit": "100000"}),
                 (("countries", "ger"), "/json/countries", {**base, "limit": "100000"}),
                 (("languages", "a/b"), "/json/languages", {**base, "limit": "100000"})]
        for args, path, query in cases:
            with self.subTest(args):
                _, requests = self.ask(b"[]", *args)
                self.assertEqual(len(requests), 1)
                parts = urlsplit(requests[0][0])
                self.assertEqual(parts.path, path)
                self.assertEqual({k: v[0] for k, v in parse_qs(parts.query).items()}, query)

    def test_a_word_keeps_the_names_that_contain_it_in_any_case(self):
        # Bug caught: prefix-only or case-sensitive matching, so "ger" misses "Algeria" or "Germany".
        body = json.dumps([{"name": n, "stationcount": c} for n, c in
                           [("Germany", 3904), ("France", 900), ("Algeria", 41), ("The Niger", 2)]]).encode()
        got, _ = self.ask(body, "countries", "GER")
        self.assertEqual([g["name"] for g in got], ["Germany", "Algeria", "The Niger"])

    def test_bad_entries_are_dropped_and_names_cleaned(self):
        # Bug caught: a non-dict, empty name, bool/negative/string count, or an escape code gets through.
        body = json.dumps([{"name": "ja\x1b[31mzz", "stationcount": 7}, {"name": "x\x1b[0m\x07", "stationcount": 1},
                           {"name": "", "stationcount": 3}, {"name": "\x1b[2J", "stationcount": 3},
                           {"name": 5, "stationcount": 3}, {"name": "t", "stationcount": True},
                           {"name": "n", "stationcount": -1}, {"name": "s", "stationcount": "9"},
                           {"name": "m"}, "junk", {"name": "zero", "stationcount": 0}]).encode()
        got, _ = self.ask(body, "tags")
        self.assertEqual(got, [{"name": "jazz", "count": 7}, {"name": "x", "count": 1}, {"name": "zero", "count": 0}])

    def test_at_most_30_are_kept(self):
        # Bug caught: a directory that ignores the limit floods the list.
        body = json.dumps([{"name": f"g{i}", "stationcount": i} for i in range(50)]).encode()
        self.assertEqual(len(self.ask(body, "tags")[0]), 30)

    def test_the_next_mirror_answers_and_a_non_list_is_refused(self):
        # Bug caught: channels skips mirror fallback, or an object reply crashes with a traceback.
        fake = Fake(b'[{"name": "a", "stationcount": 1}]')
        self.addCleanup(fake.close)
        self.assertEqual(directory.channels(Call(), "tags", mirrors=[dead_url(), fake.url]), [{"name": "a", "count": 1}])
        with self.assertRaises(Failure):
            self.ask(b'{"a": 1}', "tags")


class StationsIn(unittest.TestCase):
    def test_query_per_kind(self):
        # Bug caught: wrong filter parameter, missing exact flag, or a country name sent as a code (or vice versa).
        base = {"hidebroken": "true", "order": "clickcount", "reverse": "true", "limit": "20"}
        cases = [(("tag", "smooth jazz"), {"tag": "smooth jazz", "tagExact": "true"}),
                 (("country", "de"), {"countrycode": "DE"}),
                 (("country", "Germany"), {"country": "Germany", "countryExact": "true"}),
                 (("country", "D1"), {"country": "D1", "countryExact": "true"}),
                 (("language", "german"), {"language": "german", "languageExact": "true"})]
        for args, extra in cases:
            with self.subTest(args):
                fake = Fake()
                self.addCleanup(fake.close)
                got = directory.stations_in(Call(), *args, mirrors=[fake.url])
                self.assertEqual(len(fake.requests), 1)
                parts = urlsplit(fake.requests[0][0])
                self.assertEqual(parts.path, "/json/stations/search")
                self.assertEqual({k: v[0] for k, v in parse_qs(parts.query).items()}, {**base, **extra})
                self.assertEqual([s["name"] for s in got], ["Jazz FM", "Fallback"])

    def test_at_most_20_stations(self):
        # Bug caught: more than 20 stations are returned when the directory ignores the limit.
        body = json.dumps([{"name": f"s{i}", "url": "http://a/b"} for i in range(40)]).encode()
        fake = Fake(body)
        self.addCleanup(fake.close)
        self.assertEqual(len(directory.stations_in(Call(), "tag", "jazz", mirrors=[fake.url])), 20)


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
