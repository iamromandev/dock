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


def catalog_match(store, word):
    return route.catalog.search(store, [word])[0]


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

    def test_one_installed_keyword_match_runs_else_falls_back_and_never_installs(self):
        radio = self.plugin("radio", "dev.dock.radio")
        with self.subTest("catalog only: a fallback with an install hint, no candidates"):
            r = self.go("play", "music")
            self.assertIsInstance(r, route.Fallback)
            self.assertEqual(r.candidates, [])
            self.assertEqual(r.hint, "play music needs dev.dock.radio; install it with: dock plugin install dev.dock.radio")
        with self.subTest("installed (also in the catalog): run, listed once"):
            self.store().install(radio)
            r = self.go("play", "jazz")
            self.assertIsInstance(r, route.Run)
            self.assertEqual((r.command, r.args, route.describe(r)), ("radio", ["play", "jazz"], "→ radio play jazz"))
        with self.subTest("no command has every word: the first word as a keyword"):
            self.assertIsInstance(self.go("play", "zzzz", "qqq"), route.Run)
            self.assertIsInstance(self.go("pla", "zzzz"), route.Fallback)  # a part of a keyword is not a keyword
        with self.subTest("two installed commands match: candidates"):
            self.store().install(self.plugin("web", "dev.dock.web", commands=(("web", "Play web pages", ["play"]),)))
            r = self.go("play")
            self.assertIsInstance(r, route.Fallback)
            self.assertEqual(sorted(m.name for m in r.candidates), ["radio", "web"])
        with self.subTest("one plugin id in two catalog folders: nothing installed, no candidates"):
            self.plugin("copy", "dev.dock.other", commands=(("other", "Other thing", ["xyzzy"]),))
            self.plugin("copy", "dev.dock.other", commands=(("other", "Other thing", ["xyzzy"]),), parent=self.tmp / "c2")
            self.catalog_config(self.cat, self.tmp / "c2")
            r = route.route(self.store(), ["xyzzy"])
            self.assertIsInstance(r, route.Fallback)
            self.assertEqual(r.candidates, [])
        with self.subTest("arguments the command refuses: a fallback, not a run"):
            self.store().install(self.plugin(
                "strict", "dev.dock.strict", commands=(("strict", "Takes nothing", ["frobnicate"]),),
                extra='inputs = [{ name = "n", type = "int", required = true }]\n'))
            r = self.go("frobnicate")
            self.assertIsInstance(r, route.Fallback)
            self.assertEqual([m.name for m in r.candidates], ["strict"])
        with self.subTest("catalog-only match from the first word alone: the hint names just that word"):
            self.plugin("tv", "dev.dock.tv", commands=(("tv", "Watch tv", ["telly"]),))
            r = self.go("telly", "zzzz", "qqq")
            self.assertEqual(r.hint, "telly needs dev.dock.tv; install it with: dock plugin install dev.dock.tv")
            self.assertEqual(self.go("telly").hint, r.hint)
        with self.subTest("a malformed catalog config skips the catalog with a warning: route and search still work"):
            import io
            from contextlib import redirect_stderr, redirect_stdout

            from src import main

            self.store().install(self.plugin("tune2", "dev.dock.tune2", commands=(("tune2", "Tune it", ["tunekw"]),)))
            for bad in ('paths = ["x"]\n', "[catalogs]\npaths = []\n"):
                (self.store().home / "config.toml").write_text(bad)
                err, out = io.StringIO(), io.StringIO()
                with redirect_stderr(err):
                    r = route.route(self.store(), ["tunekw"])
                self.assertIsInstance(r, route.Run)
                with redirect_stderr(err), redirect_stdout(out):
                    self.assertEqual(main.cmd_search(self.store(), ["tunekw"]), 0)
                self.assertIn("tune2", out.getvalue())
                self.assertIn("dock: catalog skipped:", err.getvalue())
        with self.subTest("dock search lists installed commands only, and the newer catalog copy"):
            import io
            from contextlib import redirect_stderr, redirect_stdout

            from src import main

            self.plugin("tune", "dev.dock.tune", commands=(("tune", "Tune a guitar", ["tuner"]),))
            self.catalog_config(self.cat)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(main.cmd_search(self.store(), ["tuner"]), 1)
            self.assertEqual((out.getvalue(), err.getvalue()), ("", "dock: no commands match 'tuner'\n"))
            self.plugin("radio", "dev.dock.radio", parent=self.tmp / "c3").joinpath("plugin.toml").write_text(
                (self.cat / "radio" / "plugin.toml").read_text().replace("0.1.0", "0.2.0"))
            self.catalog_config(self.cat, self.tmp / "c3")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(main.cmd_search(self.store(), ["radio"]), 0)
            self.assertIn("installed (catalog has 0.2.0)", out.getvalue())
            self.assertNotIn("not installed", out.getvalue())

    def test_planner_ready_candidate_lines_and_speed(self):
        store = self.store()
        self.assertFalse(route.planner_ready(store))
        for name, pid in (("brain", "dev.dock.brain"), ("llm", "dev.dock.llm")):
            store.install(self.plugin(name, pid, commands=((name, "x", []),), parent=self.tmp / "own"))
            self.assertEqual(route.planner_ready(store), name == "llm")
        with self.subTest("a hostile summary is sanitized in candidate lines"):
            self.plugin("evil", "dev.dock.evil", commands=(("evil", "bad\\u001b[2Jtext", ["evilword"]),))
            r = self.go("evilword")
            self.assertIsInstance(r, route.Fallback)
            store.install(self.tmp / "cat" / "evil")
            match = [catalog_match(store, "evilword")]
            self.assertNotIn("\x1b", "".join(route.candidate_lines(match)))
            self.assertIn("installed", route.candidate_lines(match)[0])
            self.assertEqual(len(route.candidate_lines(match * 9)), 5)
        with self.subTest("50 catalog plugins route within 200 ms"):
            for i in range(50):
                self.plugin(f"p{i}", f"dev.dock.p{i}", commands=((f"cmd{i}", "Synthetic", [f"kw{i}"]),))
            self.catalog_config(self.cat)
            store.install(self.plugin("p7", "dev.dock.p7", commands=(("cmd7", "Synthetic", ["kw7"]),), parent=self.tmp / "own"))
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
