"""`dock flow runs` and `dock flow rm`: list and delete kept flow runs. Runs are made through `flowruns.Runs`."""

import contextlib
import io
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from hostkit import flowruns
from src.commands import flow as cli_flow
from src.commands import flow_runs
from flowkit import make_store

TWO = """
[[steps]]
plugin = "dev.dock.dm"
command = "dm"
inputs = { url = "http://x" }

[[steps]]
plugin = "dev.dock.unzip"
command = "unzip"
inputs = { file = "{steps.1.files[0]}" }
"""
OLD = "20261101T090000Z-ffffffff"
GONE = "20261001T090000Z-eeeeeeee"
FAILED = "20261211T101500Z-3f9a1c2b"
INTERRUPTED = "20261210T220112Z-0a1b2c3d"
ASK_TERMINAL = "dock: flow: needs a terminal to ask on; rerun with --yes to approve"


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dock-runs-"))
        self.home = self.dir / "home"
        self.runs = flowruns.Runs(self.home)
        self.runs.root.mkdir(parents=True)
        self.held = []
        self.addCleanup(lambda: [lock.release() for lock in self.held])

    def make(self, name, status=None, done=0, label="two.flow.toml"):
        """A run folder with a record: `status` None leaves it as a run cut short (running, lock free)."""
        self.runs.work(name).mkdir(mode=0o700)
        self.runs.begin(
            name,
            label=label,
            kind="run",
            flow_text=TWO,
            params={},
            in_dir=None,
            out_dir=str(self.dir),
            in_source="current folder",
            out_source="current folder",
            start_dir=str(self.dir),
            keep=False,
        )
        for n in range(1, done + 1):
            self.runs.step_done(name, n, {"ok": True})
        if status:
            self.runs.finish(name, status, 2 if status == "failed" else None, "boom" if status else None)

    def hold(self, name):
        lock = self.runs.claim(name)
        assert lock is not None
        self.held.append(lock)

    def go(self, *args, interactive=True, answers=()):
        answers, asked = list(answers), []

        def ask(question):
            asked.append(question)
            a = answers.pop(0) if answers else None
            if isinstance(a, BaseException):
                raise a
            return a

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_flow.cmd_flow(make_store(self.home), list(args), interactive=interactive, ask=ask)
        return code, out.getvalue(), err.getvalue(), asked

    def left(self):
        return sorted(p.name for p in self.runs.root.iterdir())


class Runs(Base):
    def test_lists_failed_interrupted_and_bare_folder_newest_first(self):
        # AC11. Bug caught: wrong order, a missing status or step count, or a bare folder left out.
        self.make(FAILED, "failed", 1, "story.flow.toml topic=lighthouse")
        self.make(INTERRUPTED, None, 1, "do: a reel")
        (self.runs.root / OLD).mkdir()
        self.make(GONE, "failed", 1, "lost")
        self.runs.work(GONE).rmdir()
        code, out, _, _ = self.go("runs")
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual([ln.split()[0] for ln in lines], [FAILED, INTERRUPTED, OLD, GONE])
        gone = lines[3].split()
        self.assertEqual([*gone[1:5], gone[6]], ["failed", "(no", "folder)", "1/2", "lost"])
        self.assertRegex(gone[5], r"^\d+[smhd]$")
        steps_at = (
            len(FAILED) + 2 + len("failed (no folder)") + 2
        )  # the status column is as wide as its widest row
        for i in (0, 1, 3):
            self.assertEqual(lines[i][steps_at : steps_at + 3], "1/2")
        self.assertRegex(lines[0].split()[3], r"^\d+[smhd]$")
        self.assertEqual(lines[0].split()[1:3], ["failed", "1/2"])
        self.assertTrue(lines[0].endswith("story.flow.toml topic=lighthouse"))
        self.assertEqual(lines[1].split()[1:3], ["interrupted", "1/2"])
        self.assertTrue(lines[1].endswith("do: a reel"))
        self.assertEqual(lines[2].split(), [OLD, "no", "record", "-", lines[2].split()[4]])
        self.assertRegex(lines[2].split()[4], r"^\d+d$")

    def test_age_is_short_and_columns_follow_the_widest_row(self):
        # Bug caught: a negative or huge age breaking the layout; `10/16` or `100d` shifting the labels of other rows.
        now = 1_000_000_000.0
        for ago, want in (
            (5, "5s"), (125, "2m"), (7300, "2h"), (3 * 86400 + 5, "3d"), (-500, "0s"),
            (100 * 86400, "100d"), (5000 * 86400, "999d"), (1e12, "999d"),
        ):  # fmt: skip
            with self.subTest(ago=ago):
                got = flow_runs._age(now - ago, now)
                self.assertEqual(got, want)
                self.assertLessEqual(len(got), 4)
        rows = [
            flowruns.Listed(FAILED, "failed", 10, 16, time.time() - 100 * 86400, "a", True),
            flowruns.Listed(OLD, "done", 2, 2, time.time() - 5, "b", True),
        ]
        with mock.patch.object(flowruns.Runs, "list", lambda self: rows):
            _, out, _, _ = self.go("runs")
        first, second = out.splitlines()
        self.assertEqual(len(first), len(second))  # one-letter labels in the same column
        self.assertEqual(first.split()[2:4], ["10/16", "100d"])
        self.assertEqual(second.split()[2:4], ["2/2", "5s"])

    def test_empty_list(self):
        # Bug caught: printing nothing, or a header, when there are no runs.
        code, out, _, _ = self.go("runs")
        self.assertEqual((code, out), (0, "no flow runs\n"))

    def test_label_escape_sequence_not_printed_raw(self):
        # AC14. Bug caught: a record label with an ESC reaching the terminal unfiltered.
        self.make(FAILED, "failed", 0, "x\x1b[31mred\x07")
        _, out, _, _ = self.go("runs")
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        self.assertIn("red", out)

    def test_unreadable_record_is_listed_as_unreadable(self):
        # Bug caught: a corrupt record crashing the listing or being called "no record".
        self.make(FAILED, "failed", 1)
        self.runs.record_path(FAILED).write_text("{not json", encoding="utf-8")
        code, out, _, _ = self.go("runs")
        self.assertEqual(code, 0)
        self.assertEqual(out.split()[:2], [FAILED, "unreadable"])

    def test_usage_errors(self):
        # Bug caught: extra or conflicting arguments accepted (rm --all with a name would delete too much).
        self.make(FAILED, "failed")
        for args in (["runs", "x"], ["rm"], ["rm", FAILED, "--all"], ["rm", "--bogus"], ["rm", FAILED, OLD]):
            with self.subTest(args=args):
                code, out, err, _ = self.go(*args)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("usage:", err)
                self.assertTrue(self.runs.work(FAILED).exists())


class Remove(Base):
    def test_rm_one_removes_folder_record_and_lock(self):
        # AC12. Bug caught: a leftover record or lock, or no progress line before the deletion.
        self.make(FAILED, "failed", 1)
        self.make(INTERRUPTED, "failed")
        code, out, err, _ = self.go("rm", FAILED)
        self.assertEqual(code, 0)
        self.assertEqual(err, f"deleting {FAILED}...\n")
        self.assertEqual(out, f"deleted {FAILED}\n")
        self.assertEqual(self.left(), [INTERRUPTED, f"{INTERRUPTED}.run.json"])

    def test_rm_all_yes_keeps_a_held_run_and_counts(self):
        # AC12. Bug caught: --all removing a run another dock process still holds, or a wrong count.
        self.make(FAILED, "failed", 1)
        self.make(INTERRUPTED, None, 1)
        (self.runs.root / OLD).mkdir()
        self.hold(FAILED)
        code, out, err, asked = self.go("rm", "--all", "--yes")
        self.assertEqual((code, asked), (0, []))
        self.assertEqual(out.splitlines()[-1], "deleted 2 runs")
        self.assertIn(f"deleting {INTERRUPTED}...", err)
        self.assertTrue(self.runs.work(FAILED).is_dir())
        self.assertFalse(self.runs.work(INTERRUPTED).exists())
        self.assertFalse((self.runs.root / OLD).exists())

    def test_rm_all_asks_declines_and_needs_a_terminal(self):
        # AC12. Bug caught: --all deleting without approval, on `n`, with no terminal, or after Ctrl-C.
        self.make(FAILED, "failed", 1)
        self.make(INTERRUPTED, "failed")
        before = self.left()
        cases = [
            ("n", dict(answers=["n"]), 1, None),
            ("no terminal", dict(interactive=False), 1, ASK_TERMINAL),
            ("ctrl-c", dict(answers=[KeyboardInterrupt()]), 130, None),
            ("end of input", dict(answers=[None]), 1, None),
        ]
        for label, kwargs, want, message in cases:
            with self.subTest(label):
                code, out, err, asked = self.go("rm", "--all", **kwargs)
                self.assertEqual((code, out), (want, ""))
                if message:
                    self.assertIn(message, err)
                    self.assertEqual(asked, [])
                else:
                    self.assertEqual(asked, ["Delete 2 runs (2 failed)? [y/N] "])
                self.assertEqual(self.left(), before)
        code, out, _, _ = self.go("rm", "--all", answers=["y"])
        self.assertEqual((code, out.splitlines()[-1]), (0, "deleted 2 runs"))
        self.assertEqual(self.left(), [])
        with self.subTest("-y and the counts by status"):
            self.make(FAILED, "failed", 1)
            self.make(INTERRUPTED, None, 1)
            (self.runs.root / OLD).mkdir()
            _, _, _, asked = self.go("rm", "--all", answers=["n"])
            self.assertEqual(asked, ["Delete 3 runs (1 failed, 1 interrupted, 1 no record)? [y/N] "])
            code, out, _, asked = self.go("rm", "--all", "-y")
            self.assertEqual((code, asked, out.splitlines()[-1]), (0, [], "deleted 3 runs"))
            self.assertEqual(self.left(), [])

    def test_bad_names_are_refused_and_nothing_is_touched(self):
        # AC14. Bug caught: a name that escapes <home>/flows reaching rmtree.
        victim = self.dir / "x"
        victim.mkdir()
        (victim / "keep").write_text("1", encoding="utf-8")
        self.make(FAILED, "failed")
        before = self.left()
        for name in ("../x", str(victim), "a", f"{FAILED}\n"):
            with self.subTest(name=name):
                code, out, err, _ = self.go("rm", name)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("not a flow run name", err)
                self.assertTrue((victim / "keep").exists())
                self.assertEqual(self.left(), before)

    def test_symlinked_run_is_refused_and_target_survives(self):
        # AC14. Bug caught: rm following a symlinked work folder into its target.
        target = self.dir / "target"
        target.mkdir()
        (target / "precious").write_text("1", encoding="utf-8")
        self.make(FAILED, "failed")
        self.runs.work(FAILED).rmdir()
        os.symlink(target, self.runs.work(FAILED))
        code, _, err, _ = self.go("rm", FAILED)
        self.assertEqual(code, 1)
        self.assertIn(f"dock: flow: {FAILED}: work folder is a symlink", err)
        self.assertTrue((target / "precious").exists())
        self.assertTrue(self.runs.work(FAILED).is_symlink())

    def test_held_run_is_refused(self):
        # AC12. Bug caught: deleting a run that is still running.
        self.make(FAILED, None, 1)
        self.hold(FAILED)
        code, out, err, _ = self.go("rm", FAILED)
        self.assertEqual((code, out), (1, ""))
        self.assertIn(f"dock: flow: {FAILED}: is running", err)
        self.assertTrue(self.runs.work(FAILED).is_dir())
        # with only a running run, --all has nothing to delete and does not ask
        code, out, _, asked = self.go("rm", "--all")
        self.assertEqual((code, out, asked), (0, "no flow runs to delete\n", []))

    def test_error_text_is_sanitized_and_a_failure_in_all_sets_exit_1(self):
        # Bug caught: control characters from a RunError reaching the terminal; a failed delete hidden by exit 0.
        self.make(FAILED, "failed")
        self.make(INTERRUPTED, "failed")
        real = flowruns.Runs.remove

        def remove(runs, name):
            if name == FAILED:
                raise flowruns.RunError("bad \x1b[31mred; delete it by hand: rm -rf '/a'")
            real(runs, name)

        with mock.patch.object(flowruns.Runs, "remove", remove):
            code, out, err, _ = self.go("rm", "--all", "--yes")
        self.assertEqual(code, 1)
        self.assertNotIn("\x1b", err)
        self.assertIn(f"dock: flow: {FAILED}: bad", err)
        self.assertIn("rm -rf '/a'", err)
        self.assertEqual(out.splitlines()[-1], "deleted 1 run")
        self.assertFalse(self.runs.work(INTERRUPTED).exists())
        with self.subTest("every delete fails: no 'deleted 0 runs'"):
            self.make(INTERRUPTED, "failed")
            with mock.patch.object(flowruns.Runs, "remove", side_effect=flowruns.RunError("nope")):
                code, out, err, _ = self.go("rm", "--all", "--yes")
            self.assertEqual((code, out), (1, ""))
            self.assertIn(f"dock: flow: {INTERRUPTED}: nope", err)

    def test_ctrl_c_during_a_delete_stops_names_the_run_and_exits_130(self):
        # Bug caught: Ctrl-C in the middle of a delete escaping as a traceback or silently, with no word on what is left.
        names = [FAILED, INTERRUPTED, OLD]
        for n in names:
            self.make(n, "failed")
        real = flowruns.Runs.remove
        calls = []

        def remove(runs, name):
            calls.append(name)
            if len(calls) == 2:
                raise KeyboardInterrupt
            real(runs, name)

        with mock.patch.object(flowruns.Runs, "remove", remove):
            code, out, err, _ = self.go("rm", "--all", "--yes")
            self.assertEqual((code, out), (130, ""))
            self.assertIn(
                f"interrupted; deleted 1 of 3; {calls[1]} may be partly deleted: run dock flow rm {calls[1]} to finish\n",
                err,
            )
            self.assertEqual(len(calls), 2)  # the third is not touched
        with mock.patch.object(
            flowruns, "_rmtree", side_effect=KeyboardInterrupt
        ):  # inside remove, lock held
            code, out, err, _ = self.go("rm", OLD)
        self.assertEqual((code, out), (130, ""))
        self.assertIn(
            f"interrupted; deleted 0 of 1; {OLD} may be partly deleted: run dock flow rm {OLD} to finish", err
        )
        lock = self.runs.claim(OLD)  # the interrupt did not leave the run locked
        self.assertIsNotNone(lock)
        lock.release()


if __name__ == "__main__":
    unittest.main()
