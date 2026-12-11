"""dock status: the command's options, --watch and the entry point."""

import pytest
from statuskit import ORDER, new_store, run_cmd
from src import main
from src.commands import status

CLEAR = "\x1b[H\x1b[2J"


def test_local_on_an_empty_home_prints_the_seven_sections_in_order_and_exits_0():
    # catches: a missing or misordered section, or a non-zero exit on an idle machine (AC1)
    code, out, err = run_cmd(new_store(), ["--local"])
    heads = [line.split(":")[0] for line in out.splitlines() if not line.startswith(" ")]
    assert (code, heads, err) == (0, ORDER, "")
    assert all(line.endswith("none") for line in out.splitlines()[3:])


def test_watch_redraws_on_each_tick_and_ctrl_c_exits_130():
    # catches: --watch drawing once, not clearing between ticks, or turning Ctrl-C into a traceback (AC9)
    ticks = []

    def sleep(seconds):
        ticks.append(seconds)
        if len(ticks) == 2:
            raise KeyboardInterrupt

    code, out, _ = run_cmd(new_store(), ["--local", "--watch"], isatty=lambda: True, sleep=sleep)
    assert code == 130 and out.count(CLEAR) == 2 and out.count("machine: ") == 2 and ticks == [5.0, 5.0]


def test_watch_off_a_terminal_is_a_usage_error():
    # catches: an endless redraw loop into a pipe, or a usage line with no reason (AC9)
    code, out, err = run_cmd(new_store(), ["--watch"], isatty=lambda: False, sleep=lambda s: None)
    assert (code, out) == (2, "") and err == "dock: status: --watch needs a terminal\n" + status.USAGE


@pytest.mark.parametrize("args", [["--bogus"], ["--watch", "--watch"], ["--local", "--local"], ["now"]])
def test_unknown_or_repeated_options_exit_2_with_usage(args):
    # catches: a typo silently run as a status, or a repeated flag accepted (AC12)
    code, out, err = run_cmd(new_store(), args, isatty=lambda: True)
    assert (code, out) == (2, "") and err.startswith("usage: dock status")


def test_dock_dispatches_status_and_lists_it_in_help(capsys, tmp_path, monkeypatch):
    # catches: a status command that main() sends to the plugin lookup, or a help without it (AC12)
    monkeypatch.setenv("DOCK_HOME", str(tmp_path))
    assert main.main(["status", "--bogus"]) == 2
    assert "usage: dock status" in capsys.readouterr().err
    assert "  status [--local] [--watch]" in main.BUILTIN_HELP
