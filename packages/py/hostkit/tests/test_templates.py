"""Flow templates: built-in and user folders, override, skipping bad files, name safety. No Docker needed."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from hostkit import flow, templates
from hostkit.manifest import Manifest
from test_flow import FakeStore, make_store


def body(desc, plugin="dev.dock.dm"):
    return (
        f'[template]\ndescription = "{desc}"\n\n[[steps]]\nplugin = "{plugin}"\ncommand = "dm"\n'
        'inputs = { url = "u" }\n'
    )


class TemplateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dock-tpl-"))
        self.store = make_store(home=self.tmp / "home")
        self.user = self.tmp / "home" / "templates"
        self.user.mkdir(parents=True)
        self.builtin = self.tmp / "builtin"
        self.builtin.mkdir()
        self.warnings: list[str] = []
        real = templates.builtin_dir
        templates.builtin_dir = lambda here=None: self.builtin
        self.addCleanup(setattr, templates, "builtin_dir", real)

    def load(self):
        return templates.load_all(self.store, self.warnings.append)

    def test_user_overrides_builtin_and_bad_files_warn(self):
        (self.builtin / "a.toml").write_text(body("builtin a"))
        (self.builtin / "b.toml").write_text(body("builtin b"))
        (self.user / "a.toml").write_text(body("user a"))
        (self.user / "broken.toml").write_text("not [toml")
        (self.user / "plain.toml").write_text('[[steps]]\nplugin = "p"\ncommand = "c"\n')
        found = self.load()
        self.assertEqual(sorted(found), ["a", "b"])
        self.assertEqual(found["a"].flow.template["description"], "user a")
        self.assertEqual(found["a"].path, self.user / "a.toml")
        self.assertEqual(len(self.warnings), 2)
        self.assertTrue(any(w.startswith("template broken: ") for w in self.warnings))
        self.assertTrue(any(w.startswith("template plain: ") for w in self.warnings))

    def test_only_toml_files_with_valid_names_directly_in_the_folder(self):
        (self.user / "ok.toml").write_text(body("ok"))
        (self.user / "notes.txt").write_text(body("txt"))
        (self.user / ".hidden.toml").write_text(body("hidden"))
        (self.user / "sub").mkdir()
        (self.user / "sub" / "deep.toml").write_text(body("deep"))
        self.assertEqual(sorted(self.load()), ["ok"])
        self.assertEqual(self.warnings, [])

    def test_symlink_outside_the_folder_is_skipped(self):
        outside = self.tmp / "outside.toml"
        outside.write_text(body("out"))
        os.symlink(outside, self.user / "out.toml")
        (self.user / "inside.toml").write_text(body("in"))
        os.symlink(self.user / "inside.toml", self.user / "alias.toml")
        self.assertEqual(sorted(self.load()), ["alias", "inside"])

    def test_find_refuses_paths_and_missing_lists_uninstalled_plugins(self):
        (self.user / "x.toml").write_text(body("x", "dev.dock.nope"))
        (self.tmp / "home" / "x.toml").write_text(body("x"))
        self.assertIsNone(templates.find(self.store, "../x", self.warnings.append))
        self.assertIsNone(templates.find(self.store, "nothing", self.warnings.append))
        t = templates.find(self.store, "x", self.warnings.append)
        self.assertEqual(templates.missing(t, self.store), ["dev.dock.nope"])
        two = body("x", "dev.dock.nope") + '\n[[steps]]\nplugin = "dev.dock.nope"\ncommand = "c"\n'
        two += '\n[[steps]]\nplugin = "dev.dock.dm"\ncommand = "dm"\n'
        (self.user / "y.toml").write_text(two)
        y = templates.find(self.store, "y", self.warnings.append)
        self.assertEqual(templates.missing(y, self.store), ["dev.dock.nope"])
        # the shipped reel: music is step 1 and feeds video; without the music plugin it is reported missing
        repo = ROOT.parents[2]
        templates.builtin_dir = lambda here=None: repo / "templates"
        manifests = [Manifest.load(repo / "plugins" / n) for n in ("music", "story", "scene", "video")]
        reel = templates.find(FakeStore(*manifests, home=self.tmp / "home"), "reel", self.warnings.append)
        self.assertEqual([s.plugin for s in reel.flow.steps][:2], ["dev.dock.music", "dev.dock.story"])
        self.assertEqual(reel.flow.steps[3].inputs["music"], "{steps.1.file}")
        self.assertEqual(
            flow.check(reel.flow, FakeStore(*manifests, home=self.tmp / "home"), {"topic": "x"}), []
        )
        self.assertEqual(
            templates.missing(reel, FakeStore(*manifests[1:], home=self.tmp / "home")), ["dev.dock.music"]
        )

    def test_find_does_not_warn_about_an_unrelated_broken_file(self):
        (self.user / "broken.toml").write_text("not [toml")
        (self.user / "x.toml").write_text(body("x"))
        (self.builtin / "bad.toml").write_text("not [toml")
        self.assertIsNotNone(templates.find(self.store, "x", self.warnings.append))
        self.assertIsNone(templates.find(self.store, "nothing", self.warnings.append))
        self.assertEqual(self.warnings, [])
        self.assertIsNone(templates.find(self.store, "broken", self.warnings.append))
        self.assertEqual(len(self.warnings), 1)

    def test_missing_dirs_mean_no_templates(self):
        self.builtin.rmdir()
        self.user.rmdir()
        self.assertEqual(self.load(), {})


if __name__ == "__main__":
    unittest.main()
