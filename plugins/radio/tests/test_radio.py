"""The radio plugin driven over its stdio protocol, against a local stand-in player server and station directory."""

import json
import os
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from test_directory import Fake as Directory
from test_directory import dead_url

PLUGIN = Path(__file__).resolve().parent.parent
MAIN = PLUGIN / "src" / "main.py"

JAZZ = {"name": "Jazz FM", "url": "http://resolved/stream", "country": "The UK", "tags": "jazz,soul", "bitrate": 128}
FALLBACK = {"name": "Fallback", "url": "https://only.url/x", "country": "", "tags": "", "bitrate": 0}
FAV = {"name": "Fallback", "url": "http://fav/stream", "country": "", "tags": "", "bitrate": 0}


class Player:
    """A stand-in for the radio server with its real semantics. `errors` maps (method, path) to (status, json)."""

    def __init__(self, last=None, favorites=None, errors=None, playing=None, title=None):
        self.last = last or []
        self.favorites = favorites or []  # [{"name", "station"}]
        self.errors = errors or {}
        self.playing = playing
        self.title = title
        self.requests: list[tuple[str, str, object]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def reply(self, status, obj):
                data = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

            def handle_any(self):
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if size else None
                outer.requests.append((self.command, self.path, body))
                forced = outer.errors.get((self.command, self.path))
                if forced:
                    return self.reply(*forced)
                status, obj = outer.route(self.command, self.path, body)
                self.reply(status, obj)

            do_GET = do_POST = do_PUT = do_DELETE = handle_any

            def log_message(self, format, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def route(self, method, path, body):
        if (method, path) == ("PUT", "/last"):
            self.last = body["stations"]
            return 200, {"stored": len(self.last)}
        if (method, path) == ("GET", "/last"):
            return 200, {"stations": self.last}
        if (method, path) == ("GET", "/favorites"):
            return 200, {"favorites": self.favorites}
        if (method, path) == ("POST", "/favorites"):
            if any(f["name"] == body["name"] for f in self.favorites):
                return 409, {"error": "favorite exists"}
            self.favorites.append(body)
            return 200, {"saved": body}
        if (method, path) == ("DELETE", "/favorites"):
            kept = [f for f in self.favorites if f["name"] != body["name"]]
            if len(kept) == len(self.favorites):
                return 404, {"error": "no such favorite"}
            self.favorites[:] = kept
            return 200, {"removed": body["name"]}
        if (method, path) == ("POST", "/play"):
            self.playing = body["station"]
            return 200, {"playing": self.playing}
        if (method, path) == ("POST", "/stop"):
            was, self.playing = self.playing is not None, None
            return 200, {"stopped": was}
        if (method, path) == ("GET", "/now"):
            return 200, {"station": self.playing, "title": self.title}
        return 404, {"error": "not found"}

    def calls(self, method, path):
        return [b for m, p, b in self.requests if (m, p) == (method, path)]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Base(unittest.TestCase):
    def player(self, **kw):
        p = Player(**kw)
        self.addCleanup(p.close)
        return p

    def directory(self, body=None):
        d = Directory(body)
        self.addCleanup(d.close)
        return d

    def invoke(self, inputs, player=None, directory=None):
        env = {**os.environ, "DOCK_RADIO_URL": player.url if player else dead_url(),
               "DOCK_RADIO_DIRECTORY": directory.url if directory else dead_url()}
        p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=env)
        assert p.stdin is not None and p.stdout is not None
        for msg in ({"id": 1, "method": "initialize", "params": {}},
                    {"id": 2, "method": "invoke", "params": {"command": "radio", "args": [], "cwd": "/tmp", "inputs": inputs}},
                    {"id": 3, "method": "shutdown", "params": {}}):
            p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
        p.stdin.flush()
        lines = []
        for line in p.stdout:  # stdin stays open until the shutdown is answered: closing it mid-invoke is a cancel
            lines.append(line)
            if line.startswith("{") and json.loads(line).get("id") == 3:
                break
        rest, _ = p.communicate(timeout=60)
        msgs = [json.loads(x) for x in "".join(lines).splitlines() + rest.splitlines() if x.startswith("{")]
        self.sent = msgs
        answer = next(m for m in msgs if m.get("id") == 2)
        notes = [m["params"] for m in msgs if m.get("method") == "log"]
        return answer, notes

    def ok(self, inputs, **kw):
        """Runs an invoke that must succeed; returns what it printed."""
        answer, notes = self.invoke(inputs, **kw)
        self.assertEqual(answer.get("result", {}).get("exit_code"), 0, (answer, notes))
        return "\n".join(n["message"] for n in notes if n["level"] == "info")

    def fails(self, inputs, **kw):
        """Runs an invoke that must fail with exit code 1; returns the error message."""
        answer, notes = self.invoke(inputs, **kw)
        self.assertEqual(answer.get("result", {}).get("exit_code"), 1, (answer, notes))
        text = "\n".join(n["message"] for n in notes if n["level"] == "error")
        self.assertTrue(text)
        return text


class Search(Base):
    def test_search_prints_the_list_and_stores_it_as_last(self):
        # Bug caught: the list is not stored for `play <n>`, or the query words never reach the directory.
        player, directory = self.player(), self.directory()
        text = self.ok({"action": "search", "target": "jazz", "name": "fm"}, player=player, directory=directory)
        self.assertEqual(text, "1. Jazz FM — The UK — jazz,soul — 128 kbps\n2. Fallback")
        self.assertEqual(player.last, [JAZZ, FALLBACK])
        self.assertIn("name=jazz+fm", directory.requests[0][0])

    def test_search_with_only_a_country_or_a_tag_works_and_with_nothing_is_refused(self):
        # Bug caught: a filter-only search is refused, or an empty search floods the directory.
        directory = self.directory()
        self.ok({"action": "search", "country": "GB"}, player=self.player(), directory=directory)
        self.ok({"action": "search", "tag": "jazz"}, player=self.player(), directory=directory)
        n = len(directory.requests)
        answer, _ = self.invoke({"action": "search"}, directory=directory)
        self.assertEqual(answer["error"]["code"], -32602)
        self.assertEqual(len(directory.requests), n)

    def test_search_with_the_server_down_still_prints_the_list_with_a_note(self):
        # Bug caught: a down player server loses the search results.
        text = self.ok({"action": "search", "target": "jazz"}, directory=self.directory())
        self.assertIn("1. Jazz FM", text)
        self.assertIn("start the radio server to play by number", text)

    def test_search_that_finds_nothing_says_so(self):
        # Bug caught: an empty result prints nothing at all.
        text = self.ok({"action": "search", "target": "zzz"}, player=self.player(), directory=self.directory(b"[]"))
        self.assertEqual(text, "No stations found")

    def test_search_with_the_directory_down_fails_clearly(self):
        # Bug caught: a dead directory leaks a traceback or an empty success.
        self.assertIn("station directory", self.fails({"action": "search", "target": "jazz"}, player=self.player()))


class Channels(Base):
    def test_channels_lists_then_stations_are_playable_by_number(self):
        # Bug caught: the station list is not stored for `play <n>`, or the wrong kind/value reaches the directory.
        player, directory = self.player(), self.directory()
        text = self.ok({"action": "channels", "target": "jazz"}, player=player, directory=directory)
        self.assertEqual(text, "1. Jazz FM — The UK — jazz,soul — 128 kbps\n2. Fallback")
        self.assertIn("tag=jazz", directory.requests[0][0])
        self.assertIn("tagExact=true", directory.requests[0][0])
        self.assertEqual(self.ok({"action": "play", "target": "2"}, player=player), "Playing: Fallback")
        self.assertEqual(player.calls("POST", "/play"), [{"station": FALLBACK}])

    def test_channels_list_empty_and_down_notes(self):
        # Bug caught: a list prints raw JSON, an empty station list is stored, or a down server loses the list.
        listing = self.directory(b'[{"name": "jazz", "stationcount": 1500}]')
        self.assertEqual(self.ok({"action": "channels"}, directory=listing), "1. jazz (1,500)")
        self.assertIn("/json/tags?", listing.requests[0][0])
        player = self.player()
        text = self.ok({"action": "channels", "target": "x"}, player=player, directory=self.directory(b"[]"))
        self.assertEqual(text, "No stations found")
        self.assertEqual(player.calls("PUT", "/last"), [])
        text = self.ok({"action": "channels", "target": "x"}, directory=self.directory())
        self.assertIn("start the radio server to play by number", text)


class Play(Base):
    def test_play_by_number_uses_the_last_search(self):
        # Bug caught: numbers are 0-based, or the wrong list entry is played.
        player = self.player(last=[JAZZ, FALLBACK])
        self.assertEqual(self.ok({"action": "play", "target": "2"}, player=player), "Playing: Fallback")
        self.assertEqual(player.calls("POST", "/play"), [{"station": FALLBACK}])

    def test_a_number_outside_the_last_list_is_searched_as_a_name(self):
        # Bug caught: a digit-only station name is refused as a bad number instead of being searched.
        player, directory = self.player(last=[JAZZ, FALLBACK]), self.directory()
        self.assertEqual(self.ok({"action": "play", "target": "3"}, player=player, directory=directory), "Playing: Jazz FM")
        self.assertIn("name=3", directory.requests[0][0])
        none = self.player()
        self.assertEqual(self.ok({"action": "play", "target": "1"}, player=none, directory=directory), "Playing: Jazz FM")
        self.assertIn("name=1", directory.requests[1][0])

    def test_a_digit_name_that_is_a_favorite_wins_when_it_is_not_a_list_number(self):
        # Bug caught: `play 1984` is taken as list number 1984 although it is a favorite.
        fav = {"name": "1984", "station": FAV}
        player = self.player(last=[JAZZ, FALLBACK, JAZZ], favorites=[fav])
        self.assertEqual(self.ok({"action": "play", "target": "1984"}, player=player), "Playing: Fallback")
        self.assertEqual(player.calls("POST", "/play"), [{"station": FAV}])
        self.ok({"action": "play", "target": "2"}, player=player)
        self.assertEqual(player.calls("POST", "/play")[1], {"station": FALLBACK})

    def test_a_favorite_wins_over_a_directory_search(self):
        # Bug caught: a favorite's name is searched in the directory instead of used directly.
        player = self.player(favorites=[{"name": "Fallback", "station": FAV}])
        directory = self.directory()
        self.assertEqual(self.ok({"action": "play", "target": "Fallback"}, player=player, directory=directory),
                         "Playing: Fallback")
        self.assertEqual(player.calls("POST", "/play"), [{"station": FAV}])
        self.assertEqual(directory.requests, [])

    def test_play_by_name_plays_the_top_directory_result(self):
        # Bug caught: the wrong result is played, or the name is not searched.
        player, directory = self.player(), self.directory()
        self.assertEqual(self.ok({"action": "play", "target": "jazz"}, player=player, directory=directory),
                         "Playing: Jazz FM")
        self.assertEqual(player.calls("POST", "/play"), [{"station": JAZZ}])
        self.assertIn("name=jazz", directory.requests[0][0])

    def test_play_with_no_match_names_what_was_asked(self):
        # Bug caught: no match plays something arbitrary or fails without naming the query.
        player = self.player()
        text = self.fails({"action": "play", "target": "nothing"}, player=player, directory=self.directory(b"[]"))
        self.assertIn("no station named nothing", text)
        self.assertEqual(player.calls("POST", "/play"), [])

    def test_stop_and_now(self):
        # Bug caught: stop does not distinguish idle from playing, or now ignores the title.
        player = self.player(playing=JAZZ, title="A Song")
        self.assertEqual(self.ok({"action": "now"}, player=player), "Playing: Jazz FM — A Song")
        self.assertEqual(self.ok({"action": "stop"}, player=player), "Stopped")
        self.assertEqual(self.ok({"action": "stop"}, player=player), "Nothing is playing")
        self.assertEqual(self.ok({"action": "now"}, player=player), "Nothing is playing")


class Failed(Base):
    def test_a_failed_store_of_the_list_still_prints_the_list(self):
        # Bug caught: a 503 or 500 on PUT /last throws the search results away.
        for status in (503, 500):
            with self.subTest(status):
                player = self.player(errors={("PUT", "/last"): (status, {"error": "no"})})
                text = self.ok({"action": "search", "target": "jazz"}, player=player, directory=self.directory())
                self.assertIn("1. Jazz FM", text)
                self.assertIn("could not save the list on the radio server", text)
                self.assertNotIn("start the radio server", text)


class Favorites(Base):
    def test_add_list_and_remove(self):
        # Bug caught: add saves the wrong station, list loses the name, or remove leaves the favorite.
        player = self.player(last=[JAZZ, FALLBACK])
        self.ok({"action": "fav", "target": "add", "name": "2", "extra": "my fallback"}, player=player)
        self.assertEqual(player.favorites, [{"name": "my fallback", "station": FALLBACK}])
        self.assertEqual(self.ok({"action": "fav", "target": "list"}, player=player), "my fallback: Fallback")
        self.ok({"action": "fav", "target": "remove", "name": "my fallback"}, player=player)
        self.assertEqual(player.favorites, [])
        self.assertEqual(self.ok({"action": "fav", "target": "list"}, player=player), "No favorites yet")

    def test_add_with_a_taken_name_a_bad_number_or_a_missing_name(self):
        # Bug caught: a duplicate silently overwrites, or a bad number saves a wrong station.
        player = self.player(last=[JAZZ], favorites=[{"name": "x", "station": JAZZ}])
        self.assertIn("favorite exists", self.fails({"action": "fav", "target": "add", "name": "1", "extra": "x"}, player=player))
        self.assertIn("between 1 and 1", self.fails({"action": "fav", "target": "add", "name": "5", "extra": "y"}, player=player))
        answer, _ = self.invoke({"action": "fav", "target": "add", "name": "1"}, player=player)
        self.assertEqual(answer["error"]["code"], -32602)
        self.assertEqual(len(player.favorites), 1)

    def test_favorite_text_is_cleaned_in_the_list_and_the_echo(self):
        # Bug caught: escapes in a favorite's name or station reach the terminal.
        dirty = dict(JAZZ, name="Evil\x1b[31m FM")
        player = self.player(last=[dirty], favorites=[{"name": "nm", "station": dirty}])
        shown = self.ok({"action": "fav", "target": "list"}, player=player)
        shown += self.ok({"action": "fav", "target": "add", "name": "1", "extra": "a\x1b[31mb"}, player=player)
        shown += self.ok({"action": "fav", "target": "remove", "name": "n\x1b[2Jm"}, player=player)
        self.assertNotIn("\x1b", shown)
        self.assertIn("Saved favorite ab", shown)
        self.assertIn("Removed favorite nm", shown)

    def test_a_favorite_with_a_non_object_station_is_a_broken_answer(self):
        # Bug caught: a malformed favorites file crashes the plugin.
        player = self.player(favorites=[{"name": "x", "station": "oops"}])
        self.assertIn("broken answer", self.fails({"action": "fav", "target": "list"}, player=player))

    def test_remove_of_an_unknown_favorite_fails(self):
        # Bug caught: a 404 is shown as success.
        self.assertIn("no such favorite", self.fails({"action": "fav", "target": "remove", "name": "zz"}, player=self.player()))


class Failures(Base):
    def test_a_bad_action_or_sub_action_lists_the_valid_ones(self):
        # Bug caught: a typo is silently ignored, or fails without telling what is valid.
        for inputs in ({"action": "dance"}, {"action": "fav", "target": "nope"}, {"action": "play"}, {"action": "now", "target": "x"}):
            with self.subTest(inputs):
                answer, _ = self.invoke(inputs, player=self.player())
                self.assertEqual(answer["error"]["code"], -32602)
        answer, _ = self.invoke({"action": "dance"})
        for word in ("search", "play", "stop", "now", "fav"):
            self.assertIn(word, answer["error"]["message"])

    def test_a_wrong_typed_input_is_refused(self):
        # Bug caught: a number in a string input crashes the command instead of a clean refusal.
        answer, _ = self.invoke({"action": "search", "country": 5})
        self.assertEqual(answer["error"]["code"], -32602)

    def test_server_down_names_the_variable_and_the_start_command(self):
        # Bug caught: a down server gives a bare connection error the user cannot act on.
        text = self.fails({"action": "stop"})
        self.assertIn("DOCK_RADIO_URL", text)
        self.assertIn("uv run --project plugins/radio/server python plugins/radio/server/src/serve.py", text)

    def test_server_errors_map_to_messages(self):
        # Bug caught: a server status is shown raw, or the server's reason is lost.
        for status, reason, expect in [(400, "bad url", "bad url"), (404, "gone", "gone"), (500, "ffplay not found", "ffplay not found"),
                                       (502, "stream could not be opened", "stream could not be opened"), (503, "busy", "busy"),
                                       (418, "tea", "HTTP 418"),
                                       (403, "host", "host.docker.internal"), (413, "big", "request too large"),
                                       (415, "type", "refused the request format")]:
            with self.subTest(status):
                player = self.player(playing=JAZZ, errors={("GET", "/now"): (status, {"error": reason})})
                self.assertIn(expect, self.fails({"action": "now"}, player=player))

    def test_a_cancel_during_a_slow_directory_search_returns_promptly(self):
        # Bug caught: a cancel waits for the directory's reply.
        directory = Directory(delay=5)
        self.addCleanup(directory.close)
        env = {**os.environ, "DOCK_RADIO_URL": dead_url(), "DOCK_RADIO_DIRECTORY": directory.url}
        p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=env)
        stdin = p.stdin
        assert stdin is not None

        def send(msg):
            stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
            stdin.flush()

        send({"id": 1, "method": "initialize", "params": {}})
        send({"id": 2, "method": "invoke", "params": {"command": "radio", "args": [], "cwd": "/tmp",
                                                       "inputs": {"action": "search", "target": "jazz"}}})
        for _ in range(200):
            if directory.requests:
                break
            time.sleep(0.05)
        started = time.monotonic()
        send({"method": "cancel", "params": {}})
        send({"id": 3, "method": "shutdown", "params": {}})
        out, _ = p.communicate(timeout=30)
        self.assertLess(time.monotonic() - started, 3)
        msgs = [json.loads(x) for x in out.splitlines() if x.startswith("{")]
        answer = next(m for m in msgs if m.get("id") == 2)
        self.assertEqual(answer["error"]["code"], -32800)

    def test_a_broken_server_answer_fails_without_a_traceback(self):
        # Bug caught: a reply of the wrong shape raises inside the plugin.
        for obj in ({"stations": "x"}, {"stations": ["x"]}):
            with self.subTest(obj):
                player = self.player(errors={("GET", "/last"): (200, obj)})
                self.assertIn("broken answer", self.fails({"action": "play", "target": "1"}, player=player))

    def test_nothing_escapes_clean(self):
        # Bug caught: escape codes from a directory, a server error or a stream title reach the terminal.
        dirty = {"name": "Evil\x1b[31m\x1b]0;pwn\x07 FM", "url": "http://x/s", "tags": "a\x1b[2Jb"}
        directory = self.directory(json.dumps([dirty]).encode())
        answer, notes = self.invoke({"action": "search", "target": "evil"}, player=self.player(), directory=directory)
        player = self.player(playing=dirty, title="T\x1b[1mitle",
                             errors={("POST", "/stop"): (500, {"error": "boom\x1b[31m red"})})
        a2, n2 = self.invoke({"action": "now"}, player=player)
        a3, n3 = self.invoke({"action": "stop"}, player=player)
        shown = "".join(n["message"] for n in notes + n2 + n3)
        self.assertNotIn("\x1b", shown)
        self.assertNotIn("\x07", shown)
        self.assertIn("Evil FM", shown)
        self.assertIn("Title", shown)
        self.assertIn("boom red", shown)
        self.assertNotIn("pwn", shown)
