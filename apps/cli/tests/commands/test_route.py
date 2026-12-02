"""Keyword routing: which plugin command an unknown request means. Plugin folders in a temp catalog, no Docker."""

import sys
import time
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import catalogkit as tc
from src.commands import route

RADIO = (("radio", "Play an internet radio station", ["radio", "stream", "music", "listen", "play"]),)


class Route(tc.TmpCase):
    def plugin(self, name, pid, commands=RADIO, parent=None, extra=""):
        root = tc.make_plugin(parent or self.cat, name, pid, commands=commands)
        if extra:
            with open(root / "plugin.toml", "a") as f:
                f.write(extra)
        return root

    def go(self, *words):
        self.catalog_config(self.cat)
        return route.route(self.store(), list(words))

    def test_one_keyword_match_runs_installs_or_falls_back(self):
        radio = self.plugin("radio", "dev.dock.radio")
        with self.subTest("catalog only: install, args as typed"):
            r = self.go("play", "music")
            self.assertIsInstance(r, route.Install)
            self.assertEqual((r.match.plugin, r.command, r.args), ("dev.dock.radio", "radio", ["play", "music"]))
            self.assertEqual(route.describe(r), "→ radio play music (dev.dock.radio 0.1.0, not installed)")
        with self.subTest("installed (also in the catalog): run, listed once"):
            self.store().install(radio)
            r = self.go("play", "jazz")
            self.assertIsInstance(r, route.Run)
            self.assertEqual((r.command, r.args, route.describe(r)), ("radio", ["play", "jazz"], "→ radio play jazz"))
        with self.subTest("no command has every word: the first word as a keyword"):
            self.assertIsInstance(self.go("play", "zzzz", "qqq"), route.Run)
            self.assertIsInstance(self.go("pla", "zzzz"), route.Fallback)  # a part of a keyword is not a keyword
        with self.subTest("two commands match: candidates"):
            self.plugin("web", "dev.dock.web", commands=(("web", "Play web pages", ["play"]),))
            r = self.go("play")
            self.assertIsInstance(r, route.Fallback)
            self.assertEqual(sorted(m.name for m in r.candidates), ["radio", "web"])
        with self.subTest("one plugin id in two catalog folders is ambiguous"):
            self.plugin("copy", "dev.dock.other", commands=(("other", "Other thing", ["xyzzy"]),))
            self.plugin("copy", "dev.dock.other", commands=(("other", "Other thing", ["xyzzy"]),), parent=self.tmp / "c2")
            self.catalog_config(self.cat, self.tmp / "c2")
            r = route.route(self.store(), ["xyzzy"])
            self.assertIsInstance(r, route.Fallback)
            self.assertEqual(len(r.candidates), 2)
        with self.subTest("arguments the command refuses: a fallback, not a run"):
            self.plugin("strict", "dev.dock.strict", commands=(("strict", "Takes nothing", ["frobnicate"]),),
                        extra='inputs = [{ name = "n", type = "int", required = true }]\n')
            r = self.go("frobnicate")
            self.assertIsInstance(r, route.Fallback)
            self.assertEqual([m.name for m in r.candidates], ["strict"])

    def test_planner_ready_candidate_lines_and_speed(self):
        store = self.store()
        self.assertFalse(route.planner_ready(store))
        for name, pid in (("brain", "dev.dock.brain"), ("llm", "dev.dock.llm")):
            store.install(self.plugin(name, pid, commands=((name, "x", []),), parent=self.tmp / "own"))
            self.assertEqual(route.planner_ready(store), name == "llm")
        with self.subTest("a hostile summary is sanitized in candidate lines and describe"):
            self.plugin("evil", "dev.dock.evil", commands=(("evil", "bad\\u001b[2Jtext", ["evilword"]),))
            r = self.go("evilword")
            self.assertNotIn("\x1b", route.describe(r) + "".join(route.candidate_lines([r.match])))
            self.assertIn("not installed: dock plugin install dev.dock.evil", route.candidate_lines([r.match])[0])
            self.assertEqual(len(route.candidate_lines([r.match] * 9)), 5)
        with self.subTest("50 catalog plugins route within 200 ms"):
            for i in range(50):
                self.plugin(f"p{i}", f"dev.dock.p{i}", commands=((f"cmd{i}", "Synthetic", [f"kw{i}"]),))
            self.catalog_config(self.cat)
            start = time.monotonic()
            r = route.route(store, ["kw7"])
            self.assertLess(time.monotonic() - start, 0.2)
            self.assertEqual(r.command, "cmd7")
        with self.subTest("an unknown line loads the catalog once, and is quick"):
            for i in range(3):
                store.install(self.plugin(f"i{i}", f"dev.dock.i{i}", commands=((f"icmd{i}", "Installed", [f"ikw{i}"]),),
                                          parent=self.tmp / "own"))
            with mock.patch.object(route.catalog, "load", wraps=route.catalog.load) as load:
                start = time.monotonic()
                r = route.route(store, ["zzzz", "nomatch"])
                lines = route.candidate_lines(r.candidates)
                self.assertLess(time.monotonic() - start, 0.2)
            self.assertEqual((load.call_count, lines), (1, []))
            self.assertIsInstance(r, route.Fallback)
