from unittest import mock

"""Flow model: loading, static check, render and the runner with a fake StepRunner. No Docker needed."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hostkit import flow
from hostkit.flow import Flow, FlowError, Step
from hostkit.inputs import InputSpec
from hostkit.manifest import Command, ContainerRun, Manifest, ManifestError, ServerSpec

GOOD = """
[params.url]
type = "string"
required = true

[[steps]]
plugin = "dev.dock.dm"
command = "dm"
inputs = { url = "{params.url}", dir = "{work}" }
label = "download"

[[steps]]
plugin = "dev.dock.unzip"
command = "unzip"
inputs = { file = "{steps.1.files[0]}", count = 2 }
"""


def manifest(pid, commands, permissions=(), env=()):
    return Manifest(
        pid, "1.0", "2", "", Path("/x"), ContainerRun("run"), list(commands), list(permissions), list(env)
    )


class FakeStore:
    def __init__(self, *manifests, home=None):
        self.home = Path(home) if home is not None else Path(tempfile.mkdtemp(prefix="dock-home-"))
        self.by_id = {m.id: m for m in manifests}
        self.dirs = None

    def index(self):
        return {pid: {} for pid in self.by_id}

    def get(self, plugin_id, any_api=False):
        if plugin_id not in self.by_id:
            raise ManifestError(f"{plugin_id} is not installed")
        return self.by_id[plugin_id]

    def server_granted(self, m):
        return True


def make_store(home=None):
    dm = Command("dm", "", [InputSpec("url", "string", True), InputSpec("dir", "string")])
    unzip = Command("unzip", "", [InputSpec("file", "string", True), InputSpec("count", "int")])
    pack = Command("pack", "", [InputSpec("name", "string", True), InputSpec("files", "list", True)])
    free = Command("free")  # inputs undeclared
    return FakeStore(
        manifest("dev.dock.dm", [dm, free], ["network"], ["TOKEN"]),
        manifest("dev.dock.unzip", [unzip, pack]),
        home=home,
    )


def write(text):
    d = tempfile.mkdtemp()
    p = Path(d) / "f.flow.toml"
    p.write_text(text, encoding="utf-8")
    return p


class LoadTests(unittest.TestCase):
    def bad(self, obj, text, step=None):
        with self.assertRaises(FlowError) as cm:
            flow.from_json(obj)
        self.assertIn(text, cm.exception.reason)
        self.assertEqual(cm.exception.step, step)

    def test_rejections(self):
        s = {"plugin": "p", "command": "c"}
        self.bad({"steps": [s], "extra": 1}, "unknown key 'extra'")
        self.bad({"steps": []}, "at least one step")
        self.bad({"steps": [s] * 17}, "at most 16")
        self.bad({"steps": [{**s, "bogus": 1}]}, "unknown key 'bogus'", 1)
        self.bad({"steps": [s, {**s, "inputs": [1]}]}, "inputs must be a table", 2)
        self.bad({"steps": [{"plugin": "p"}]}, "command", 1)
        self.bad({"params": {"a": {"type": "float"}}, "steps": [s]}, "type")
        self.bad({"params": {"a": {"type": "int", "x": 1}}, "steps": [s]}, "unknown key 'x'")


class TemplateTableTests(unittest.TestCase):
    def test_template_table(self):
        s = {"plugin": "p", "command": "c"}
        ok = flow.from_json({"template": {"description": "d", "keywords": ["a", "b"]}, "steps": [s]})
        self.assertEqual(ok.template, {"description": "d", "keywords": ("a", "b")})
        self.assertEqual(
            flow.from_json({"template": {"description": "d"}, "steps": [s]}).template,
            {"description": "d", "keywords": ()},
        )
        self.assertIsNone(flow.from_json({"steps": [s]}).template)
        for tpl, text in [
            ({"description": "d", "x": 1}, "unknown key 'x'"),
            ({}, "description"),
            ({"description": ""}, "description"),
            ("d", "table"),
            ({"description": "d", "keywords": "a"}, "keywords"),
            ({"description": "d", "keywords": [1]}, "keywords"),
        ]:
            with self.subTest(tpl=tpl), self.assertRaises(FlowError) as cm:
                flow.from_json({"template": tpl, "steps": [s]})
            self.assertIn(text, cm.exception.reason)
        again = flow.load_toml(write(flow.to_toml(ok)))
        self.assertEqual(again, ok)


class CheckTests(unittest.TestCase):
    def errors(self, steps, params=None):
        return flow.check(Flow(params or {}, tuple(steps)), make_store())

    def test_all_errors_are_collected_with_step_numbers(self):
        errs = self.errors(
            [
                Step("dev.dock.nope", "x", {}),
                Step("dev.dock.dm", "zzz", {}),
                Step("dev.dock.dm", "dm", {}),  # url missing
                Step("dev.dock.unzip", "unzip", {"file": "f", "count": "many"}),  # wrong literal type
                Step("dev.dock.unzip", "unzip", {"file": "{steps.6.files}"}),  # forward
                Step("dev.dock.unzip", "unzip", {"file": "{steps.6.files}"}),  # self
                Step("dev.dock.unzip", "unzip", {"file": "{params.nope}"}),
                Step("dev.dock.unzip", "unzip", {"file": "f", "bogus": "1"}),
            ]
        )
        got = {(e.step, e.reason) for e in errs}
        steps = sorted(e.step for e in errs)
        self.assertEqual(steps, [1, 2, 3, 4, 5, 6, 7, 8])
        self.assertTrue(any(s == 1 and "not installed" in r for s, r in got))
        self.assertTrue(any(s == 2 and "zzz" in r for s, r in got))
        self.assertTrue(any(s == 3 and "missing required input 'url'" in r for s, r in got))
        self.assertTrue(any(s == 4 and "integer" in r for s, r in got))
        self.assertTrue(any(s == 5 and "step 6" in r for s, r in got))
        self.assertTrue(any(s == 6 and "step 6" in r for s, r in got))
        self.assertTrue(any(s == 7 and "params.nope" in r for s, r in got))
        self.assertTrue(any(s == 8 and "unknown input 'bogus'" in r for s, r in got))


class ListInputTests(unittest.TestCase):
    PARAMS = {"a": {"type": "string", "required": True}}

    def errors(self, files, params=None):
        step = Step("dev.dock.unzip", "pack", {"name": "n", "files": files})
        return [
            e.reason
            for e in flow.check(
                Flow(self.PARAMS, (Step("dev.dock.dm", "dm", {"url": "u"}), step)), make_store(), params
            )
        ]

    def test_literal_and_reference_items_are_checked_per_item(self):
        self.assertEqual(self.errors(["a.pdf", "{params.a}", "{steps.1.files[0]}"]), [])
        errs = self.errors(["a.pdf", "{params.zz}", "{steps.2.files}", "{params.a x}", "{steps.x}"])
        self.assertEqual(len(errs), 4, errs)
        self.assertTrue(any("params.zz" in e for e in errs))
        self.assertTrue(any("must refer to an earlier step" in e for e in errs))
        self.assertTrue(any("malformed reference {params.a x}" in e for e in errs))
        self.assertTrue(any("malformed reference {steps.x}" in e for e in errs))
        self.assertIn("input 'files' must be a list of strings, got 'a.pdf'", self.errors("a.pdf"))
        self.assertTrue(any("must be a list of strings" in e for e in self.errors(["a", 3])))
        self.assertTrue(any("{params.a} has no value" in e for e in self.errors(["{params.a}"], params={})))

    def test_a_non_string_literal_next_to_references_is_reported_at_check_time(self):
        # catches: a list with any reference is deferred whole, so a literal 3 in it is found only at run time
        errs = self.errors(["{params.a}", 3])
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("input 'files' must be a list of strings", errs[0])
        self.assertEqual(self.errors(["{params.a}", "b.pdf"]), [])

    def test_render_shows_a_list_as_quoted_words(self):
        # catches: a list printed as a Python repr, ['a.pdf', ...]
        f = Flow(
            self.PARAMS,
            (Step("dev.dock.unzip", "pack", {"name": "n", "files": ["a.pdf", "b c.pdf", "{params.a}"]}),),
        )
        line = flow.render(f, make_store())[0]
        self.assertEqual(line, "1. dev.dock.unzip pack name=n files=a.pdf 'b c.pdf' '{params.a}'")
        self.assertNotIn("[", line)

    def test_render_marks_a_server_that_is_not_approved(self):
        # bug: the approval screen listed host:server for a plugin whose server dock would never start
        f = flow.from_json({"steps": [{"plugin": "dev.dock.music", "command": "music", "inputs": {}}]})
        store = mock.Mock(dirs=None)
        store.get.return_value = mock.Mock(
            permissions=["network"], env=[], server=mock.Mock(key=lambda: "uv run x :7865")
        )
        for granted, mark in ((False, True), (True, False)):
            store.server_granted.return_value = granted
            line = flow.render(f, store)[-1]
            self.assertIn("host:server (uv run x on port 7865)", line)
            self.assertEqual("not approved" in line, mark)

    def test_render_fills_param_refs_only_and_sanitizes(self):
        f = flow.from_json(flow.tomllib.loads(GOOD))
        plain = flow.render(f, make_store())
        self.assertEqual(flow.render(f, make_store(), params={}), plain)
        text = "\n".join(flow.render(f, make_store(), params={"url": "http://x\x1b[31m"}))
        self.assertIn("url=http://x", text)
        self.assertNotIn("\x1b", text)
        self.assertIn("dir={work}", text)
        self.assertIn("file={steps.1.files[0]}", text)

    def test_grants_summary_is_sorted_per_plugin_and_changes_with_permissions_or_version(self):
        # catches: a summary that misses a permission, env name or version bump, or depends on step order
        from dataclasses import replace

        store = make_store()
        f = flow.from_json(flow.tomllib.loads(GOOD))
        got = flow.grants_summary(f, store)
        self.assertEqual(got, sorted(got))
        self.assertEqual(
            got, ["dev.dock.dm 1.0 env:TOKEN", "dev.dock.dm 1.0 perm:network", "dev.dock.unzip 1.0"]
        )
        swapped = Flow({}, tuple(reversed(f.steps)))
        self.assertEqual(flow.grants_summary(swapped, store), got)
        for change in (
            {"permissions": ["network", "fs:write:cwd"]},
            {"version": "1.1"},
            {"env": []},
            {"uses_servers": ("dev.dock.other",)},
            {"server": ServerSpec("srv", (), 8000)},
        ):
            other = make_store()
            other.by_id["dev.dock.dm"] = replace(other.by_id["dev.dock.dm"], **change)
            self.assertNotEqual(flow.grants_summary(f, other), got, change)
        with self.assertRaises(ManifestError):
            flow.grants_summary(f, FakeStore())

    def test_bind_substitutes_params_and_the_saved_text_needs_none(self):
        f = flow.from_json(
            flow.tomllib.loads(
                '[template]\ndescription = "d"\n'
                + GOOD.replace('dir = "{work}"', 'dir = "x {params.url} {work}"')
            )
        )
        b = flow.bind(f, {"url": "http://x"})
        self.assertIsNone(b.template)
        self.assertEqual(b.params, {})
        self.assertEqual(b.steps[0].inputs, {"url": "http://x", "dir": "x http://x {work}"})
        self.assertEqual(b.steps[1].inputs["file"], "{steps.1.files[0]}")
        back = flow.from_json(flow.tomllib.loads(flow.to_toml(b)))
        self.assertEqual(back, b)
        self.assertEqual(flow.check(back, make_store(), {}), [])
        self.assertEqual(flow.from_json(flow.tomllib.loads(flow.to_toml(f))), f)  # template round-trips

    def test_a_flow_file_can_hold_a_list_and_round_trips(self):
        f = flow.load_toml(
            write('[[steps]]\nplugin = "p"\ncommand = "c"\ninputs = { files = ["a", "{params.x}"] }\n')
        )
        self.assertEqual(f.steps[0].inputs, {"files": ["a", "{params.x}"]})
        self.assertEqual(flow.load_toml(write(flow.to_toml(f))), f)
        with self.assertRaises(FlowError):
            flow.load_toml(write('[[steps]]\nplugin = "p"\ncommand = "c"\ninputs = { files = ["a", 1] }\n'))

    def test_items_are_substituted_at_run_time(self):
        f = Flow(
            self.PARAMS,
            (
                Step("dev.dock.dm", "dm", {"url": "u"}),
                Step(
                    "dev.dock.unzip",
                    "pack",
                    {"name": "n", "files": ["lit.pdf", "{params.a}", "{steps.1.files[0]}"]},
                ),
            ),
        )
        rec = Recorder({"exit_code": 0, "outputs": {"files": ["out.pdf"]}}, {"exit_code": 0})
        r = flow.run(f, {"a": "p.pdf"}, rec, Path(tempfile.mkdtemp()), lambda m: None, store=make_store())
        self.assertTrue(r.ok, r.reason)
        self.assertEqual(rec.calls[1][2], {"name": "n", "files": ["lit.pdf", "p.pdf", "out.pdf"]})
        bad = Flow(
            self.PARAMS, (Step("dev.dock.unzip", "pack", {"name": "n", "files": ["{steps.1.files[0]}"]}),)
        )
        r = flow.run(bad, {}, Recorder(), Path(tempfile.mkdtemp()), lambda m: None, store=make_store())
        self.assertFalse(r.ok)


class Recorder:
    """A fake StepRunner: records calls, answers from a script."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, plugin_id, command, inputs):
        self.calls.append((plugin_id, command, inputs))
        a = self.answers.pop(0) if self.answers else {"exit_code": 0}
        if isinstance(a, BaseException):
            raise a
        return a


if __name__ == "__main__":
    unittest.main()
