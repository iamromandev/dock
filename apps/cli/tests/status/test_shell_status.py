"""dock status inside `dock shell`: the shell's own section first, then the seven sections."""

import contextlib
import io
from unittest import mock

from statuskit import FACTS, ORDER, Docker, new_store
from src.commands.shell import Shell


def _run(line: str, **seams) -> tuple[str, str]:
    session = mock.Mock()
    session.running.return_value = []
    shell = Shell(new_store(), session)
    shell.status_seams = {"facts": lambda: FACTS, "available": lambda: 12000, "runner": Docker(), **seams}
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        shell.run_line(line)
    return out.getvalue(), err.getvalue()


def test_status_and_slash_status_print_the_shell_section_then_the_seven_sections():
    # catches: the shell keeping its old two-line status, or dropping the shell section (AC10)
    for line in ("status --local", "/status --local"):
        out, _ = _run(line)
        rows = out.splitlines()
        assert rows[0] == "no plugins running"
        assert [r.split(":")[0] for r in rows[1:] if not r.startswith(" ")] == ORDER


def test_status_in_the_shell_rejects_unknown_options():
    # catches: the shell passing arguments to the status without checking them
    out, err = _run("status --bogus")
    assert out == "" and err.startswith("usage: dock status")


def test_watch_in_the_shell_redraws_the_shell_section_each_tick_until_ctrl_c():
    # catches: --watch through the shell drawing once, dropping the shell section on a redraw, or not stopping on Ctrl-C
    ticks = []

    def sleep(seconds):
        ticks.append(seconds)
        if len(ticks) == 2:
            raise KeyboardInterrupt

    out, _ = _run("status --local --watch", isatty=lambda: True, sleep=sleep)
    assert out.count("no plugins running") == 2 and out.count("\x1b[H\x1b[2J") == 2
    assert out.count("machine: ") == 2
