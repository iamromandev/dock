"""`dock flow run` / `dock do` records and `dock flow resume`. A fake store and runner: no Docker."""

import contextlib
import fcntl
import io
import json
import os
import shutil
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from hostkit import catalog, flow, flowruns, templates
from hostkit.inputs import InputSpec
from hostkit.manifest import Command, ManifestError
from src.commands import flow as cli_flow
from src.commands import flow_runs
from src.config import paths
from flowkit import Recorder, make_store, manifest

THREE = """
[[steps]]
plugin = "dev.dock.dm"
command = "dm"
inputs = { url = "http://x", dir = "{work}" }

[[steps]]
plugin = "dev.dock.dm"
command = "dm"
inputs = { url = "{steps.1.files[0]}", dir = "{work}" }

[[steps]]
plugin = "dev.dock.unzip"
command = "unzip"
inputs = { file = "{steps.2.files[0]}", count = 2 }
"""

PLAN3 = {
    "params": {},
    "steps": [
        {"plugin": "dev.dock.dm", "command": "dm", "inputs": {"url": "http://x", "dir": "{work}"}},
        {"plugin": "dev.dock.dm", "command": "dm", "inputs": {"url": "{steps.1.files[0]}", "dir": "{work}"}},
        {"plugin": "dev.dock.unzip", "command": "unzip", "inputs": {"file": "{steps.2.files[0]}"}},
    ],
}
HINT = "resume with: dock flow resume"  # what is never printed for a run without a record


def hint(name):
    return f"{HINT} {name}"


ASK = "Resume this flow? [y/N] "
FAIL = {"exit_code": 1}


class Killed(BaseException):
    """A process that dies mid-run: nothing in dock catches it."""


class Scripted(Recorder):
    """A Recorder whose answers may be functions of the step's inputs (to write real files)."""

    def __call__(self, plugin_id, command, inputs):
        if self.answers and callable(self.answers[0]):
            self.answers[0] = self.answers[0](inputs)
        return super().__call__(plugin_id, command, inputs)


def writes(n, name=None):
    """A dm step that writes a file into {work} and names it in its outputs."""

    def answer(inputs):
        path = Path(inputs["dir"]) / (name or f"s{n}.txt")
        path.write_text(f"step {n}", encoding="utf-8")
        return {"exit_code": 0, "outputs": {"files": [str(path)]}}

    return answer


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dock-resume-"))
        self.home = self.dir / "home"
        self.out = self.dir / "out"
        self.out.mkdir()
        self.file = self.dir / "three.flow.toml"
        self.file.write_text(THREE, encoding="utf-8")
        before = os.getcwd()
        os.chdir(self.out)
        self.addCleanup(os.chdir, before)
        ticks = iter(range(1, 1000))  # names rise in the order the runs are made, even within one second
        for patcher in (
            mock.patch.object(flowruns.secrets, "token_hex", lambda n=4: f"{next(ticks):08x}"),
            mock.patch.object(templates, "builtin_dir", return_value=None),
            mock.patch.object(catalog, "load", return_value=[]),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.runs = flowruns.Runs(self.home)

    def store(self):
        store = make_store(self.home)
        plan = Command(
            "plan", "", [InputSpec("prompt", "string", True), InputSpec("catalog", "string", True)]
        )
        store.by_id["dev.dock.brain"] = manifest("dev.dock.brain", [plan], ["llm"])
        return store

    def go(self, args, runner=None, answers=(), interactive=True, store=None, do=False):
        answers, asked = list(answers), []

        def ask(question):
            asked.append(question)
            a = answers.pop(0) if answers else None
            if isinstance(a, BaseException):
                raise a
            return a() if callable(a) else a

        self.runner = runner or Scripted()
        out, err = io.StringIO(), io.StringIO()
        command = cli_flow.cmd_do if do else cli_flow.cmd_flow
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = command(
                store or self.store(),
                args,
                runner=self.runner,
                interactive=interactive,
                ask=ask,
                cwd=self.dir,
            )
        return code, out.getvalue(), err.getvalue(), asked

    def names(self):
        flows = self.home / "flows"
        return (
            sorted(p.name for p in flows.iterdir() if flowruns.NAME.fullmatch(p.name) and p.is_dir())
            if flows.exists()
            else []
        )

    def entries(self):
        flows = self.home / "flows"
        return sorted(p.name for p in flows.iterdir()) if flows.exists() else []

    def last(self):
        return self.names()[-1]

    def fail3(self, *answers, extra=()):
        runner = Scripted(*(answers or (writes(1), writes(2), FAIL)))
        code, _, err, _ = self.go(["run", str(self.file), "--yes", *extra], runner)
        return code, err

    def work(self, name=None):
        return self.home / "flows" / (name or self.last())

    def assertFree(self, name):
        lock = self.runs.claim(name)
        self.assertIsNotNone(lock, f"the lock of {name} is still held")
        lock.release()

    def tamper(self, name, **fields):
        path = self.runs.record_path(name)
        raw = json.loads(path.read_text(encoding="utf-8"))
        raw.update(fields)
        path.write_text(json.dumps(raw), encoding="utf-8")


class Recorded(Base):
    def test_a_failed_run_leaves_a_record_beside_its_folder_and_prints_the_hint_after_kept(self):
        # catches: a step not recorded, the record inside the mounted folder, the hint missing or before `kept`
        code, err = self.fail3()
        name = self.last()
        lines = err.splitlines()
        i = lines.index(f"kept {self.work()}")
        self.assertEqual((code, lines[i + 1]), (1, hint(name)))
        rec = self.runs.load(name)
        self.assertEqual((rec.status, rec.failed_step, rec.kind, rec.keep), ("failed", 3, "run", False))
        self.assertIn(f"flow failed at step 3: {rec.reason}", err)
        self.assertEqual(
            [s.outputs for s in rec.steps],
            [{"files": [str(self.work() / "s1.txt")]}, {"files": [str(self.work() / "s2.txt")]}],
        )
        self.assertTrue(all(s.reusable for s in rec.steps))
        self.assertEqual(rec.label, self.file.name)  # not the path
        self.assertEqual(self.runs.record_path(name).parent, self.home / "flows")
        self.assertEqual(self.runs.record_path(name).stat().st_mode & 0o777, 0o600)
        # catches: param values (secrets) kept in the label
        secret = self.dir / "secret.flow.toml"
        secret.write_text(
            '[params.token]\ntype = "string"\nrequired = true\n\n[[steps]]\nplugin = "dev.dock.dm"\n'
            'command = "dm"\ninputs = { url = "{params.token}" }\n',
            encoding="utf-8",
        )
        self.go(["run", str(secret), "--yes", "token=abc123"], Scripted(FAIL))
        rec = self.runs.load(self.last())
        self.assertEqual(rec.label, f"{secret.name} token=…")
        self.assertNotIn("abc123", rec.label)

    def test_a_successful_run_leaves_nothing_and_keep_leaves_a_done_record(self):
        # catches: a record or lock file left after success, --keep not marking the run done, a hint on success
        code, _, err, _ = self.go(["run", str(self.file), "--yes"], Scripted(writes(1), writes(2)))
        self.assertEqual((code, self.entries()), (0, []))
        self.assertNotIn(HINT, err)
        code, _, err, _ = self.go(["run", str(self.file), "--yes", "--keep"], Scripted(writes(1), writes(2)))
        rec = self.runs.load(self.last())
        self.assertEqual((code, rec.status, len(rec.steps), rec.keep), (0, "done", 3, True))
        self.assertIn(f"kept {self.work()}", err)
        self.assertNotIn(HINT, err)

    def test_an_interrupted_run_is_recorded_as_interrupted_with_the_hint(self):
        # catches: an interrupt left as failed, or no hint after either interrupted path
        with self.subTest("a step that exits 130"):
            code, err = self.fail3(writes(1), {"exit_code": 130})
            lines = err.splitlines()
            self.assertEqual(code, 130)
            self.assertEqual(lines[lines.index(f"kept {self.work()}") + 1], hint(self.last()))
            self.assertEqual(self.runs.load(self.last()).status, "interrupted")
        with self.subTest("Ctrl-C outside the steps"):
            with mock.patch.object(cli_flow, "_open", side_effect=KeyboardInterrupt):
                code, _, err, _ = self.go(["run", str(self.file), "--yes"])
            lines = err.splitlines()
            self.assertEqual(code, 130)
            self.assertEqual(lines[lines.index(f"work folder kept: {self.work()}") + 1], hint(self.last()))
            self.assertEqual(self.runs.load(self.last()).status, "interrupted")

    def test_a_run_that_cannot_be_recorded_still_runs_and_says_so(self):
        # catches: a record failure stopping the run, a traceback, or a hint for a run that has no record
        with self.subTest("begin fails"):
            with mock.patch.object(flowruns.Runs, "begin", side_effect=OSError("disk full")):
                code, err = self.fail3()
            self.assertEqual((code, self.runner.calls[2][0]), (1, "dev.dock.unzip"))
            self.assertIn("dock: flow: cannot record the run; it cannot be resumed: disk full", err)
            self.assertNotIn(HINT, err)
        with self.subTest("a step cannot be recorded"):
            with mock.patch.object(flowruns.Runs, "step_done", side_effect=flowruns.RunError("boom")):
                code, err = self.fail3(writes(1), writes(2), {"exit_code": 0})
            self.assertEqual((code, len(self.runner.calls)), (0, 3))
            self.assertEqual(err.count("warning: step 1 was not recorded: boom"), 1)
        with self.subTest("the outcome cannot be recorded"):
            with mock.patch.object(flowruns.Runs, "finish", side_effect=OSError("read-only")):
                code, err = self.fail3()
            self.assertEqual(code, 1)
            self.assertIn("read-only", err)
            self.assertIn(hint(self.last()), err.splitlines())

    def test_an_approved_do_that_fails_leaves_a_record_holding_the_planned_flow(self):
        # catches: `dock do` not recorded, the label, or the planned flow not stored for resume
        runner = Scripted({"exit_code": 0, "flow": PLAN3}, writes(1), FAIL)
        code, _, err, _ = self.go(["--yes", "make a thing"], runner, do=True)
        rec = self.runs.load(self.last())
        self.assertEqual(
            (code, rec.kind, rec.label, rec.status, rec.failed_step),
            (1, "do", "do: make a thing", "failed", 2),
        )
        self.assertEqual(flow.from_json(tomllib.loads(rec.flow)), flow.from_json(PLAN3))
        self.assertIn(hint(rec.name), err.splitlines())

    def test_a_do_that_ends_before_approval_leaves_nothing_under_flows(self):
        # catches: a record written before approval, or a lock file left by an early exit
        seen = []
        with self.subTest("declined"):
            runner = Scripted({"exit_code": 0, "flow": PLAN3})
            code, _, err, asked = self.go(
                ["make a thing"], runner, answers=[lambda: seen.append(self.entries()) or "n"], do=True
            )
            self.assertEqual((code, asked, self.entries()), (1, ["Run this flow? [y/N/s] "], []))
            self.assertEqual(len(runner.calls), 1)
            self.assertEqual([e for e in seen[0] if e.endswith(".run.json")], [])  # no record at the question
        with self.subTest("the brain fails"):
            code, _, err, _ = self.go(["make a thing"], Scripted(FAIL), do=True)
            self.assertEqual((code, self.entries()), (1, []))
        with self.subTest("the catalog cannot be written"):
            with mock.patch.object(cli_flow, "write_catalog", side_effect=OSError("disk full")):
                code, _, err, _ = self.go(["make a thing"], Scripted(), do=True)
            self.assertEqual((code, self.entries()), (1, []))
            self.assertIn("disk full", err)
        with self.subTest("a plugin of the plan is not installed"):
            store = self.store()
            del store.by_id["dev.dock.unzip"]
            code, _, err, _ = self.go(
                ["--yes", "make a thing"], Scripted({"exit_code": 0, "flow": PLAN3}), store=store, do=True
            )
            self.assertEqual((code, self.entries()), (1, []))


class Resume(Base):
    def resume(self, *args, answers=(), runner=None, **kw):
        return self.go(["resume", *args], runner or Scripted(), answers, **kw)

    def test_resume_runs_only_the_broken_step_with_the_recorded_outputs_and_cleans_up(self):
        # catches (AC1): finished steps run again, step 3 not fed step 2's recorded output, the folder or record left
        self.fail3()
        work = self.work()
        code, _, err, _ = self.resume("--yes", runner=Scripted({"exit_code": 0}))
        self.assertEqual((code, [c[:2] for c in self.runner.calls]), (0, [("dev.dock.unzip", "unzip")]))
        self.assertEqual(self.runner.calls[0][2]["file"], str(work / "s2.txt"))
        self.assertIn("[1/3] reused  dev.dock.dm dm", err)
        self.assertIn("[3/3] run     dev.dock.unzip unzip", err)
        self.assertEqual(self.entries(), [])

    def test_a_missing_or_changed_output_makes_resume_start_there_and_name_the_file(self):
        # catches (AC2): a deleted or resized output still reused
        for how in ("deleted", "rewritten"):
            with self.subTest(how):
                self.fail3()
                target = self.work() / "s1.txt"
                if how == "deleted":
                    target.unlink()
                else:
                    target.write_text("another size entirely", encoding="utf-8")
                code, _, err, _ = self.resume(
                    "--yes", runner=Scripted(writes(1), writes(2), {"exit_code": 0})
                )
                self.assertEqual((code, len(self.runner.calls)), (0, 3))
                self.assertIn(
                    f"step 1: {target} " + ("is missing" if how == "deleted" else "has changed"), err
                )
                self.assertIn("running again from step 1", err)
        with self.subTest("--from names the step actually chosen"):
            self.fail3()
            (self.work() / "s2.txt").unlink()
            code, _, err, _ = self.resume("--yes", "--from", "1", runner=Scripted(writes(1), writes(2), FAIL))
            self.assertIn("step 2: ", err)
            self.assertIn("running again from step 1", err)
            self.assertNotIn("running again from step 2", err)

    def test_a_run_killed_after_step_two_resumes_at_step_three(self):
        # catches (AC3): a record still saying running treated as unfinished-and-locked, or restarted from step 1
        with self.assertRaises(Killed):
            self.go(["run", str(self.file), "--yes"], Scripted(writes(1), writes(2), Killed()))
        self.assertEqual(self.runs.load(self.last()).status, "running")
        code, _, err, _ = self.resume("--yes")
        self.assertEqual((code, [c[1] for c in self.runner.calls]), (0, ["unzip"]))
        self.assertIn("(interrupted at step 3)", err)

    def test_without_a_name_the_newest_failed_or_interrupted_run_is_resumed(self):
        # catches (AC4): the oldest picked, a finished kept run picked, no clear message when there is none
        code, _, err, _ = self.resume("--yes")
        self.assertEqual((code, self.runner.calls), (1, []))
        self.assertIn("dock: flow: no flow run to resume", err)
        self.fail3()
        self.fail3(writes(1), writes(2), {"exit_code": 130})
        newer = self.last()
        self.go(["run", str(self.file), "--yes", "--keep"], Scripted(writes(1), writes(2)))  # done, newest
        code, _, err, _ = self.resume("--yes", runner=Scripted({"exit_code": 0}))
        self.assertEqual(code, 0)
        self.assertIn(f"resuming {newer} (interrupted at step 3)", err)
        self.assertEqual(len(self.names()), 2)  # the older failed run and the kept one are still there

    def test_from_restarts_earlier_and_refuses_a_step_past_the_resume_point(self):
        # catches (AC5): --from ignored, an out-of-range value accepted, --from=N form
        self.fail3()
        for args, runner, ran in (
            (["--from", "2"], Scripted(writes(2), FAIL), 2),
            (["--from=3"], Scripted(FAIL), 1),
        ):
            with self.subTest(args):
                code, _, err, _ = self.resume("--yes", *args, runner=runner)
                self.assertEqual((code, len(self.runner.calls)), (1, ran))
        elsewhere = self.dir / "elsewhere"
        elsewhere.mkdir()
        os.chdir(elsewhere)
        for bad in (["--from", "4"], ["--from", "0"], ["--from=x"], ["--from"]):
            with self.subTest(bad):
                code, _, err, _ = self.resume("--yes", *bad)
                self.assertEqual((code, self.runner.calls), (2, []))
                self.assertEqual(
                    os.path.realpath(os.getcwd()), os.path.realpath(elsewhere)
                )  # nothing entered
        code, _, err, _ = self.resume("--yes", "--from", "4")
        self.assertIn("--from must be between 1 and 3", err)

    def test_resume_shows_each_step_and_asks_first(self):
        # catches (AC6): running without the question, `n` still invoking steps, a prompt without a terminal
        self.fail3()
        before = self.runs.record_path(self.last()).read_bytes()
        code, _, err, asked = self.resume(answers=["n"])
        self.assertEqual((code, asked, self.runner.calls), (1, [ASK], []))
        for want in (
            "[1/3] reused  ",
            "[2/3] reused  ",
            "[3/3] run     ",
            "Permissions:",
            "flow not resumed",
        ):
            self.assertIn(want, err)
        code, _, err, asked = self.resume(interactive=False)
        self.assertEqual((code, asked, self.runner.calls), (1, [], []))
        self.assertIn("needs a terminal", err)
        code, _, err, _ = self.resume(answers=[KeyboardInterrupt()])
        self.assertEqual((code, self.runner.calls), (130, []))
        self.assertEqual(self.runs.record_path(self.last()).read_bytes(), before)  # nothing was written
        code, *_ = self.resume(answers=["y"], runner=Scripted({"exit_code": 0}))
        self.assertEqual((code, len(self.runner.calls)), (0, 1))

    def test_resume_refuses_a_plugin_that_is_gone_and_leaves_the_record_alone(self):
        # catches (AC7): a record rewritten, or steps started, before the plugin check
        self.fail3()
        before = self.runs.record_path(self.last()).read_bytes()
        store = self.store()
        del store.by_id["dev.dock.unzip"]
        code, _, err, _ = self.resume("--yes", store=store)
        self.assertEqual((code, self.runner.calls), (1, []))
        self.assertIn("dev.dock.unzip is not installed", err)
        self.assertEqual(self.runs.record_path(self.last()).read_bytes(), before)

    def test_a_resumed_run_that_fails_again_resumes_from_its_new_failure(self):
        # catches (AC8): the second resume restarting at the first failure, or a step finished by the first resume lost
        self.fail3(writes(1), FAIL)
        code, _, err, _ = self.resume("--yes", runner=Scripted(writes(2), FAIL))
        self.assertEqual(code, 1)
        self.assertIn(hint(self.last()), err.splitlines())
        rec = self.runs.load(self.last())
        self.assertEqual((rec.status, rec.failed_step, len(rec.steps)), ("failed", 3, 2))
        code, _, err, _ = self.resume("--yes", runner=Scripted({"exit_code": 0}))
        self.assertEqual((code, [c[1] for c in self.runner.calls]), (0, ["unzip"]))
        self.assertIn("(failed at step 3)", err)

    def test_a_do_run_resumes_without_asking_the_brain_again(self):
        # catches (AC9): the brain invoked on resume, or the planned flow not the one resumed
        runner = Scripted({"exit_code": 0, "flow": PLAN3}, writes(1), {"exit_code": 130})
        code, *_ = self.go(["--yes", "make a thing"], runner, do=True)
        self.assertEqual(code, 130)
        code, _, err, _ = self.resume("--yes", runner=Scripted(writes(2)))
        self.assertEqual(
            (code, [c[:2] for c in self.runner.calls]),
            (0, [("dev.dock.dm", "dm"), ("dev.dock.unzip", "unzip")]),
        )
        self.assertEqual(self.entries(), [])

    def test_resume_refuses_what_it_cannot_resume_with_a_reason(self):
        # catches (AC10, AC14): a bad name reaching the file system, a running, finished, record-less or
        # tampered run resumed, a traceback
        self.fail3()
        failed = self.last()
        self.go(["run", str(self.file), "--yes", "--keep"], Scripted(writes(1), writes(2)))
        done = self.last()
        bare = "20200101T000000Z-0000000a"
        (self.home / "flows" / bare).mkdir()
        gone = "20200101T000000Z-0000000b"
        shutil.copytree(self.work(failed), self.work(gone))
        self.runs.record_path(gone).write_bytes(
            self.runs.record_path(failed).read_bytes().replace(failed.encode(), gone.encode())
        )
        shutil.rmtree(self.work(gone))
        linked = "20200101T000000Z-0000000c"
        target = self.dir / "target"
        target.mkdir()
        (self.home / "flows" / linked).symlink_to(target)
        self.runs.record_path(linked).write_bytes(
            self.runs.record_path(failed).read_bytes().replace(failed.encode(), linked.encode())
        )
        junk = "20200101T000000Z-0000000d"
        (self.home / "flows" / junk).mkdir()
        self.runs.record_path(junk).write_text("{not json", encoding="utf-8")
        held = self.runs.claim(failed)
        assert held is not None
        starting = "20200101T000000Z-0000000e"  # a run that is still starting: only its held lock file exists
        starting_fd = os.open(self.runs.lock_path(starting), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(starting_fd, fcntl.LOCK_EX)
        self.addCleanup(os.close, starting_fd)
        cases = {
            "lock only": (starting, "still running"),
            "unknown": ("20200101T000000Z-00000099", "no such run"),
            "../x": ("../x", "not a flow run name"),
            "/tmp/x": ("/tmp/x", "not a flow run name"),
            "running": (failed, "still running"),
            "done": (done, "finished; nothing to resume"),
            "no record": (bare, "no record"),
            "folder gone": (gone, f"its work folder is gone; remove it with: dock flow rm {gone}"),
            "symlinked folder": (linked, "its work folder is not a plain folder"),
            "unreadable": (junk, "unreadable record"),
        }
        try:
            for label, (name, why) in cases.items():
                with self.subTest(label):
                    code, _, err, _ = self.resume("--yes", name)
                    self.assertEqual((code, self.runner.calls), (1, []))
                    self.assertIn(why, err)
                    self.assertNotIn("Traceback", err)
                    if name != failed and label not in ("unknown", "../x", "/tmp/x", "lock only"):
                        self.assertFree(name)  # a refusal never keeps the lock
        finally:
            held.release()
        self.assertEqual(list(target.iterdir()), [])
        with self.subTest("the record cannot be reopened"):
            with mock.patch.object(flowruns.Runs, "reopen", side_effect=flowruns.RunError("disk full")):
                code, _, err, _ = self.resume("--yes", failed)
            self.assertEqual((code, self.runner.calls), (1, []))
            self.assertIn("disk full", err)

    def test_a_record_with_control_characters_is_not_printed_raw(self):
        # catches (AC14): an output path with an escape sequence reaching the terminal through the reason line
        evil = "a\x1b[31mb.txt"
        self.fail3(writes(1, evil), writes(2), FAIL)
        (self.work() / evil).unlink()
        code, _, err, _ = self.resume("--yes", runner=Scripted(writes(1), writes(2), {"exit_code": 0}))
        self.assertEqual(code, 0)
        self.assertNotIn("\x1b", err)
        self.assertIn("running again from step 1", err)

    def test_bad_options_and_folder_flags_are_usage_errors(self):
        # catches: --in/--out accepted on resume, extra names or unknown options ignored
        self.fail3()
        name = self.last()
        store = self.store()
        store.dirs = paths.Dirs(Path("/i"), Path("/o"), "--in", "current folder")
        code, _, err, _ = self.resume("--yes", store=store)
        self.assertEqual(code, 2)
        self.assertIn("dock: flow resume: --in and --out are not used; the run keeps its own folders", err)
        for args in ([name, name], ["--bogus"], ["--from=x", name]):
            with self.subTest(args):
                self.assertEqual(self.resume("--yes", *args)[0], 2)
        self.assertEqual(self.runner.calls, [])

    def test_resume_enters_the_runs_own_folders_and_keep_is_honoured(self):
        # catches: steps run in the folder resume was typed in, --keep ignored on resume, a kept run resumed again
        self.fail3()
        cwds = []

        def where(inputs):
            cwds.append(os.getcwd())
            return {"exit_code": 0}

        elsewhere = self.dir / "elsewhere"
        elsewhere.mkdir()
        os.chdir(elsewhere)
        store = self.store()
        code, _, err, _ = self.resume("--yes", "--keep", runner=Scripted(where), store=store)
        self.assertEqual((code, [os.path.realpath(c) for c in cwds]), (0, [os.path.realpath(self.out)]))
        self.assertEqual(os.path.realpath(store.dirs.out_dir), os.path.realpath(self.out))
        self.assertEqual(self.runs.load(self.last()).status, "done")
        self.assertIn(f"kept {self.work()}", err)
        self.assertNotIn(HINT, err)
        self.assertIn("finished; nothing to resume", self.resume("--yes", self.last())[2])

    def test_resume_refuses_what_it_cannot_enter_or_start_and_leaves_the_record_alone(self):
        # catches: a recorded folder trusted (root, home, vanished, unknown source), a traceback from a NUL, a folder
        # made on resume, the record rewritten or the lock kept after a refusal
        self.fail3()
        name = self.last()
        original = self.runs.record_path(name).read_bytes()
        gone_out, gone_in = self.dir / "vanished", self.dir / "no-in"
        here = os.path.realpath(os.getcwd())
        mount = "refusing to mount it read-write"
        cases = {
            "NUL out folder": ({"out_dir": "/a\0b"}, "unreadable record"),
            "unknown source": ({"out_source": "elsewhere"}, "unreadable record"),
            "root out folder": ({"out_dir": "/", "out_source": "[paths] out"}, mount),
            "home out folder": ({"out_dir": str(Path.home()), "out_source": "--out"}, mount),
            "missing out folder": (
                {"out_dir": str(gone_out), "out_source": "--out"},
                f"its out folder {gone_out} is gone",
            ),
            "in folder refused": (
                {"in_dir": "/", "in_source": "--in"},
                "refusing to mount it read-only",
            ),
            "missing in folder": (
                {"in_dir": str(gone_in), "in_source": "--in"},
                f"its in folder {gone_in} is gone",
            ),
            "in folder with the current folder source": ({"in_dir": str(self.out)}, "unreadable record"),
            "no in folder for --in": ({"in_source": "--in"}, "unreadable record"),
        }
        for label, (fields, why) in cases.items():
            with self.subTest(label):
                self.runs.record_path(name).write_bytes(original)
                self.tamper(name, **fields)
                tampered = self.runs.record_path(name).read_bytes()
                code, _, err, _ = self.resume("--yes", name)
                self.assertEqual((code, self.runner.calls), (1, []))
                self.assertIn(why, err)
                self.assertNotIn("Traceback", err)
                self.assertEqual(os.path.realpath(os.getcwd()), here)
                self.assertEqual(self.runs.record_path(name).read_bytes(), tampered)
                self.assertFalse(gone_out.exists())
                self.assertFree(name)
        with self.subTest("the session cannot start"):
            self.runs.record_path(name).write_bytes(original)
            with mock.patch.object(flow_runs, "_open", side_effect=ManifestError("no runtime")):
                code, _, err, _ = self.resume("--yes")
            self.assertEqual(code, 1)
            self.assertIn("no runtime", err)
            self.assertEqual(self.runs.record_path(name).read_bytes(), original)  # still failed, reason kept
            self.assertFree(name)
        with self.subTest("started in the home folder: only a plugin that writes there would be refused"):
            # a normal run checks the current folder only when a plugin with fs:write:cwd launches; resume is the same
            self.runs.record_path(name).write_bytes(original)
            self.tamper(name, out_dir=str(Path.home()), out_source="current folder")
            try:
                code, _, err, _ = self.resume("--yes", name)
            finally:
                os.chdir(here)
            self.assertEqual((code, err.count("refusing to mount")), (0, 0))
            self.assertNotEqual(self.runner.calls, [])
        with self.subTest("a [paths] in folder that is gone: only a plugin that reads it would be refused"):
            self.fail3()
            name = self.last()
            self.tamper(name, in_dir=str(gone_in), in_source="[paths] in")
            code, _, err, _ = self.resume("--yes", name)
            self.assertEqual((code, err.count("is gone")), (0, 0))
            self.assertNotEqual(self.runner.calls, [])

    def test_without_a_name_a_run_that_cannot_be_resumed_is_passed_over(self):
        # catches: the newest run's missing folder, symlinked folder or held lock ending the search at it
        target = self.dir / "target"
        target.mkdir()
        for how in ("folder deleted", "folder is a symlink", "lock held"):
            with self.subTest(how):
                shutil.rmtree(self.home / "flows", ignore_errors=True)
                self.fail3()
                older = self.last()
                self.fail3()
                newer = self.last()
                held = None
                if how == "lock held":
                    held = self.runs.claim(newer)
                else:
                    shutil.rmtree(self.work(newer))
                    if how == "folder is a symlink":
                        self.work(newer).symlink_to(target)
                try:
                    code, _, err, _ = self.resume("--yes", runner=Scripted({"exit_code": 0}))
                finally:
                    if held is not None:
                        held.release()
                self.assertEqual(code, 0)
                self.assertIn(f"resuming {older} (failed at step 3)", err)

    def test_a_run_started_with_keep_is_still_kept_when_resumed_without_it(self):
        # catches: `keep or rec.keep` reduced to `keep`, so a resume deletes a folder the user asked to keep
        self.fail3(extra=("--keep",))
        code, *_ = self.resume("--yes", runner=Scripted({"exit_code": 0}))
        rec = self.runs.load(self.last())
        self.assertEqual((code, rec.status, rec.keep), (0, "done", True))
        self.assertTrue(self.work().is_dir())

    def test_resume_sanitizes_the_reason_and_the_recording_warning_it_prints(self):
        # catches: a plugin-chosen path in the reason or the warning reaching the terminal raw
        esc = "\x1b[31mred"
        self.fail3()
        with self.subTest("reason"):
            with mock.patch.object(flowruns, "resume_point", return_value=(3, f"step 3: {esc}")):
                code, _, err, _ = self.resume("--yes", runner=Scripted({"exit_code": 0}))
            self.assertEqual(code, 0)
            self.assertIn("step 3: ", err)
            self.assertNotIn("\x1b", err)
        with self.subTest("warning"):
            self.fail3()
            with mock.patch.object(flowruns.Runs, "step_done", return_value=f"step 3: {esc}"):
                code, _, err, _ = self.resume("--yes", runner=Scripted({"exit_code": 0}))
            self.assertEqual(code, 0)
            self.assertIn("step 3: ", err)
            self.assertNotIn("\x1b", err)

    def test_an_interrupted_resume_is_recorded_hinted_and_frees_the_lock(self):
        # catches: an interrupt left as failed or running, no hint, or a lock kept at any point of the interrupt
        for how, answer in (
            ("a step exits 130", {"exit_code": 130}),
            ("Ctrl-C in a step", KeyboardInterrupt()),
        ):
            with self.subTest(how):
                shutil.rmtree(self.home / "flows", ignore_errors=True)
                self.fail3()
                name = self.last()
                code, _, err, _ = self.resume("--yes", runner=Scripted(answer))
                self.assertEqual((code, self.runs.load(name).status), (130, "interrupted"))
                self.assertIn(hint(name), err.splitlines())
                self.assertFree(name)
        with self.subTest("Ctrl-C while the run is picked"):
            shutil.rmtree(self.home / "flows", ignore_errors=True)
            self.fail3()
            name = self.last()
            real, calls = flowruns.Runs.load, []

            def load(runs, n):
                calls.append(n)
                if len(calls) > 1:  # the first call is the listing's
                    raise KeyboardInterrupt
                return real(runs, n)

            with mock.patch.object(flowruns.Runs, "load", load), self.assertRaises(KeyboardInterrupt):
                self.resume("--yes")
            self.assertFree(name)


if __name__ == "__main__":
    unittest.main()
