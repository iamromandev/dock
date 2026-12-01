"""text/clean.py is a copy of the server's text.py; text/show.py formats what the user sees."""

import unittest
from pathlib import Path

from text import show

PLUGIN = Path(__file__).resolve().parent.parent


class Copy(unittest.TestCase):
    def test_clean_is_a_byte_copy_of_the_servers_text_module(self):
        # Bug caught: the two sanitisers drift apart, so the plugin lets through what the server would strip.
        server = (PLUGIN / "server" / "src" / "text.py").read_bytes()
        self.assertEqual((PLUGIN / "src" / "text" / "clean.py").read_bytes(), server)


class Show(unittest.TestCase):
    def test_stations_are_numbered_and_omit_empty_fields(self):
        # Bug caught: empty fields leave stray dashes, or the numbering does not start at 1.
        out = show.stations([
            {"name": "Jazz FM", "url": "http://a", "country": "UK", "tags": "jazz,soul", "bitrate": 128},
            {"name": "Bare", "url": "http://b", "country": "", "tags": "", "bitrate": 0},
        ])
        self.assertEqual(out, "1. Jazz FM — UK — jazz,soul — 128 kbps\n2. Bare")

    def test_station_text_is_cleaned(self):
        # Bug caught: an escape sequence in a station name reaches the terminal.
        out = show.stations([{"name": "A\x1b[31mB\x1b]0;x\x07", "url": "http://a", "country": "", "tags": "", "bitrate": 0}])
        self.assertEqual(out, "1. AB")

    def test_now_cases(self):
        # Bug caught: a missing title prints "None", or an idle server prints a station.
        st = {"name": "Jazz FM", "url": "http://a", "country": "", "tags": "", "bitrate": 0}
        self.assertEqual(show.now({"station": st, "title": "Song"}), "Playing: Jazz FM — Song")
        self.assertEqual(show.now({"station": st, "title": None}), "Playing: Jazz FM")
        self.assertEqual(show.now({"station": None, "title": None}), "Nothing is playing")
        self.assertEqual(show.now({}), "Nothing is playing")

    def test_favorites(self):
        # Bug caught: favorites show without their saved name, or an empty list prints nothing.
        st = {"name": "Jazz FM", "url": "http://a", "country": "UK", "tags": "", "bitrate": 0}
        self.assertEqual(show.favorites([{"name": "jazz", "station": st}]), "jazz: Jazz FM — UK")
        self.assertEqual(show.favorites([]), "No favorites yet")

    def test_a_station_that_is_not_an_object_does_not_crash(self):
        # Bug caught: a favorite whose station is a string raises inside the plugin.
        self.assertEqual(show.favorites([{"name": "x", "station": "oops"}]), "x: ")
