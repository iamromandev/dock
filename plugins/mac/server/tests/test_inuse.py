"""Which folders a running program or app uses."""

import os
import plistlib
import shutil
import subprocess
import sys

import pytest

import inuse
from rig import script

CANNOT = "cannot check what is in use"


def snapshot(tools, **change):
    return inuse.snapshot(os.getuid(), **({"lsof": tools.lsof, "ps": tools.ps, "mount": tools.mount} | change))


PRINTED = [  # a folder, and how lsof may print a file in it
    ("/Users/me/.cache/uv", "/Users/me/.cache/uv"),
    ("/Users/me/.cache/uv", "/Users/me/.cache/uv/a/b"),
    ("/Users/me/.cache/uv", "/users/ME/.cache/uv/a"),  # the disk does not tell upper from lower case
    ("/Users/me/.cache/uv", "/System/Volumes/Data/Users/me/.cache/uv/a"),
    ("/Users/zoé/.konan", r"/Users/zo\xc3\xa9/.konan/a"),
    ("/Users/zoé/.konan", r"/Users/zoe\xcc\x81/.konan/a"),  # the same letter in two characters
    ("/Users/me/a\\b\nc\x01", r"/Users/me/a\\b\nc^A"),
]


def test_a_program_with_a_file_in_the_folder_uses_it(tools):
    for path, printed in PRINTED:
        tools.opened.write_text("")
        tools.open(printed)
        assert snapshot(tools).reason(path) == "in use by uv", printed


def test_a_file_beside_the_folder_or_opened_by_the_helper_itself_does_not_count(tools):
    tools.open("/Users/me/.cache/uv2/a")
    tools.open("/Users/me/.cache")
    tools.open("/Users/me/.cache/uv/a", program="python", pid=os.getpid())
    assert snapshot(tools).reason("/Users/me/.cache/uv") is None


@pytest.mark.parametrize("body", [
    "exit 0",
    "printf 'p1\\ncother\\nfcwd\\nn/\\n'",
    "printf 'p%s\\ncpython\\nfcwd\\nn/\\n' $PPID; kill -9 $$",
    "printf 'p%s\\ncpython\\nfcwd\\nn/\\n' $PPID; exec sleep 60",
    None,
], ids=["nothing", "not the helper", "killed", "too slow", "no such program"])
def test_everything_counts_as_in_use_when_lsof_cannot_be_trusted(tools, tmp_path, body):
    lsof = script(tmp_path / "bad", body) if body else str(tmp_path / "none")
    assert snapshot(tools, lsof=lsof, timeout=0.5 if body and "sleep" in body else 30).reason("/Users/me/.cache/uv") == CANNOT


def test_a_running_app_is_known_by_its_bundle_id(tools, tmp_path):
    outer = tmp_path / "Xcode.app"
    tools.run_app(outer, plistlib.dumps({"CFBundleIdentifier": "com.apple.dt.Xcode"}))
    tools.run_app(outer / "Contents/Simulator.app", plistlib.dumps({"CFBundleIdentifier": "com.apple.iphonesimulator"}))
    usage = snapshot(tools)
    assert usage.apps == {"com.apple.dt.Xcode", "com.apple.iphonesimulator"}
    assert usage.reason("/x", ("com.apple.dt.Xcode",)) == "in use by com.apple.dt.Xcode"
    assert usage.reason("/x", ("com.example.other",)) is None


def test_a_folder_of_an_app_counts_as_in_use_when_the_running_apps_are_not_known(tools, tmp_path):
    no_ps = snapshot(tools, ps=str(tmp_path / "none"))
    broken_ps = snapshot(tools, ps=script(tmp_path / "ps", "echo /sbin/launchd; exit 1"))
    not_asked = snapshot(tools, with_apps=False)
    tools.run_app(tmp_path / "Odd.app", b"not a property list")
    for usage in (no_ps, broken_ps, not_asked, snapshot(tools)):
        assert usage.reason("/x", ("com.apple.dt.Xcode",)) == CANNOT
        assert usage.reason("/x") is None  # it belongs to no app, so only its open files matter


def test_the_open_files_are_read_last_and_the_apps_only_when_asked(tools, tmp_path):
    order = tmp_path / "order"
    programs = {name: script(tmp_path / name, f"echo {name} >> '{order}'; exec '{getattr(tools, name)}' \"$@\"")
                for name in ("lsof", "ps", "mount")}
    snapshot(tools, **programs)
    snapshot(tools, **programs, with_apps=False)
    assert order.read_text().split() == ["ps", "mount", "lsof", "mount", "lsof"]


def test_a_disk_mounted_at_or_in_the_folder_is_seen(tools, tmp_path):
    inside = "another disk is mounted inside it"
    place = "/Users/zoé/.konan"
    for mounted, reason in (("/Users/zoé/.konan", inside), ("/users/zoe\u0301/.konan/a (b) on c", inside),
                            ("/System/Volumes/Data/Users/zoé/.konan/a", inside), ("/Users/zoé/.konan2", None),
                            ("/Users/zoé", None)):
        tools.mounted.write_text("/dev/disk1 on / (apfs)\n")
        tools.mount_at(mounted)
        assert snapshot(tools).mounted(place) == reason, mounted
    for number, body in enumerate(("exit 0", "echo '/dev/disk1 on / (apfs)'; exit 1", "echo '/dev/disk1 on /x (apfs)'")):
        usage = snapshot(tools, mount=script(tmp_path / f"bad{number}", body))
        assert usage.mounted(place) == "cannot check which disks are mounted", body


def test_an_app_started_by_a_relative_path_is_found_through_its_open_program(tools, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # a relative path must not be looked up from the helper's own folder
    ids = {}
    for name in ("One", "Two"):
        tools.run_app(tmp_path / f"{name}.app", plistlib.dumps({"CFBundleIdentifier": f"com.example.{name}"}))
        ids[name] = f"com.example.{name}"
    program = tmp_path / "One.app/Contents/MacOS/app"
    tools.opened.write_text(f"p77\ncapp\nfcwd\nn/\nftxt\nn{program}\nftxt\nn/usr/lib/dyld\n")
    for shown, apps in (("./One.app/Contents/MacOS/app", {ids["One"]}), ("../x/../One.app/Contents/MacOS/app", {ids["One"]}),
                        ("./app", {ids["One"]}), ("./Two.app/Contents/MacOS/app", None), ("-zsh", {ids["One"]})):
        tools.running.write_text(f"1 /sbin/launchd\n   77 {shown}\n")
        assert snapshot(tools).apps == apps, shown
    tools.running.write_text("78 ./One.app/Contents/MacOS/app\n79 ./tool\n")  # lsof does not show these two
    assert snapshot(tools).apps is None


@pytest.mark.skipif(sys.platform != "darwin", reason="reads the output of the macOS ps and lsof")
def test_the_real_ps_shows_an_app_with_an_accent_in_its_name(tools, tmp_path):
    program = tmp_path / "Café.app/Contents/MacOS/app"
    program.parent.mkdir(parents=True)
    (tmp_path / "Café.app/Contents/Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.example.cafe"}))
    shutil.copy(os.path.realpath(sys.executable), program)
    wait = "import sys; print('open', flush=True); sys.stdin.read()"
    env = {"PYTHONHOME": sys.base_prefix}
    for command, folder in ((str(program), tmp_path), ("./Café.app/Contents/MacOS/app", tmp_path)):
        with subprocess.Popen([command, "-c", wait], cwd=folder, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE) as p:
            assert p.stdout and p.stdout.readline() == b"open\n"
            # Only this process: any other app of whoever runs the tests could hide what is tested here.
            ps = script(tmp_path / "ps", f'exec /bin/ps "$@" | grep "^ *{p.pid} "')
            usage = snapshot(tools, ps=ps, lsof="/usr/sbin/lsof")
            p.communicate(timeout=10)
        assert usage.apps == {"com.example.cafe"}, command


@pytest.mark.skipif(sys.platform != "darwin", reason="reads the output of the macOS lsof")
def test_the_real_lsof_shows_a_file_another_process_holds_open(tools, tmp_path):
    folder = tmp_path / "caché"
    folder.mkdir()
    hold = "import sys; f = open(sys.argv[1], 'w'); print('open', flush=True); sys.stdin.read()"
    with subprocess.Popen([sys.executable, "-c", hold, str(folder / "lock")],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as p:
        assert p.stdout and p.stdout.readline() == b"open\n"
        busy = snapshot(tools, lsof="/usr/sbin/lsof")
        assert len(busy.users_of(folder)) == 1
        p.communicate(timeout=10)
    assert snapshot(tools, lsof="/usr/sbin/lsof").reason(folder) is None
