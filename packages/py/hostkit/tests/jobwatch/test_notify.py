"""hostkit.notify.desktop: the argv per platform, cleaned text, and every way the notifier can fail."""

import subprocess
from types import SimpleNamespace

import pytest
from hostkit import notify


def fake(found=("osascript", "notify-send"), code=0, raises=None):
    """(which, run, calls): `which` finds only the names in `found`; `run` records each call."""
    calls = []

    def which(name):
        return f"/bin/{name}" if name in found else None

    def run(argv, **kw):
        calls.append((argv, kw))
        if raises is not None:
            raise raises
        return SimpleNamespace(returncode=code)

    return which, run, calls


def test_macos_runs_osascript_with_the_text_as_argv_items_never_in_the_script():
    # bug: the text is interpolated into the AppleScript source (injection) or a shell is used (AC10)
    which, run, calls = fake()
    assert notify.desktop('t"x', 'b" & quit', platform="darwin", which=which, run=run) is True
    argv, kw = calls[0]
    assert argv == [
        "/bin/osascript", "-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
        "-e", "end run", "--", 't"x', 'b" & quit',
    ]  # fmt: skip
    assert kw["timeout"] == 5 and kw["check"] is False
    assert kw["stdin"] == kw["stdout"] == kw["stderr"] == subprocess.DEVNULL
    assert isinstance(argv, list) and "shell" not in kw


def test_linux_runs_notify_send_with_double_dash():
    # bug: a title starting with "-" read as an option of notify-send (AC10)
    which, run, calls = fake()
    assert notify.desktop("-t", "body", platform="linux", which=which, run=run) is True
    assert calls[0][0] == ["/bin/notify-send", "--", "-t", "body"]


def test_text_is_cleaned_and_cut_to_200_characters():
    # bug: terminal controls or a huge peer-sent label reach the notifier (AC10)
    which, run, calls = fake()
    notify.desktop("a\x1b[2Jb", "x" * 500, platform="linux", which=which, run=run)
    argv = calls[0][0]
    assert "\x1b" not in argv[2] and len(argv[3]) == 200


@pytest.mark.parametrize(
    ("platform", "found", "code", "raises"),
    [
        ("linux", (), 0, None),
        ("darwin", ("notify-send",), 0, None),
        ("win32", ("osascript", "notify-send"), 0, None),
        ("linux", ("notify-send",), 1, None),
        ("linux", ("notify-send",), 0, FileNotFoundError("gone")),
        ("linux", ("notify-send",), 0, subprocess.TimeoutExpired("notify-send", 5)),
    ],
)
def test_a_missing_failing_or_hanging_notifier_gives_false_without_an_error(platform, found, code, raises):
    # bug: a desktop without a notifier, or one that hangs or fails, breaks the watch (AC10)
    which, run, _calls = fake(found, code, raises)
    assert notify.desktop("t", "b", platform=platform, which=which, run=run) is False
