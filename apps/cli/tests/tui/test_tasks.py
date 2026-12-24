"""src.ui.tasks: background tasks as a model (TaskUI) and a registry of worker threads (Tasks)."""

import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "tui"))

from fakesession import FakeSession, hold_until_cancelled, wait_until
from faketerm import FakeTerm
from hostkit import uimsg
from unittest import mock

from src.terminal.textwidth import width
from src.ui import tasks as tasks_module
from src.ui.tasks import MAX_TASKS, Task, TaskUI, Tasks, TooMany
from src.ui.ui import PlainUI

HOSTILE = "a\x1b]0;x\x07b\x1b[2Jc"


class TaskUIModel(unittest.TestCase):
    def setUp(self):
        self.term = FakeTerm(100, 30)
        self.task = Task(1, "radio play")
        self.changes = []
        self.ui = TaskUI(self.term, self.task, lambda: self.changes.append(1))

    def test_a_task_ui_keeps_text_areas_and_questions_as_a_sanitised_model(self):
        for check in (self._it_implements_every_handler_a_ui_has, self._output_becomes_labelled_sanitised_lines,
                      self._areas_are_labelled_and_leave_with_the_run, self._a_question_waits_for_its_answer,
                      self._a_cancel_unblocks_a_question, self._dropped_lines_leave_a_marker,
                      self._a_pick_waits_for_its_answer_or_its_refusal,
                      self._unfinished_output_past_the_limit_becomes_a_line, self._debug_logs_show_only_when_verbose):
            with self.subTest(check.__name__.strip("_")):
                self.setUp()
                check()

    def _it_implements_every_handler_a_ui_has(self):
        self.assertEqual(set(self.ui.handlers()), set(PlainUI("p").handlers()))

    def _output_becomes_labelled_sanitised_lines(self):
        self.ui.output({"text": f"one\ntw{HOSTILE}o\npart"})
        self.assertEqual(self.ui.latest, "part")
        self.ui.log({"level": "info", "message": HOSTILE})
        self.ui.warn(HOSTILE)
        self.ui.end()  # the unfinished line is written when the run ends
        lines = self.ui.lines
        self.assertEqual(lines[0], "[1] one")
        self.assertEqual(lines[-1], "[1] part")
        for line in lines:
            self.assertNotIn("\x1b", line)
            self.assertNotIn("\x07", line)
        self.assertTrue(self.changes)

    def _areas_are_labelled_and_leave_with_the_run(self):
        self.ui.bar({"id": "b", "label": "get", "percent": 50.0})
        self.assertIn("get", "\n".join(self.ui.area_text()))
        self.ui.clear({"kind": "bar", "id": "b"})
        self.assertEqual(self.ui.area_text(), [])
        self.ui.panel({"id": "p", "title": "T", "items": [["k", "v"]]})
        self.ui.end()
        self.assertEqual(self.ui.area_text(), [])
        self.assertIn("[1] T", self.ui.lines)  # what the run showed goes to scrollback once

    def _a_question_waits_for_its_answer(self):
        got = []
        t = threading.Thread(target=lambda: got.append(self.ui.prompt_user({"prompt": "name? "})))
        t.start()
        self.assertTrue(wait_until(lambda: self.task.state == "needs input"))
        self.assertEqual((self.ui.question or {})["method"], "prompt_user")
        self.ui.answer({"text": "bob"})
        t.join(5)
        self.assertEqual(got, [{"text": "bob"}])
        self.assertEqual((self.task.state, self.ui.question), ("running", None))
        with self.assertRaises(uimsg.Invalid):  # a malformed form is the plugin's error, not a waiting task
            self.ui.form({"fields": "nope"})

    def _a_pick_waits_for_its_answer_or_its_refusal(self):
        params = {"columns": ["name"], "rows": [{"key": "1", "cells": ["a"]}]}
        got = []

        def ask():
            try:
                got.append(self.ui.pick(params))
            except uimsg.Invalid as e:
                got.append(str(e))

        for reply in ({"keys": ["1"]}, {"error": "no usable answer after 3 tries"}):
            t = threading.Thread(target=ask)
            t.start()
            self.assertTrue(wait_until(lambda: self.task.state == "needs input"))
            self.assertEqual(self.ui.question, {"method": "pick", "params": params})
            self.ui.answer(reply)
            t.join(5)
        self.assertEqual(got, [{"keys": ["1"]}, "no usable answer after 3 tries"])
        # nothing to choose: the list is shown and answered without waiting
        blocked = {"columns": ["name"], "rows": [{"key": "1", "cells": ["a"], "blocked": "in use"}]}
        self.assertEqual(self.ui.pick(blocked), {"keys": []})
        self.assertIn("[1] 1  in use  a", self.ui.lines)
        with self.assertRaises(uimsg.Invalid):  # a malformed list is the plugin's error, not a waiting task
            self.ui.pick({"columns": [], "rows": []})

    def _a_cancel_unblocks_a_question(self):
        raised = []

        def ask():
            try:
                self.ui.form({"fields": [{"name": "a", "type": "text", "label": "A"}]})
            except KeyboardInterrupt:
                raised.append(True)

        t = threading.Thread(target=ask)
        t.start()
        self.assertTrue(wait_until(lambda: self.ui.question is not None))
        self.ui.cancel()
        t.join(5)
        self.assertEqual(raised, [True])
        with self.assertRaises(KeyboardInterrupt):  # and the next question does not wait at all
            self.ui.prompt_user({"prompt": "x"})

    def _dropped_lines_leave_a_marker(self):
        with mock.patch.object(tasks_module, "MAX_PENDING", 5):
            self.ui.output({"text": "".join(f"l{i}\n" for i in range(20))})
            self.assertEqual(self.ui.take(), ["[1] … 15 lines dropped", *(f"[1] l{i}" for i in range(15, 20))])
            self.assertEqual(self.ui.take(), [])  # said once
            self.ui.output({"text": "".join(f"m{i}\n" for i in range(6))})
            self.assertEqual(self.ui.take()[0], "[1] … 1 line dropped")

    def _unfinished_output_past_the_limit_becomes_a_line(self):
        with mock.patch.object(tasks_module, "PARTIAL_MAX", 10):
            self.ui.output({"text": "x" * 10})
            self.assertEqual(self.ui.lines, [])  # still waiting for its newline
            self.ui.output({"text": "y"})
            self.assertEqual(self.ui.lines, ["[1] " + "x" * 10 + "y"])
            self.ui.output({"text": "z"})
            self.ui.end()
            self.assertEqual(self.ui.lines[-1], "[1] z")

    def _debug_logs_show_only_when_verbose(self):
        self.ui.log({"level": "debug", "message": "quiet"})
        self.assertEqual(self.ui.lines, [])
        self.ui = TaskUI(self.term, self.task, lambda: None, verbose=True)
        self.ui.log({"level": "debug", "message": "loud"})
        self.assertEqual(self.ui.lines, ["[1] debug: loud"])


class Registry(unittest.TestCase):
    def setUp(self):
        self.term = FakeTerm(100, 30)
        self.scripts, self.sessions, self.gate = [], [], None
        self.close_error = self.make_error = None
        self.stubborn = False
        self.tasks = Tasks(self.term, self._make, lambda: None)
        self.addCleanup(self.tasks.cancel_all_and_wait, 5)

    def _make(self, ui_factory):
        if self.make_error is not None:
            raise self.make_error
        script = self.scripts.pop(0) if self.scripts else (lambda ui, s: 0)
        session = FakeSession(ui_factory, script, self.gate, self.close_error, self.stubborn)
        self.sessions.append(session)
        return session

    def start(self, line="radio play", script=None):
        if script is not None:
            self.scripts.append(script)
        return self.tasks.start(line, object(), "play", [])

    def finished(self, *tasks):
        return wait_until(lambda: all(t.state not in ("running", "needs input") for t in tasks))

    def test_background_tasks_run_one_session_each_and_are_cancelled_one_by_one(self):
        for check in (self._end_states_and_the_lines_that_announce_them,
                      self._at_most_four_run_at_once, self._a_cancel_right_after_start_still_stops_the_run,
                      self._a_question_shows_in_the_status_and_is_answered_later, self._status_and_areas,
                      self._cancel_all_and_wait_stops_every_task, self._cancel_while_needing_input_ends_cancelled,
                      self._a_failing_worker_or_close_still_ends_the_task, self._a_failed_start_leaks_no_slot,
                      self._only_the_latest_finished_tasks_are_kept, self._a_notice_from_a_worker_is_its_task_line,
                      self._a_cancel_that_lost_the_race_does_not_relabel_a_finished_run):
            with self.subTest(check.__name__.strip("_")):
                self.setUp()
                check()

    def _end_states_and_the_lines_that_announce_them(self):
        a = self.start("a", hold_until_cancelled(0))
        b = self.start("b", lambda ui, s: (ui.output({"text": "hi\n"}), 3)[1])
        c = self.start("c", lambda ui, s: 0)
        self.assertTrue(self.tasks.cancel(a.id))
        self.assertTrue(self.finished(a, b, c))
        self.assertEqual([t.state for t in (a, b, c)], ["cancelled", "failed (exit 3)", "done"])
        self.assertEqual([t.id for t in self.tasks.list()], [1, 2, 3])
        self.assertTrue(all(s.closed for s in self.sessions))
        lines = self.tasks.take_lines()
        for want in ("[1] cancelled", "[2] hi", "[2] failed (exit 3)", "[3] done"):
            self.assertIn(want, lines)
        self.assertLess(lines.index("[2] hi"), lines.index("[2] failed (exit 3)"))
        self.assertFalse(self.tasks.cancel(a.id))  # finished
        self.assertFalse(self.tasks.cancel(99))  # unknown

    def _at_most_four_run_at_once(self):
        running = [self.start(f"t{i}", hold_until_cancelled(0)) for i in range(MAX_TASKS)]
        with self.assertRaises(TooMany) as cm:
            self.start("fifth", hold_until_cancelled(0))
        self.assertEqual(str(cm.exception), "at most 4 background tasks")
        self.assertEqual(self.tasks.running(), 4)
        self.tasks.cancel(running[0].id)
        self.assertTrue(self.finished(running[0]))
        self.assertEqual(self.start("again").id, 5)

    def _a_cancel_right_after_start_still_stops_the_run(self):
        self.gate = threading.Event()  # the worker has not begun its invoke when the cancel comes
        task = self.start("slow", hold_until_cancelled(0))
        self.tasks.cancel(task.id)
        self.gate.set()
        self.assertTrue(self.finished(task))
        self.assertEqual(task.state, "cancelled")

    def _a_question_shows_in_the_status_and_is_answered_later(self):
        got = []
        task = self.start("ask", lambda ui, s: got.append(ui.prompt_user({"prompt": "q? "})) or 0)
        self.assertTrue(wait_until(lambda: self.tasks.question(task.id) is not None))
        self.assertEqual(self.tasks.status(), "task 1 needs input")
        self.assertIsNone(self.tasks.question(99))
        self.tasks.answer(task.id, {"text": "yes"})
        self.assertTrue(self.finished(task))
        self.assertEqual((got, task.state), ([{"text": "yes"}], "done"))
        self.assertIsNone(self.tasks.question(task.id))

    def _status_and_areas(self):
        self.assertEqual((self.tasks.status(), self.tasks.area_lines(80, 10)), ("", []))

        def script(ui, session):
            ui.bar({"id": "b", "label": "get", "percent": 50.0})
            ui.table({"id": "t", "title": HOSTILE, "columns": ["c"], "rows": [[str(i)] for i in range(30)]})
            ui.output({"text": "latest line\n"})
            session.cancelled.wait(5)
            return 0

        a, b = self.start("a b c", script), self.start("other", hold_until_cancelled(0))
        self.assertTrue(wait_until(lambda: self.tasks.status() == "2 tasks · [1] latest line"))
        for cols, rows in ((80, 10), (20, 3), (100, 1)):
            area = self.tasks.area_lines(cols, rows)
            self.assertLessEqual(len(area), rows)
            self.assertTrue(all(width(x) <= cols and "\x1b" not in x for x in area), area)
        area = self.tasks.area_lines(80, 10)
        self.assertEqual(area[0], "[1] a b c")
        self.assertTrue(any("get" in x for x in area))
        self.assertEqual(self.tasks.area_lines(80, 0), [])
        self.assertIn("[1] latest line", self.tasks.take_lines())
        self.assertFalse(self.tasks.dirty())
        self.tasks.cancel(b.id)
        self.assertTrue(wait_until(lambda: self.tasks.status() == "1 task · [1] latest line"))
        self.assertEqual(a.state, "running")

    def _cancel_all_and_wait_stops_every_task(self):
        tasks = [self.start(f"t{i}", hold_until_cancelled(0)) for i in range(3)]
        start = time.monotonic()
        self.tasks.cancel_all_and_wait(5)
        self.assertLess(time.monotonic() - start, 4)
        self.assertEqual({t.state for t in tasks}, {"cancelled"})
        self.assertEqual(self.tasks.running(), 0)
        self.assertEqual(self.tasks.cancel_all_and_wait(5), [])  # nothing left alive

    def _cancel_while_needing_input_ends_cancelled(self):
        task = self.start("ask", lambda ui, s: ui.prompt_user({"prompt": "q? "}) and 0)
        self.assertTrue(wait_until(lambda: task.state == "needs input"))
        self.assertTrue(self.tasks.cancel(task.id))
        self.assertTrue(self.finished(task))
        task.thread.join(5)
        self.assertEqual((task.state, self.tasks.running(), task.thread.is_alive()), ("cancelled", 0, False))
        self.assertTrue(self.sessions[0].closed)

    def _a_failing_worker_or_close_still_ends_the_task(self):
        def boom(ui, session):
            raise RuntimeError("boom")

        failed = self.start("a", boom)
        self.assertTrue(self.finished(failed))
        self.assertEqual((failed.state, self.sessions[0].closed), ("failed (exit 1)", True))
        self.assertIn("[1] dock: play: boom", self.tasks.take_lines())
        self.close_error = OSError("stuck")
        closing = self.start("b")
        self.assertTrue(self.finished(closing))
        self.assertEqual(closing.state, "done")  # the run's own result stands
        self.assertIn("[2] dock: play: cannot stop its plugins: stuck", self.tasks.take_lines())

    def _a_failed_start_leaks_no_slot(self):
        self.make_error = OSError("no session")
        with self.assertRaises(OSError):
            self.start()
        self.make_error = None
        with mock.patch.object(tasks_module.threads, "thread", side_effect=RuntimeError("no thread")):
            with self.assertRaises(RuntimeError):
                self.start()
        self.assertEqual((self.tasks.list(), self.tasks.running()), ([], 0))
        self.assertTrue(self.sessions[0].closed)  # the session made for the task that never ran
        for _ in range(MAX_TASKS):  # every slot is still free
            self.start(script=hold_until_cancelled(0))

    def _only_the_latest_finished_tasks_are_kept(self):
        with mock.patch.object(tasks_module, "KEEP_FINISHED", 3):
            for _ in range(5):
                self.assertTrue(self.finished(self.start()))
            running = self.start(script=hold_until_cancelled(0))
            self.assertEqual([t.id for t in self.tasks.list()], [4, 5, 6])  # the running one is never pruned
            self.assertIn(running, self.tasks.list())

    def _a_notice_from_a_worker_is_its_task_line(self):
        seen = []
        task = self.start("build", lambda ui, s: seen.append(self.tasks.notice("dock: building image x …")) or 0)
        self.assertTrue(self.finished(task))
        self.assertEqual(seen, [True])
        self.assertIn("[1] dock: building image x …", self.tasks.take_lines())
        self.assertFalse(self.tasks.notice("dock: not a worker"))  # another thread has no task: the caller says it

    def _a_cancel_that_lost_the_race_does_not_relabel_a_finished_run(self):
        self.stubborn = True  # the run finishes with 0 although the cancel came
        task = self.start("late", hold_until_cancelled(0))
        self.assertTrue(self.tasks.cancel(task.id))
        self.assertTrue(self.finished(task))
        self.assertEqual(task.state, "done")


if __name__ == "__main__":
    unittest.main()
