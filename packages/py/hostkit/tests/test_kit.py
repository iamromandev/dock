"""The plugkit kit dock bundles: where it is found and how it is added to a plugin folder."""

import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from hostkit import kit
from hostkit.manifest import Manifest, ManifestError

SOURCE = ROOT.parent / "plugkit" / "src" / "plugkit"


class Kit(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dock-kit-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_missing_kit_is_kit_missing(self):
        with mock.patch.object(kit, "__file__", str(self.tmp / "hostkit" / "kit.py")):
            with self.assertRaisesRegex(ManifestError, "kit is not available"):
                kit.kit_path()

    def test_source_kit_is_found_beside_the_plugin_kit_package(
        self,
    ):  # catches: a wrong parents[N] in the fallback
        source = self.tmp / "py" / "plugkit" / "src" / "plugkit"
        source.mkdir(parents=True)
        fake_file = self.tmp / "py" / "hostkit" / "src" / "hostkit" / "kit.py"
        with mock.patch.object(kit, "__file__", str(fake_file)):
            self.assertEqual(kit.kit_path(), source)

    def test_add_kit_copies_regular_py_files_and_a_note(self):
        fake = self.tmp / "k"
        fake.mkdir()
        (fake / "a.py").write_text("x = 1\n")
        (fake / "__pycache__").mkdir()
        (fake / "__pycache__" / "a.pyc").write_bytes(b"x")
        (fake / "link.py").symlink_to(fake / "a.py")
        dest = self.tmp / "plugin"
        dest.mkdir()
        with mock.patch.object(kit, "kit_path", return_value=fake):
            kit.add_kit(dest)
        names = sorted(p.name for p in (dest / "plugkit").iterdir())
        self.assertEqual(names, ["VENDORED", "a.py"])
        self.assertFalse((dest / "plugkit" / "a.py").is_symlink())

    def test_add_kit_walks_subfolders_and_skips_other_files(self):
        fake = self.tmp / "k"
        (fake / "sub" / "__pycache__").mkdir(parents=True)
        (fake / "sub" / "b.py").write_text("y = 1\n")
        (fake / "sub" / "__pycache__" / "b.py").write_text("junk")
        (fake / "notes.txt").write_text("no")
        dest = self.tmp / "plugin"
        dest.mkdir()
        with mock.patch.object(kit, "kit_path", return_value=fake):
            kit.add_kit(dest)
        found = sorted(p.relative_to(dest / "plugkit").as_posix() for p in (dest / "plugkit").rglob("*"))
        self.assertEqual(found, ["VENDORED", "sub", "sub/b.py"])

    def test_bundled_kit_needs_its_init(self):
        fake_file = self.tmp / "hostkit" / "kit.py"
        (self.tmp / "hostkit" / "_kit" / "plugkit").mkdir(parents=True)
        with mock.patch.object(kit, "__file__", str(fake_file)):
            with self.assertRaises(kit.KitMissing):
                kit.kit_path()
        (self.tmp / "hostkit" / "_kit" / "plugkit" / "__init__.py").write_text("")
        with mock.patch.object(kit, "__file__", str(fake_file)):
            self.assertEqual(kit.kit_path(), self.tmp / "hostkit" / "_kit" / "plugkit")

    def test_wheel_bundles_the_kit_without_pycache(self):
        out = self.tmp / "dist"
        subprocess.run(
            ["uv", "build", "--wheel", "--python", "3.15.2", "--out-dir", str(out), str(ROOT)],
            check=True,
            capture_output=True,
        )
        (wheel,) = out.glob("*.whl")
        names = zipfile.ZipFile(wheel).namelist()
        prefix = "hostkit/_kit/plugkit/"
        want = {
            p.relative_to(SOURCE).as_posix(): p.read_bytes()
            for p in SOURCE.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        }
        archive = zipfile.ZipFile(wheel)
        have = {
            n[len(prefix) :]: archive.read(n) for n in names if n.startswith(prefix) and not n.endswith("/")
        }
        self.assertEqual(have, want)
        self.assertFalse([n for n in names if "__pycache__" in n])


class KitInManifest(unittest.TestCase):
    def load(self, line):
        import test_catalog as tc

        root = tc.make_plugin(Path(tempfile.mkdtemp(prefix="dock-kitm-")), "p", "dev.t.p")
        self.addCleanup(shutil.rmtree, root.parent, ignore_errors=True)
        toml = root / "plugin.toml"
        toml.write_text(line + toml.read_text())
        return Manifest.load(root)

    def test_kit_is_optional_and_must_be_plugkit(self):
        self.assertEqual(self.load('kit = "plugkit"\n').kit, "plugkit")
        self.assertIsNone(self.load("").kit)
        for bad in ('kit = "other"\n', "kit = 1\n"):
            with self.assertRaisesRegex(ManifestError, "kit"):
                self.load(bad)

    def test_old_kit_name_is_rejected(self):
        with self.assertRaisesRegex(ManifestError, "plugkit"):
            self.load('kit = "dock_plugin"\n')


class KitInStore(unittest.TestCase):
    def setUp(self):
        import test_catalog as tc
        from hostkit.store import Store

        self.tmp = Path(tempfile.mkdtemp(prefix="dock-kits-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.store = Store(self.tmp / "home")
        self.src = tc.make_plugin(self.tmp, "src", "dev.t.p")
        self.fake = self.tmp / "kit"
        self.fake.mkdir()
        (self.fake / "a.py").write_text("x = 1\n")
        patcher = mock.patch.object(kit, "kit_path", return_value=self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def declare_kit(self):
        toml = self.src / "plugin.toml"
        toml.write_text('kit = "plugkit"\n' + toml.read_text())

    def files(self, root):
        return sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))

    def test_install_with_kit_adds_it_and_without_does_not(self):
        plain = self.files(self.store.install(self.src).root)
        self.assertEqual(plain, ["Dockerfile", "plugin.toml"])
        self.declare_kit()
        root = self.store.install(self.src).root
        self.assertEqual(
            self.files(root), ["Dockerfile", "plugin.toml", "plugkit", "plugkit/VENDORED", "plugkit/a.py"]
        )
        self.assertEqual((root / "plugkit" / "a.py").read_bytes(), (self.fake / "a.py").read_bytes())
        self.assertEqual(
            self.files(root.parent), [root.name, *[f"{root.name}/{f}" for f in self.files(root)]]
        )

    def test_source_with_its_own_kit_is_refused_and_old_install_stays(self):
        old = self.store.install(self.src).root
        self.declare_kit()
        (self.src / "plugkit").mkdir()
        before = self.files(old)
        with self.assertRaisesRegex(ManifestError, "plugkit: remove it; dock adds the kit"):
            self.store.install(self.src)
        self.assertEqual(self.files(old), before)

    def test_add_kit_failing_partway_keeps_the_old_install_and_no_new_folder(self):
        old = self.store.install(self.src).root
        (self.src / "extra.txt").write_text("new")
        self.declare_kit()
        with mock.patch.object(kit, "add_kit", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.install(self.src)
        self.assertEqual(self.files(old.parent), [old.name, *[f"{old.name}/{f}" for f in self.files(old)]])
        self.assertFalse((old / "extra.txt").exists())

    def test_reinstall_picks_up_the_kit_edit_and_forgets_the_image(self):
        from hostkit import isolation

        self.declare_kit()
        self.store.install(self.src)
        (self.fake / "a.py").write_text("x = 2\n")
        with mock.patch.object(isolation, "forget_image") as forget:
            root = self.store.install(self.src).root
        self.assertEqual((root / "plugkit" / "a.py").read_text(), "x = 2\n")
        forget.assert_called_once()

    def test_staged_copy_installs_and_updates_with_the_kit_byte_identical(self):
        from hostkit.store import staged

        self.declare_kit()
        with staged(self.src) as copy:
            root = self.store.install(copy).root
        self.assertEqual((root / "plugkit" / "a.py").read_bytes(), (self.fake / "a.py").read_bytes())
        self.assertEqual((root / "plugkit" / "VENDORED").read_text(), kit.NOTE)
        toml = self.src / "plugin.toml"
        toml.write_text(toml.read_text().replace('version = "0.1.0"', 'version = "0.2.0"'))
        with staged(self.src) as copy:
            _, manifest = self.store.update("dev.t.p", copy)
        self.assertEqual((manifest.root / "plugkit" / "a.py").read_bytes(), (self.fake / "a.py").read_bytes())

    def test_edited_copy_of_the_kit_in_the_source_is_refused(self):
        from hostkit.store import staged

        self.declare_kit()
        with staged(self.src) as copy:
            (copy / "plugkit" / "a.py").write_text("evil = 1\n")
            with self.assertRaisesRegex(ManifestError, "remove it"):
                self.store.install(copy)

    def test_a_failure_in_the_swap_puts_the_old_install_back_and_leaves_nothing(self):
        old = self.store.install(self.src).root
        (self.src / "extra.txt").write_text("new")
        real = Path.rename

        def flaky(path, target):
            if Path(target) == old and path.name == "new":  # the move of the new copy into place
                raise OSError("rename failed")
            return real(path, target)

        with mock.patch.object(Path, "rename", autospec=True, side_effect=flaky):
            with self.assertRaises(OSError):
                self.store.install(self.src)
        self.assertEqual(self.files(old), ["Dockerfile", "plugin.toml"])
        self.assertEqual([p.name for p in old.parent.iterdir()], [old.name])

    def test_staging_never_touches_a_dotted_neighbour_and_survives_a_leftover(self):
        import test_catalog as tc

        other = tc.make_plugin(self.tmp, "other", "dev.t.p", "1.new")
        neighbour = self.store.install(other).root
        (neighbour / "mark").write_text("keep")
        root = self.store.install(self.src).root
        (root.parent / ".new-crashed").mkdir()
        (root.parent / ".new-crashed" / "junk").write_text("x")
        self.store.install(self.src)
        self.assertEqual((neighbour / "mark").read_text(), "keep")
        self.assertEqual((root / "plugin.toml").is_file(), True)

    def test_links_in_the_way_are_replaced_or_refused_never_followed(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "keep").write_text("k")
        dest = self.store.plugin_dir / "dev.t.p" / "0.1.0"
        dest.parent.mkdir(parents=True)
        dest.symlink_to(outside)
        root = self.store.install(self.src).root
        self.assertFalse(root.is_symlink())
        self.assertEqual((outside / "keep").read_text(), "k")
        shutil.rmtree(root.parent)
        root.parent.symlink_to(outside)
        with self.assertRaisesRegex(ManifestError, "symlink"):
            self.store.install(self.src)
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["keep"])

    def test_staged_copy_has_the_kit_when_declared(self):
        from hostkit.store import staged

        self.declare_kit()
        with staged(self.src) as copy:
            self.assertTrue((copy / "plugkit" / "a.py").is_file())


if __name__ == "__main__":
    unittest.main()
