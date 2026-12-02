"""`dock plugin update`: version parsing, the catalog check, Store.update and the CLI.

Helpers come from test_catalog (imported as a module so unittest does not collect its classes twice).
"""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import test_catalog as tc
from test_server import SERVE, ServerCase, dead
from hostkit import catalog, server
from hostkit.manifest import Manifest, ManifestError

PID = "dev.t.p"
PID_S = "dev.t.radio"


class CheckUpdates(tc.TmpCase):
    def put(self, folder, version, pid=PID):
        return tc.make_plugin(self.cat / folder, "p", pid, version)

    def check(self, ids=(), store=None):
        warnings = []
        result = catalog.check_updates(store or self.store(), list(ids), warn=warnings.append)
        return result, warnings

    def setUp(self):
        super().setUp()
        self.catalog_config(self.cat / "a", self.cat / "b")

    def install(self, version, pid=PID):
        store = self.store()
        store.install(tc.make_plugin(self.tmp / "src", "p", pid, version))
        return store

    def test_tie_on_highest_names_every_folder(self):
        self.install("0.1.0")
        a, b = self.put("a", "0.2.0"), self.put("b", "0.2.0")
        (c,), _ = self.check()
        self.assertEqual(c.status, "error")
        self.assertIn(str(a), c.message)
        self.assertIn(str(b), c.message)

    def test_huge_catalog_version_is_skipped_with_a_warning(self):
        self.install("0.1.0")
        self.put("a", "1" + "0" * 5000)
        self.put("b", "0.2.0")
        (c,), warnings = self.check()
        self.assertEqual((c.status, c.new), ("update", "0.2.0"))
        self.assertEqual(len(warnings), 1)
        self.assertIn("is not dotted numbers", warnings[0])

    def test_unparsable_installed_version_is_skipped_or_an_error_when_named(self):
        self.install("dev")
        self.put("a", "0.2.0")
        result, _ = self.check()
        self.assertEqual([c.status for c in result], ["skip"])
        self.assertIn("dev", result[0].message)
        result, _ = self.check([PID])
        self.assertEqual([c.status for c in result], ["error"])


class StoreUpdate(tc.TmpCase):
    def setUp(self):
        super().setUp()
        self.store_ = self.store()
        self.store_.install(tc.make_plugin(self.tmp / "old", "p", PID, "0.1.0"))
        self.new = tc.make_plugin(self.tmp / "new", "p", PID, "0.2.0")

    def test_failed_copy_leaves_index_and_old_folder(self):
        outside = self.tmp / "secret"
        outside.write_text("x")
        (self.new / "link").symlink_to(outside)
        before = self.store_.index()
        with self.assertRaises(ManifestError):
            self.store_.update(PID, self.new)
        self.assertEqual(self.store_.index(), before)
        self.assertTrue((self.store_.plugin_dir / PID / "0.1.0" / "plugin.toml").is_file())

    def test_unloadable_old_manifest_warns_the_image_stays(self):
        # bug: the notice text drifts from the one users see ("could read" for "could not read")
        old = self.store_.plugin_dir / PID / "0.1.0"
        (old / "plugin.toml").write_text("not [ toml")
        try:
            Manifest.load(old, any_api=True)
        except ManifestError as e:
            why = e
        seen = []
        self.store_.notice = seen.append
        with mock.patch("hostkit.isolation.forget_image"):
            self.store_.update(PID, self.new)
        self.assertEqual(seen, [f"dock: old image dock/{PID}:0.1.0 was not removed: "
                                f"could not read the old manifest ({why})"])

    def test_changed_server_args_clear_the_grant_unless_approved_again(self):
        # bug: an update keeps the old approval for a new command line
        def with_server(parent, args, version):
            root = tc.make_plugin(parent, "s", PID, version)
            with (root / "plugin.toml").open("a") as f:
                f.write(f'\n[server]\ncmd = "serve"\nargs = {args}\nport = 2000\n')
            return root

        store = self.store()
        store.install(with_server(self.tmp / "a", '["one"]', "0.3.0"), server_granted=True)
        self.assertTrue(store.server_granted(store.get(PID)))
        with mock.patch("hostkit.isolation.forget_image"):
            store.update(PID, with_server(self.tmp / "b", '["two"]', "0.4.0"))
            self.assertFalse(store.server_granted(store.get(PID)))
            store.update(PID, with_server(self.tmp / "c", '["three"]', "0.5.0"), server_granted=True)
        self.assertTrue(store.server_granted(store.get(PID)))


class StoreStopsServers(ServerCase):
    """The server dock started for a plugin goes when the plugin is removed or its [server] is changed or unapproved."""

    def started(self):
        self.ensure(self.store.get(PID_S))
        (entry,) = server.running(self.store)
        return entry["pid"]

    def test_remove_stops_the_recorded_server(self):
        # bug: removing a plugin leaves its server running from a deleted folder
        self.plugin()
        pid = self.started()
        with mock.patch("hostkit.isolation.forget_image"):
            self.store.remove(PID_S)
        self.assertTrue(dead(pid))
        self.assertEqual(server.running(self.store), [])

    def test_update_stops_it_only_when_the_server_changed_or_the_grant_went(self):
        # bug: an update keeps running the old command line, or restarts a server it did not change
        self.plugin()
        pid = self.started()
        args = [str(SERVE), str(self.port), "ok"]
        with mock.patch("hostkit.isolation.forget_image"):
            self.store.update(PID_S, self.folder(args=args, version="0.2.0"), server_granted=True)
            self.assertFalse(dead(pid))  # same server, still approved
            self.store.update(PID_S, self.folder(args=args, version="0.3.0"), server_granted=False)
            self.assertTrue(dead(pid))  # approval dropped
            self.store.install(self.folder(args=args, version="0.3.0"), server_granted=True)
            pid = self.started()
            self.store.update(PID_S, self.folder(args=[*args, "x"], version="0.4.0"), server_granted=True)
            self.assertTrue(dead(pid))  # another command line


def tree(home):
    """Every path under home with its mtime: equal before and after means nothing was written."""
    return sorted((str(p.relative_to(home)), p.lstat().st_mtime_ns) for p in Path(home).rglob("*"))


if __name__ == "__main__":
    unittest.main()
