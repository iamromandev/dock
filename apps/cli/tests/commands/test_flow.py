"""`dock flow run|check`: approval, saving, parameters and exit codes. A fake store and runner: no Docker."""

import contextlib
import dataclasses
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from hostkit import catalog
from hostkit import flow, templates
from src.commands import flow as cli_flow
from src.config import paths
from src.main import main

from hostkit.inputs import InputSpec
from hostkit.manifest import Command, Manifest, ManifestError
from hostkit.process import PluginError
from flowkit import GOOD, FakeStore, Recorder, make_store, manifest

REAL_BUILTIN = templates.builtin_dir
REPO = ROOT.parents[1]
TPL = '[template]\ndescription = "get a zip"\nkeywords = ["zip"]\n' + GOOD
GONE = ('[template]\ndescription = "needs a plugin"\n\n[[steps]]\nplugin = "dev.dock.nope"\ncommand = "x"\n')


def put_template(home, name, text):
    (home / "templates").mkdir(parents=True, exist_ok=True)
    (home / "templates" / f"{name}.toml").write_text(text, encoding="utf-8")


class FlowCli(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dock-flowcli-"))
        self.file = self.dir / "get.flow.toml"
        self.file.write_text(GOOD, encoding="utf-8")
        self.home = self.dir / "home"
        self.runner = Recorder({"exit_code": 0, "outputs": {"files": ["/w/a.zip"]}}, {"exit_code": 0})
        patcher = mock.patch.object(templates, "builtin_dir", return_value=None)  # only the test's own templates
        patcher.start()
        self.addCleanup(patcher.stop)

    def go(self, args, answers=(), interactive=True, runner="default"):
        answers = list(answers)
        asked = []

        def ask(question):
            asked.append(question)
            return answers.pop(0) if answers else None

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_flow.cmd_flow(
                make_store(self.home),
                args,
                runner=self.runner if runner == "default" else runner,
                interactive=interactive,
                ask=ask,
                cwd=self.dir,
            )
        return code, out.getvalue(), err.getvalue(), asked

    def run_args(self, *extra):
        return ["run", str(self.file), *extra]

    def test_flow_check_names_the_out_folder_in_the_permissions_and_in_ignored_is_said_once(self):
        store = make_store(self.home)
        store.by_id["dev.dock.dm"] = dataclasses.replace(
            store.by_id["dev.dock.dm"], permissions=["fs:write:cwd"]
        )
        store.dirs = paths.Dirs(None, Path.home() / "o", "--out", "--out")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli_flow.cmd_flow(store, ["check", str(self.file)], cwd=self.dir)
        self.assertIn("fs:write:cwd → ~/o", out.getvalue())
        # and --in ignored is said once when no step reads it
        for perms, expect in ((["network"], 1), (["fs:read:in"], 0)):
            with self.subTest(perms=perms):
                store = make_store(self.home)
                store.by_id["dev.dock.dm"] = dataclasses.replace(
                    store.by_id["dev.dock.dm"], permissions=perms
                )
                store.dirs = paths.Dirs(Path("/i"), Path("/o"), "--in", "--out")
                self.runner = Recorder({"exit_code": 0, "outputs": {"files": ["/w/a.zip"]}}, {"exit_code": 0})
                err = io.StringIO()
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                    cli_flow.cmd_flow(
                        store,
                        self.run_args("url=u", "--yes"),
                        runner=self.runner,
                        interactive=False,
                        cwd=self.dir,
                    )
                self.assertEqual(err.getvalue().count("--in ignored"), expect)

    def folders(self):
        flows = self.home / "flows"
        return sorted(flows.iterdir()) if flows.exists() else []

    def work_run(self, *extra, answers=None):
        """Run the flow; (code, stderr, the {work} folder the first step was given)."""
        self.runner = Recorder(
            *(answers or [{"exit_code": 0, "outputs": {"files": ["f"]}}, {"exit_code": 0}])
        )
        code, _, err, _ = self.go(self.run_args("url=u", "--yes", *extra))
        return code, err, Path(self.runner.calls[0][2]["dir"])

    def test_the_session_gets_the_work_folder(self):
        made = []

        class FakeSession:
            def __init__(self, store, ui_factory, *, verbose=False, work_dir=None, approver=None):
                made.append(work_dir)

            cancelled = False

            def begin(self):
                pass

            def invoke_inputs(self, manifest, command, inputs):
                return {"exit_code": 0, "outputs": {"files": ["f"]}}

            def close(self):
                pass

        with (
            mock.patch.object(cli_flow, "Session", FakeSession),
            mock.patch.object(cli_flow.isolation, "sweep"),
        ):
            code, _, err, _ = self.go(self.run_args("url=u", "--yes", "--keep"), runner=None)
        self.assertEqual(code, 0)
        self.assertEqual(len(made), 1)
        self.assertEqual(made[0].parent, self.home / "flows")

    def test_bad_params_are_usage_errors_and_an_unset_optional_param_is_reported_before_anything_starts(self):
        for extra in (["url=u", "nope=1"], ["url"], ["url=u", "url=v"]):
            with self.subTest(extra=extra):
                code, _, err, _ = self.go(self.run_args(*extra, "--yes"))
                self.assertEqual(code, 2)
                self.assertEqual(self.runner.calls, [])
        # and an unset optional param is reported before anything starts
        f = self.dir / "opt.toml"
        f.write_text(
            '[params.u]\ntype="string"\n[[steps]]\nplugin="dev.dock.dm"\ncommand="dm"\n'
            'inputs={url="x"}\n[[steps]]\nplugin="dev.dock.dm"\ncommand="dm"\ninputs={url="{params.u}"}\n',
            encoding="utf-8",
        )
        code, _, err, asked = self.go(["run", str(f), "--yes"])
        self.assertNotEqual(code, 0)
        self.assertIn("step 2:", err)
        self.assertNotIn("flow failed", err)
        self.assertIn("params.u", err)
        self.assertEqual((self.runner.calls, asked), ([], []))

    def test_save_does_not_follow_a_dangling_symlink(self):
        src_file = self.dir / "orig.toml"
        src_file.write_text(GOOD, encoding="utf-8")
        dest = self.dir / "victim.txt"
        (self.dir / "orig.flow.toml").symlink_to(dest)
        answers = ["s\n", "n\n"]
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            cli_flow.cmd_flow(
                make_store(),
                ["run", str(src_file), "url=u"],
                runner=self.runner,
                interactive=True,
                ask=lambda q: answers.pop(0),
                cwd=self.dir,
            )
        self.assertFalse(dest.exists())
        with self.subTest("a saved template plan has its param values and runs without params"):
            put_template(self.home, "tpl", TPL)
            answers = ["s\n", "n\n"]
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                cli_flow.cmd_flow(make_store(self.home), ["run", "tpl", "url=http://saved"], runner=self.runner,
                                  interactive=True, ask=lambda q: answers.pop(0), cwd=self.dir)
            saved = flow.load_toml(self.dir / "tpl.flow.toml")
            self.assertEqual((saved.params, saved.template, saved.steps[0].inputs["url"]), ({}, None, "http://saved"))

    def test_interrupted_step_says_so_and_exits_130(self):
        for runner in (Recorder({"exit_code": 130}), Recorder(KeyboardInterrupt())):
            with self.subTest(runner=runner.__class__):
                code, _, err, _ = self.go(self.run_args("url=u", "--yes"), runner=runner)
                self.assertEqual(code, 130)
                self.assertIn("flow interrupted at step 1", err)
                self.assertNotIn("flow failed", err)
        with self.subTest("cancel between steps"):  # bug: a cancel() between two steps is lost and the rest runs
            f = cli_flow._load(self.file)
            cancelled, calls = [], []

            def step_one_then_cancel(plugin_id, command, inputs):
                calls.append(command)
                cancelled.append(True)  # Session.cancel() arrives as step 1 returns
                return {"exit_code": 0, "outputs": {"files": ["/w/a.zip"]}}

            def run(runner, **kw):
                return flow.run(f, {"url": "u"}, runner, self.dir, lambda line: None, **kw)

            got = run(step_one_then_cancel, cancelled=lambda: bool(cancelled))
            ctrl_c = run(Recorder({"exit_code": 0, "outputs": {"files": ["/w/a.zip"]}}, KeyboardInterrupt()))
            self.assertEqual(calls, ["dm"])  # the second step never ran
            self.assertEqual(got, ctrl_c)
            self.assertTrue(got.interrupted)

    def test_unreadable_or_invalid_file_is_an_error(self):
        code, _, err, _ = self.go(["check", str(self.dir / "missing.toml")])
        self.assertNotEqual(code, 0)
        self.assertTrue(err)
        for sub in ("check", "run"):
            with self.subTest(f"a flow naming a plugin that is not installed says how to install it: {sub}"):
                store = make_store(self.home)
                del store.by_id["dev.dock.dm"]
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = cli_flow.cmd_flow(store, [sub, str(self.file), *(["url=x"] if sub == "run" else [])],
                                             runner=self.runner, interactive=False, cwd=self.dir)
                self.assertEqual(code, 1)
                self.assertEqual(
                    err.getvalue(),
                    f"dock: flow {sub}: dev.dock.dm is not installed; run: dock plugin install dev.dock.dm\n")
                self.assertEqual(self.runner.calls, [])

    def test_flow_runs_and_checks_a_template_by_name(self):
        # catches: a template name not looked up, a local file not winning, a path-like name reaching the folder
        # lookup, and an uninstalled plugin of a template not stopping the run
        put_template(self.home, "get", TPL)
        put_template(self.home, "gone", GONE)
        with mock.patch.object(paths, "start_of", return_value=self.dir):
            code, _, err, _ = self.go(["run", "--yes", "get", "url=http://x"])
            self.assertEqual((code, [c[:2] for c in self.runner.calls]),
                             (0, [("dev.dock.dm", "dm"), ("dev.dock.unzip", "unzip")]))
            self.assertEqual(self.runner.calls[0][2]["url"], "http://x")
            code, out, _, _ = self.go(["check", "get"])
            self.assertEqual(code, 0)
            self.assertIn("dev.dock.unzip", out)
            (self.dir / "get").write_text(
                '[[steps]]\nplugin = "dev.dock.dm"\ncommand = "dm"\ninputs = { url = "u" }\n', encoding="utf-8")
            code, out, _, _ = self.go(["check", "get"])
            self.assertEqual(code, 0)
            self.assertNotIn("dev.dock.unzip", out)  # the local file, not the template
            for name in ("../x", "nothing"):
                with self.subTest(name):
                    code, _, err, _ = self.go(["check", name])
                    self.assertEqual((code, err), (1, f"dock: flow: no file or template named '{name}'\n"))
            self.runner = Recorder()
            code, _, err, _ = self.go(["run", "--yes", "gone"])
            self.assertEqual(code, 1)
            self.assertEqual(err, "dock: flow run: dev.dock.nope is not installed; run: dock plugin install dev.dock.nope\n")
            self.assertEqual(self.runner.calls, [])

    def test_flow_list_shows_each_template_with_params_and_availability(self):
        # catches: a missing plugin shown as available, params not listed, nothing said without templates
        code, out, _, _ = self.go(["list"])
        self.assertEqual((code, out), (0, "no templates\n"))
        put_template(self.home, "get", TPL)
        put_template(self.home, "gone", GONE)
        code, out, _, _ = self.go(["list"])
        self.assertEqual(code, 0)
        self.assertEqual(out, "get  get a zip\n  params: url (string, required)\n  available\n"
                              "gone  needs a plugin\n  params: none\n  missing: dev.dock.nope\n")

    def test_the_shipped_reel_template_checks_against_the_real_plugin_manifests(self):
        # catches: a typo in templates/reel.toml (plugin id, command, input name, reference or int input)
        store = FakeStore(*(Manifest.load(REPO / "plugins" / n) for n in ("music", "story", "scene", "video")), home=self.home)
        out = io.StringIO()
        with mock.patch.object(templates, "builtin_dir", REAL_BUILTIN), contextlib.redirect_stdout(out):
            self.assertEqual(cli_flow.cmd_flow(store, ["check", "reel"], cwd=self.dir), 0)
        f = flow.load_toml(REPO / "templates" / "reel.toml")
        self.assertEqual(flow.check(f, store, {"topic": "x"}), [])
        for want in ("1080x1920", "max_seconds=180", "scenes=5", "music="):
            self.assertIn(want, out.getvalue())
        self.assertEqual(f.steps[3].inputs["music"], "{steps.1.file}")
        bare = FakeStore(*(Manifest.load(REPO / "plugins" / n) for n in ("story", "scene", "video")), home=self.home)
        self.assertIn("dev.dock.music", " ".join(e.reason for e in flow.check(f, bare, {"topic": "x"})))

    def test_the_shipped_notes_template_checks_against_the_real_plugin_manifests(self):
        # catches: a typo in templates/notes.toml, and a summary made from anything but the transcript of the recording
        store = FakeStore(*(Manifest.load(REPO / "plugins" / n) for n in ("record", "transcribe", "summarize")), home=self.home)
        with mock.patch.object(templates, "builtin_dir", REAL_BUILTIN), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli_flow.cmd_flow(store, ["check", "notes"], cwd=self.dir), 0)
        f = flow.load_toml(REPO / "templates" / "notes.toml")
        self.assertEqual([s.inputs.get("file") for s in f.steps], [None, "{steps.1.file}", "{steps.2.files[0]}"])

    def test_main_dispatches_flow_and_help_lists_it(self):
        with mock.patch.dict(os.environ, {"DOCK_HOME": str(self.dir / "home")}):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                main(["help"])
            self.assertIn("flow run", out.getvalue())
            for line in ("flow resume", "flow runs", "flow rm"):
                self.assertIn(line, out.getvalue())
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(main(["flow"]), 2)


PLANNED = {
    "params": {},
    "steps": [
        {"plugin": "dev.dock.dm", "command": "dm", "inputs": {"url": "http://x", "dir": "{work}"}},
        {"plugin": "dev.dock.unzip", "command": "unzip", "inputs": {"file": "{steps.1.files[0]}"}},
    ],
}


class Do(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dock-do-"))
        self.home = self.dir / "home"
        self.store = make_store(self.home)
        plan = Command(
            "plan", "", [InputSpec("prompt", "string", True), InputSpec("catalog", "string", True)]
        )
        self.store.by_id["dev.dock.brain"] = manifest("dev.dock.brain", [plan], ["llm"])
        patcher = mock.patch.object(
            catalog, "load", return_value=[]
        )  # these tests plan with installed plugins only
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(templates, "builtin_dir", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def go(self, args, planned, answers=(), steps=(), installed=True):
        """`planned`: the brain's result dict, or an exception; the steps' answers follow."""
        if not installed:
            del self.store.by_id["dev.dock.brain"]
        self.runner = Snap(planned, *steps)
        answers = list(answers)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_flow.cmd_do(
                self.store,
                args,
                runner=self.runner,
                interactive=True,
                ask=lambda q: answers.pop(0) if answers else None,
                cwd=self.dir,
            )
        return code, out.getvalue(), err.getvalue()

    def steps_run(self):
        return [c[:2] for c in self.runner.calls[1:]]

    def folders(self):
        return list((self.home / "flows").glob("*"))

    def test_a_brain_that_gives_no_usable_flow_starts_nothing_and_leaves_no_folder(self):
        bad = {"steps": [{"plugin": "dev.dock.dm", "command": "dm", "bogus": 1}]}
        cases = {
            "exit 1": {"exit_code": 1},
            "missing flow": {"exit_code": 0},
            "malformed": {"exit_code": 0, "flow": bad},
            "17 steps": {"exit_code": 0, "flow": {"steps": [PLANNED["steps"][0]] * 17}},
            "required param": {
                "exit_code": 0,
                "flow": {**PLANNED, "params": {"u": {"type": "string", "required": True}}},
            },
            "unknown plugin": {"exit_code": 0, "flow": {"steps": [{"plugin": "no.such", "command": "x"}]}},
            "plugin error": PluginError("brain crashed"),
            "manifest error": ManifestError("no container runtime"),
            "brain as a step": {
                "exit_code": 0,
                "flow": {
                    "steps": [
                        {
                            "plugin": "dev.dock.brain",
                            "command": "plan",
                            "inputs": {"prompt": "x", "catalog": "y"},
                        }
                    ]
                },
            },
        }
        for name, planned in cases.items():
            with self.subTest(name):
                code, _, err = self.go(["x"], planned, ["y"])
                self.assertEqual(code, 1)
                # a plan that names a plugin that is not installed gets the install message instead
                self.assertRegex(err, "brain could not make a flow|no.such is not installed; run: dock plugin install")
                self.assertEqual(self.steps_run(), [])
        self.assertEqual(self.folders(), [])  # only catalog.json was in it

    def test_the_brain_may_answer_with_an_available_template(self):
        # catches: params not passed on, an unavailable or unknown template used, template+steps accepted, and
        # unavailable templates (or none) in catalog.json
        put_template(self.home, "get", TPL)
        put_template(self.home, "gone", GONE)
        done = ({"exit_code": 0, "outputs": {"files": ["/w/a.zip"]}}, {"exit_code": 0})
        answer = {"exit_code": 0, "flow": {"template": "get", "params": {"url": "http://x"}}}
        code, _, err = self.go(["--yes", "get a zip"], answer, steps=done)
        self.assertEqual((code, self.steps_run()), (0, [("dev.dock.dm", "dm"), ("dev.dock.unzip", "unzip")]))
        self.assertEqual(self.runner.calls[1][2]["url"], "http://x")
        self.assertIn("url=http://x", err)  # the approval shows the brain's param value
        put_template(self.home, "brainy", TPL.replace('plugin = "dev.dock.unzip"', 'plugin = "dev.dock.brain"'))
        seen = self.runner.catalog
        assert seen is not None
        self.assertEqual([t["name"] for t in seen["templates"]], ["get"])  # no brain-step template
        self.assertEqual(seen["templates"], [{
            "name": "get", "description": "get a zip", "keywords": ["zip"],
            "params": {"url": {"type": "string", "required": True}}}])
        bad = {"unknown": {"template": "nope", "params": {}}, "unavailable": {"template": "gone", "params": {}},
               "missing param": {"template": "get", "params": {}},
               "wrong type": {"template": "get", "params": {"url": 3}},
               "unknown param": {"template": "get", "params": {"url": "u", "zzz": "1"}},
               "template and steps": {"template": "get", "params": {"url": "u"}, "steps": PLANNED["steps"]},
               "brain step": {"template": "brainy", "params": {"url": "u"}}}
        for name, flow_answer in bad.items():
            with self.subTest(name):
                code, _, err = self.go(["--yes", "get a zip"], {"exit_code": 0, "flow": flow_answer}, steps=done)
                self.assertEqual(code, 1)
                self.assertIn("dock: do: brain could not make a flow: ", err)
                self.assertEqual(self.steps_run(), [])

    def test_a_plugin_whose_manifest_does_not_load_is_left_out_of_the_plan(self):
        # catches: one bad manifest stops every plan, is skipped without a word, or its templates are still offered
        put_template(self.home, "get", TPL)
        get = self.store.get

        def load(plugin_id, any_api=False):
            if plugin_id == "dev.dock.unzip":
                raise ManifestError("plugin.toml: command 'unzip': ui: must be a table")
            return get(plugin_id, any_api)

        self.store.get = load
        code, _, err = self.go(["--yes", "get it"], {"exit_code": 0, "flow": DM_PLAN})
        self.assertEqual((code, self.steps_run()), (0, [("dev.dock.dm", "dm")]), err)
        self.assertIn("dock: do: dev.dock.unzip is left out: plugin.toml: command 'unzip': ui: must be a table\n", err)
        seen = self.runner.catalog
        assert seen is not None
        self.assertEqual(([p["id"] for p in seen["plugins"]], seen["templates"]), (["dev.dock.dm"], []))

    def test_usage(self):
        self.assertEqual(self.go([], {})[0], 2)
        self.assertEqual(self.go(["a", "b"], {})[0], 2)
        self.assertEqual(self.go(["--bogus", "a"], {})[0], 2)


def write_dm_folder(root: Path, version: str = "1.0") -> Path:
    """A real plugin folder for dev.dock.dm asking for network and fs:write:cwd."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "plugin.toml").write_text(
        f'id = "dev.dock.dm"\nversion = "{version}"\napi_version = "2"\ndescription = "dm"\n\n'
        '[run]\ncontainer = { cmd = "python3", args = ["/plugin/main.py"] }\n\n'
        '[capabilities]\npermissions = ["network", "fs:write:cwd"]\n\n'
        '[[commands]]\nname = "dm"\nsummary = "Download"\n'
        'inputs = [{ name = "url", type = "string", required = true }, { name = "dir", type = "string" }]\n',
        encoding="utf-8",
    )
    (root / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    return root


DM_STEP = {"plugin": "dev.dock.dm", "command": "dm", "inputs": {"url": "http://x"}}
DM_PLAN = {"params": {}, "steps": [DM_STEP]}


class Available(unittest.TestCase):
    """dock do with a plugin that is in the catalog but not installed (dev.dock.dm here)."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="dock-avail-"))
        self.home = self.dir / "home"
        self.store = make_store(self.home)
        self.store.by_id.pop("dev.dock.dm")
        self.src = write_dm_folder(self.dir / "catalog" / "dm")
        self.dm = Manifest.load(self.src)
        self.store.by_id["dev.dock.brain"] = manifest(
            "dev.dock.brain",
            [
                Command(
                    "plan", "", [InputSpec("prompt", "string", True), InputSpec("catalog", "string", True)]
                )
            ],
            ["network"],
        )
        self.store.install = mock.Mock()
        self.catalog = [
            catalog.Available(self.dm, self.src),
            catalog.Available(manifest("dev.dock.brain", []), Path("/repo/plugins/brain")),
        ]
        patcher = mock.patch.object(catalog, "load", side_effect=lambda store: self.catalog)
        patcher.start()
        self.addCleanup(patcher.stop)

    def go(self, args, planned=None, answers=(), interactive=True, steps=({"exit_code": 0},)):
        self.runner = Snap({"exit_code": 0, "flow": DM_PLAN} if planned is None else planned, *steps)
        answers = list(answers)
        self.asked = []

        def ask(q):
            self.asked.append(q)
            return answers.pop(0) if answers else None

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli_flow.cmd_do(
                self.store, args, runner=self.runner, interactive=interactive, ask=ask, cwd=self.dir
            )
        return code, out.getvalue(), err.getvalue()

    def steps_run(self):
        return [c[:2] for c in self.runner.calls[1:]]

    def test_a_plan_with_a_missing_plugin_installs_nothing_and_runs_nothing(self):
        # catches: installing (or asking) for a plugin that is only in the catalog; catalog-only ids or an
        # `installed` key reaching the brain
        msg = "dock: do: dev.dock.dm is not installed; run: dock plugin install dev.dock.dm"
        for name, args, answers, tty in (("interactive y", ["get it"], ["y"], True),
                                         ("--yes", ["--yes", "get it"], [], True), ("non-tty", ["get it"], [], False)):
            with self.subTest(name):
                code, _, err = self.go(args, answers=answers, interactive=tty)
                self.assertEqual(code, 1)
                self.assertIn(msg, err)
                self.assertNotIn("installed if you answer y", err)
                self.store.install.assert_not_called()
                self.assertEqual((self.steps_run(), self.asked), ([], []))
                self.assertEqual(list((self.home / "flows").glob("*")), [])
                catalog = self.runner.catalog
                assert catalog is not None
                plugins = catalog["plugins"]
                self.assertEqual([p["id"] for p in plugins], ["dev.dock.unzip"])
                self.assertEqual(sorted(plugins[0]), ["commands", "description", "id", "permissions"])


class Snap(Recorder):
    """A Recorder that keeps the catalog.json the brain was handed (the work folder is removed afterwards)."""

    catalog = None

    def __call__(self, plugin_id, command, inputs):
        if inputs and "catalog" in inputs:
            self.catalog = json.loads(Path(inputs["catalog"]).read_text(encoding="utf-8"))
        return super().__call__(plugin_id, command, inputs)


if __name__ == "__main__":
    unittest.main()
