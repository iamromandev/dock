"""App caches and logs: which entries are offered, and when one is in use."""

import dataclasses
import os
import plistlib

import apps
import guard
import inuse
from inuse import Usage
from rig import fill, scan

FREE = Usage(frozenset(), frozenset(), "")


def running(*ids, names=()):
    return Usage(frozenset(), frozenset(ids), "", frozenset(names))


def test_the_entries_are_listed_without_apples_and_other_categories_and_none_is_selected(home):
    caches, logs = home / "Library/Caches", home / "Library/Logs"
    for name in ("com.example.app", "com.apple.Safari", "CloudKit", "Homebrew"):
        fill(caches / name, 10)
    (caches / "linked").symlink_to(fill(home / "outside", 10))
    fill(logs / "Example", 9_000)
    (logs / "example.log").write_text("x")
    fill(logs / "DiagnosticReports", 10)
    found, items = scan(home, FREE, lambda s: s.start(["apps", "logs"]))
    assert [(i["category"], i["name"], i["path"], i["state"], i["reason"]) for i in found["items"]] == [
        ("logs", "Example", str(logs / "Example"), "not selected", None),
        ("apps", "com.example.app", str(caches / "com.example.app"), "not selected", None),
        ("logs", "example.log", str(logs / "example.log"), "not selected", None),
    ]
    assert found["skipped"] == []
    assert [guard.check(i, home, os.getuid(), lambda with_apps: FREE) for i in items] == [None] * 3
    assert scan(home, FREE, lambda s: s.start(["brew"]))[0]["items"][0]["name"] == "Homebrew"


def test_a_cache_folder_that_cannot_be_listed_is_reported(home):
    fill(home / "Library/Logs/Example", 10)
    (home / "Library/Caches").symlink_to(fill(home / "outside", 10))
    found, _ = scan(home, FREE, lambda s: s.start(["apps", "logs"]))
    assert [i["name"] for i in found["items"]] == ["Example"]
    assert found["skipped"] == [{"path": str(home / "Library/Caches"), "reason": "reached through a symbolic link"}]


def test_apples_entries_are_known_by_rule_or_by_name():
    for name in ("com.apple.Safari", "COM.APPLE.bird", "com.apple", "group.com.apple.notes", "cloudkit", "GeoServices",
                 "GameKit", "FamilyCircle", "SiriTTS", ".DS_Store", "homebrew"):
        assert not apps.listed("apps", name), name
    for name in ("com.example.apple", "com.applet.x", "Slack", "INSTALLATION"):
        assert apps.listed("apps", name), name
    assert apps.listed("logs", "Homebrew")  # only the cache belongs to another category
    assert not apps.listed("logs", "DiagnosticReports")


CASES = [  # an entry, what runs, and the reason to leave the entry alone
    ("com.example.app", running("com.example.app"), "in use by com.example.app"),
    ("com.example.app.ShipIt", running("com.Example.App"), "in use by com.Example.App"),
    ("com.example.app", running("com.example.app.helper"), "in use by com.example.app.helper"),
    ("com.example.app", running("com.example.application"), None),
    ("JetBrains", running("com.jetbrains.intellij"), "in use by com.jetbrains.intellij"),
    ("Code", running("com.microsoft.VSCode", names=["code"]), "in use by code"),
    ("com.example.app", Usage(frozenset(), None, ""), "cannot check what is in use"),
]


def test_an_entry_is_in_use_while_its_app_runs_or_when_that_is_not_known(home):
    for name, usage, reason in CASES:
        path = fill(home / "Library/Caches" / name, 10)
        _, (item,) = scan(home, FREE, lambda s: s.start(["apps"]))
        assert guard.check(item, home, os.getuid(), lambda with_apps: usage if with_apps else FREE) == reason, name
        found, _ = scan(home, usage, lambda s: s.start(["apps"]))
        assert [(i["state"], i["reason"]) for i in found["items"]] == [("in use" if reason else "not selected", reason)]
        path.rename(home / f"done-{len(list(home.iterdir()))}")


def test_only_what_the_scan_would_list_passes_the_check(home):
    caches = home / "Library/Caches"
    fill(caches / "com.example.app/inner", 10)
    _, (item,) = scan(home, FREE, lambda s: s.start(["apps"]))
    for path in (caches, fill(caches / "com.apple.Safari"), fill(caches / "Homebrew"), caches / "com.example.app/inner",
                 fill(home / "Library/Logs/x"), fill(home / "Library/Caches2/x")):
        for name in (path.name, item.name):
            info = path.lstat()
            other = dataclasses.replace(item, path=path, name=name, inode=info.st_ino)
            assert guard.check(other, home, os.getuid(), lambda with_apps: FREE) == "not a place that can be cleaned"


def test_the_names_of_running_apps_come_with_their_ids(tools, tmp_path):
    tools.run_app(tmp_path / "Slack.app", plistlib.dumps({"CFBundleIdentifier": "com.tinyspeck.slackmacgap"}))
    usage = inuse.snapshot(os.getuid(), tools.lsof, tools.ps, tools.mount)
    assert usage.reason("/x", entry="Slack") == "in use by Slack"
