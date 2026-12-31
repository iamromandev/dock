"""What the list screen of the cross app needs: rows beside the printed text, and actions that name their item."""

import json
import os
import re
import subprocess
import sys
import threading
import time
import tomllib

from test_directory import ABSENT_UUID, OTHER_UUID, UUID, Fake, dead_url
from test_radio import FALLBACK, FAV, JAZZ, MAIN, PLUGIN, Base, Player

SMOOTH = {"name": "Smooth Jazz Lounge", "url": "http://smooth/stream", "country": "France", "tags": "smooth",
          "bitrate": 192}
ENTRY = dict(SMOOTH, stationuuid=UUID)
NEWS = {"name": "News", "url": "http://news", "stationuuid": OTHER_UUID, "bitrate": 0}
APP = tomllib.loads((PLUGIN / "plugin.toml").read_text(encoding="utf-8"))["app"]
TABS = {tab["title"]: tab for tab in APP["tabs"]}


def filled(run, values, drop=False):
    """The inputs the app sends for a run of [app]: each {name} replaced once; a search drops the empty ones."""
    inputs = {k: re.sub(r"\{([^{}]+)\}", lambda m: values[m[1]], v) if isinstance(v, str) else v for k, v in run.items()}
    return {k: v for k, v in inputs.items() if not (drop and v == "")}


class Held(Player):
    """A player that does not answer a request for the favorites until the test lets it."""

    def __init__(self, **kw):
        self.asked_for_favorites, self.release = threading.Event(), threading.Event()
        super().__init__(**kw)

    def route(self, method, path, body):
        if (method, path) == ("GET", "/favorites"):
            self.asked_for_favorites.set()
            self.release.wait(60)
        return super().route(method, path, body)


class App(Base):
    def rows(self):
        """The rows of the last run, by table id; their columns must be those that [app] declares."""
        tables = tomllib.loads((PLUGIN / "plugin.toml").read_text(encoding="utf-8"))["app"]["tables"]
        sent = [m["params"] for m in self.sent if m.get("method") == "rows"]
        self.columns = {p["id"]: p["columns"] for p in sent}
        for params in sent:
            self.assertEqual(params["columns"], tables[params["id"]])
        return {p["id"]: p["rows"] for p in sent}


class Rows(App):
    def test_a_search_sends_its_stations_and_the_player_gets_no_id(self):
        # Bug caught: no id to click on, an empty result keeps the old rows, or the player gets a new field.
        player, directory = self.player(), self.directory(json.dumps([ENTRY, NEWS]).encode())
        self.ok({"action": "search", "target": "jazz"}, player=player, directory=directory)
        self.assertEqual(self.rows(), {"stations": [[UUID, "Smooth Jazz Lounge", "France · smooth · 192 kbps"],
                                                    [OTHER_UUID, "News", ""]]})
        self.assertNotIn("id", player.last[0])
        self.ok({"action": "play", "target": "news"}, player=player, directory=directory)
        self.assertNotIn("id", player.calls("POST", "/play")[0]["station"])
        self.ok({"action": "channels", "target": "jazz"}, player=player, directory=self.directory(b"[]"))
        self.assertEqual(self.rows(), {"stations": []})

    def test_the_lists_of_genres_and_countries_are_sent_as_suggestions(self):
        # Bug caught: the filter boxes get nothing, or the names go to the wrong table.
        directory = self.directory(b'[{"name": "jazz", "stationcount": 1500}]')
        for target, table in (("genres", "genres"), ("countries", "countries")):
            self.ok({"action": "channels", "target": target}, directory=directory)
            self.assertEqual(self.rows(), {table: [["jazz"]]})
        self.ok({"action": "channels", "target": "languages"}, directory=directory)
        self.assertEqual(self.rows(), {})

    def test_what_is_playing_is_sent_after_play_stop_and_now(self):
        # Bug caught: the status bar keeps a station that was stopped, or stays empty after a click.
        player = self.player(last=[JAZZ])
        for inputs, rows in [({"action": "play", "target": "1"}, [["Jazz FM"]]), ({"action": "now"}, [["Jazz FM"]]),
                             ({"action": "stop"}, []), ({"action": "now"}, [])]:
            self.ok(inputs, player=player)
            self.assertEqual(self.rows(), {"now": rows}, inputs)

    def test_saving_and_removing_a_favorite_send_the_favorites(self):
        # Bug caught: the Favorites tab stays stale after Save or Remove (AC25), or a station is saved with its id.
        player, directory = self.player(), self.directory(json.dumps([ENTRY]).encode())
        add = {"action": "fav", "target": "add", "name": "Smooth Jazz Lounge", "station": UUID}
        self.ok(add, player=player, directory=directory)
        saved = [["Smooth Jazz Lounge", "Smooth Jazz Lounge — France — smooth — 192 kbps"]]
        self.assertEqual(self.rows(), {"favorites": saved})
        self.assertEqual(player.favorites, [{"name": "Smooth Jazz Lounge", "station": SMOOTH}])
        self.ok({"action": "fav", "target": "list"}, player=player)
        self.assertEqual(self.rows(), {"favorites": saved})
        self.assertIn("favorite exists", self.fails(add, player=player, directory=directory))
        self.ok({"action": "fav", "target": "remove", "name": "Smooth Jazz Lounge"}, player=player)
        self.assertEqual(self.rows(), {"favorites": []})

    def test_a_saved_favorite_stays_saved_when_the_list_cannot_be_read_again(self):
        # Bug caught: the second request turns a good save or remove into a failed run.
        player = self.player(last=[JAZZ], errors={("GET", "/favorites"): (500, {"error": "x"})})
        self.assertEqual(self.ok({"action": "fav", "target": "add", "name": "1", "extra": "a"}, player=player),
                         "Saved favorite a")
        self.assertEqual(self.ok({"action": "fav", "target": "remove", "name": "a"}, player=player), "Removed favorite a")


class Identities(App):
    def test_a_station_is_played_and_saved_by_its_id_whatever_the_last_list_is(self):
        # Bug caught: the row's position in a list that another client replaced is played or saved (AC17).
        player, directory = self.player(last=[JAZZ, FALLBACK]), self.directory(json.dumps([ENTRY]).encode())
        text = self.ok({"action": "play", "station": UUID}, player=player, directory=directory)
        self.assertEqual(text, "Playing: Smooth Jazz Lounge")
        self.assertEqual(player.calls("POST", "/play"), [{"station": SMOOTH}])
        self.assertEqual(self.rows(), {"now": [["Smooth Jazz Lounge"]]})
        self.ok({"action": "fav", "target": "add", "name": "mine", "station": UUID}, player=player, directory=directory)
        self.assertEqual(player.favorites, [{"name": "mine", "station": SMOOTH}])

    def test_a_station_that_is_gone_fails_and_nothing_else_is_played(self):
        # Bug caught: a missing id falls back to a search or to another station.
        player, directory = self.player(last=[JAZZ]), self.directory(json.dumps([ENTRY]).encode())
        for inputs in ({"action": "play", "station": ABSENT_UUID},
                       {"action": "fav", "target": "add", "name": "x", "station": ABSENT_UUID}):
            self.assertIn("no longer in the directory", self.fails(inputs, player=player, directory=directory))
        self.assertEqual((player.calls("POST", "/play"), player.favorites), ([], []))

    def test_a_favorite_is_played_by_exactly_its_name(self):
        # Bug caught: a favorite "2" is taken as list number 2, or a removed one is searched in the directory (AC18).
        fav = {"name": "2", "station": FAV}
        player, directory = self.player(last=[JAZZ, JAZZ], favorites=[fav]), self.directory()
        self.ok({"action": "play", "target": "2", "favorite": True}, player=player, directory=directory)
        self.assertEqual(player.calls("POST", "/play"), [{"station": FAV}])
        player.favorites.clear()
        text = self.fails({"action": "play", "target": "2", "favorite": True}, player=player, directory=directory)
        self.assertIn("no favorite named 2", text)
        self.assertEqual((len(player.calls("POST", "/play")), directory.requests), (1, []))

    def test_an_id_or_a_favorite_that_does_not_fit_is_refused_before_any_request(self):
        # Bug caught: a made-up id reaches a URL, or a second way of naming the station is silently ignored.
        player, directory = self.player(last=[JAZZ]), Fake()
        self.addCleanup(directory.close)
        for inputs in ({"action": "play", "station": "../x"}, {"action": "play", "station": ""},
                       {"action": "play", "station": UUID, "target": "1"}, {"action": "stop", "station": UUID},
                       {"action": "fav", "target": "list", "station": UUID},
                       {"action": "fav", "target": "add", "name": "1", "extra": "x", "station": UUID},
                       {"action": "fav", "target": "add", "station": UUID},
                       {"action": "play", "favorite": True}, {"action": "now", "favorite": True},
                       {"action": "play", "target": "a", "favorite": True, "station": UUID},
                       {"action": "play", "target": "a", "favorite": "yes"}, {"action": "play", "station": 5}):
            with self.subTest(inputs):
                answer, _ = self.invoke(inputs, player=player, directory=directory)
                self.assertEqual(answer.get("error", {}).get("code"), -32602, answer)
        self.assertEqual((player.requests, directory.requests), ([], []))

    def test_a_favorite_whose_name_cleaning_would_change_is_the_one_played(self):
        # Bug caught: the name is cleaned first and another favorite, the one with the cleaned name, plays. The player
        # server cleans a name it saves, but serves what its file holds.
        player = self.player(favorites=[{"name": "Jazz FM", "station": JAZZ}, {"name": "Jazz  FM", "station": FAV}])
        self.ok({"action": "play", "target": "Jazz  FM", "favorite": True}, player=player)
        self.assertEqual(player.calls("POST", "/play"), [{"station": FAV}])


class Screen(App):
    """The runs that [app] declares, filled from rows the command sent, as the app does."""

    def act(self, run, player, directory=None, values=None, drop=False):
        self.ok(filled(run, values or {}, drop), player=player, directory=directory)
        return self.rows()

    def row(self, table, rows, n=0):
        return dict(zip(self.columns[table], rows[table][n], strict=True))

    def test_the_search_and_the_suggestions_of_the_filters_run(self):
        # Bug caught: a filter fills another input, or its suggestions come from a table or column that is not sent.
        player = self.player()
        for name, spec in APP["filters"].items():
            suggest = spec["suggest"]
            directory = self.directory(b'[{"name": "smooth jazz", "stationcount": 3}]')
            rows = self.act(suggest["run"], player, directory)
            self.assertEqual(self.row(suggest["table"], rows)[suggest["column"]], "smooth jazz", name)
        directory = self.directory(json.dumps([ENTRY]).encode())
        values = {"text": "", "country": "France", "genre": "smooth jazz"}
        rows = self.act(APP["search"]["run"], player, directory, values, drop=True)
        self.assertEqual(self.row("stations", rows)["Id"], UUID)
        self.assertIn("country=France&tag=smooth+jazz", directory.requests[0][0])
        self.assertNotIn("name=", directory.requests[0][0])

    def test_a_click_on_a_station_and_save_act_on_that_station(self):
        # Bug caught: the click names the station by its text or place, and another one is played or saved.
        player, directory = self.player(), self.directory(json.dumps([NEWS, ENTRY]).encode())
        rows = self.act(APP["search"]["run"], player, directory, {"text": "jazz", "country": "", "genre": ""}, drop=True)
        row = self.row("stations", rows, 1)
        self.ok({"action": "search", "target": "rock"}, player=player, directory=self.directory())
        self.act(TABS["Stations"]["click"]["run"], player, directory, row)
        self.assertEqual(player.calls("POST", "/play"), [{"station": SMOOTH}])
        (save,) = TABS["Stations"]["buttons"]
        self.act(save["run"], player, directory, row)
        self.assertEqual(player.favorites, [{"name": "Smooth Jazz Lounge", "station": SMOOTH}])

    def test_the_favorites_tab_loads_and_its_click_and_remove_act_on_the_favorite(self):
        # Bug caught: the tab stays empty, or a favorite "2" is played as number 2 of the last list.
        player = self.player(last=[JAZZ, JAZZ], favorites=[{"name": "2", "station": FAV}])
        tab = TABS["Favorites"]
        rows = self.act(tab["open_run"], player)
        row = self.row("favorites", rows)
        self.assertEqual(row, {"Name": "2", "Station": "Fallback"})
        self.act(tab["click"]["run"], player, self.directory(), row)
        self.assertEqual(player.calls("POST", "/play"), [{"station": FAV}])
        (remove,) = tab["buttons"]
        self.assertEqual(self.act(remove["run"], player, values=row), {"favorites": []})
        self.assertEqual(player.favorites, [])

    def test_the_start_run_and_stop_give_what_is_playing(self):
        # Bug caught: the status bar gets nothing at first, or its button does not stop.
        player = self.player(playing=JAZZ)
        self.assertEqual(self.act(APP["start"], player), {APP["status"]["table"]: [["Jazz FM"]]})
        self.assertEqual(self.act(APP["status"]["button"]["run"], player), {"now": []})
        self.assertIsNone(player.playing)


class AfterTheWork(App):
    """The favorites are read again once a save or a remove is done."""

    RUNS = [({"action": "fav", "target": "add", "name": "1", "extra": "a"}, "Saved favorite a"),
            ({"action": "fav", "target": "remove", "name": "x"}, "Removed favorite x")]

    def held(self):
        player = Held(last=[JAZZ], favorites=[{"name": "x", "station": JAZZ}])
        self.addCleanup(player.close)
        self.addCleanup(player.release.set)
        return player

    def test_a_player_that_hangs_on_that_read_does_not_hide_the_work_for_long(self):
        # Bug caught: the message comes only after the 30 seconds of an ordinary request, or the run fails.
        started = time.monotonic()
        self.assertEqual(self.ok(self.RUNS[0][0], player=self.held()), self.RUNS[0][1])
        self.assertLess(time.monotonic() - started, 20)

    def test_a_cancel_during_that_read_keeps_the_message_and_the_success(self):
        # Bug caught: the work is done, and the run ends as cancelled without saying so.
        for inputs, message in self.RUNS:
            with self.subTest(message):
                player = self.held()
                env = {**os.environ, "DOCK_RADIO_URL": player.url, "DOCK_RADIO_DIRECTORY": dead_url()}
                p = subprocess.Popen([sys.executable, str(MAIN)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True, env=env)
                self.addCleanup(p.kill)
                assert p.stdin and p.stdout
                for msg in ({"id": 1, "method": "initialize", "params": {}},
                            {"id": 2, "method": "invoke", "params": {"command": "radio", "inputs": inputs}}):
                    p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
                p.stdin.flush()
                self.assertTrue(player.asked_for_favorites.wait(10))
                p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "cancel", "params": {}}) + "\n")
                p.stdin.close()
                sent = [json.loads(line) for line in p.stdout]
                p.wait(10)
                p.stdout.close()
                self.assertIn(message, [m["params"]["message"] for m in sent if m.get("method") == "log"])
                self.assertEqual(sent[-1].get("result"), {"exit_code": 0, "outputs": {}}, sent[-1])
