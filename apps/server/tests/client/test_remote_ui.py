import threading

import pytest
from hostkit import uimsg

from src.client.asks import Asks
from src.client.remote_ui import RemoteUI

BIDI = "‮"


def make():
    frames: list[dict] = []
    return frames, RemoteUI(frames.append, "r1", Asks())


def test_output_text_is_sanitised_before_it_is_sent():
    # bug: a plugin's bidi override or escape reaches every client raw
    frames, ui = make()
    ui.output({"text": f"a{BIDI}b\x1b[31m\tc\n"})
    assert frames[0]["params"] == {"text": "a�b�[31m    c\n"}


def test_bar_is_normalised_and_an_invalid_one_raises_invalid():
    # bug: clients get a bar without label or message, or an invalid message is forwarded instead of refused
    frames, ui = make()
    ui.bar({"id": "b", "percent": 250})
    assert frames[0]["params"] == {"id": "b", "label": "", "percent": 100.0, "message": "", "done": False}
    with pytest.raises(uimsg.Invalid):
        ui.bar({"label": "no id"})
    assert len(frames) == 1


def test_form_sends_display_choices_only_and_maps_the_answer_back_to_the_raw_value():
    # bug: the client sees raw (unsanitised) choice values, or its display answer reaches the plugin instead of the raw one
    frames, ui = make()
    raw = f"eu{BIDI}1"
    fields = [{"name": "m", "label": "M", "type": "choice", "choices": [raw, "us"], "default": raw}]
    out = {}
    t = threading.Thread(target=lambda: out.update(ui.form({"title": "T", "fields": fields})), daemon=True)
    t.start()
    while not frames:
        t.join(0.01)
    sent = frames[0]["params"]["fields"][0]
    assert sent["choices"] == ["eu�1", "us"] and sent["default"] == "eu�1"
    assert "values" not in sent and "raw_default" not in sent and BIDI not in str(frames[0])
    assert ui.asks.answer(frames[0]["ask"], {"values": {"m": "eu�1"}})
    t.join(5)
    assert out == {"values": {"m": raw}}


ROWS = [{"key": "1", "cells": ["a"]}, {"key": "2", "cells": ["b"], "blocked": "in use"}]


def in_thread(fn):
    """Start `fn` on a thread; returns it with the list its result, or what it raised, lands in."""
    out: list = []

    def run():
        try:
            out.append(fn())
        except uimsg.Invalid as e:
            out.append(e)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, out


def asked(frames, ui, method, params):
    """The ask frame of `method`, and the thread that waits for its answer."""
    before = len(frames)
    thread, out = in_thread(lambda: ui.handlers()[method](params))
    while len(frames) == before and thread.is_alive():
        thread.join(0.01)
    return frames[-1], thread, out


def test_pick_sends_the_cleaned_list_and_checks_the_answer():
    # bug: hostile text reaches the client, or an unknown, blocked or repeated key reaches the plugin
    frames, ui = make()
    answers = [["1"], ["9"], ["2"], ["1", "1"]]
    results = []
    for keys in answers:
        frame, thread, out = asked(frames, ui, "pick", {"title": f"T{BIDI}", "columns": ["n"], "rows": ROWS})
        assert ui.asks.answer(frame["ask"], {"keys": keys})
        thread.join(5)
        results.append(out[0])
    assert frame["method"] == "pick" and frame["params"]["title"] == "T�" and BIDI not in str(frames)
    assert frame["params"]["rows"][1] == {
        "key": "2", "cells": ["b"], "group": None, "size": None, "ticked": False, "blocked": "in use"
    }
    assert results[0] == {"keys": ["1"]}
    assert [type(r) for r in results[1:]] == [uimsg.Invalid] * 3


def test_a_disconnect_or_cancel_during_a_pick_gives_the_end_of_input():
    # bug: the plugin waits for ever, or reads a disconnect as "nothing chosen"
    frames, ui = make()
    _, thread, out = asked(frames, ui, "pick", {"columns": ["n"], "rows": ROWS})
    ui.asks.release_all()
    thread.join(5)
    assert out == [{"eof": True}]


def test_prompt_kind_is_passed_on_only_when_it_is_confirm():
    # bug: the client can not tell a yes or no question, or gets whatever the plugin put there
    frames, ui = make()
    for kind in ("confirm", "password", None, 3):
        frame, thread, _ = asked(frames, ui, "prompt_user", {"prompt": "Go?", "kind": kind})
        ui.asks.answer(frame["ask"], {"eof": True})
        thread.join(5)
    params = [f["params"] for f in frames]
    assert params == [{"prompt": "Go?", "kind": "confirm"}, *[{"prompt": "Go?"}] * 3]


def test_rows_are_cleaned_and_only_an_opened_column_of_its_table_gets_confirmed_files(tmp_path):
    # bug: a path outside the folder is confirmed, files are listed for a column or table no action opens, or the rows
    # reach the client uncleaned
    (tmp_path / "a.md").write_text("a")
    frames: list[dict] = []
    ui = RemoteUI(frames.append, "r1", opens={"t": {"File", "Gone"}}, roots=[str(tmp_path.resolve())])
    ui.rows({"id": "t", "columns": ["File", "Other"], "rows": [["a.md", f"a{BIDI}"], ["/etc/hosts", "a.md"]]})
    ui.rows({"id": "u", "columns": ["File"], "rows": [["a.md"]]})
    assert frames == [
        {
            "type": "ui",
            "run": "r1",
            "method": "rows",
            "params": {
                "id": "t",
                "columns": ["File", "Other"],
                "rows": [["a.md", "a\ufffd"], ["/etc/hosts", "a.md"]],
                "files": {"File": [str(tmp_path.resolve() / "a.md"), None]},
            },
        },
        {"type": "ui", "run": "r1", "method": "rows", "params": {"id": "u", "columns": ["File"], "rows": [["a.md"]]}},
    ]
    assert "rows" in ui.handlers()


def test_a_file_is_confirmed_by_its_name_as_sent_and_shown_cleaned(tmp_path):
    # bug: a file whose name holds a newline or a soft hyphen is looked up by the cleaned text and can not be opened
    names = ["a\nb.md", "so\u00adft.md"]
    for name in names:
        (tmp_path / name).write_text("x")
    frames: list[dict] = []
    ui = RemoteUI(frames.append, "r1", opens={"t": {"File"}}, roots=[str(tmp_path.resolve())])
    ui.rows({"id": "t", "columns": ["File"], "rows": [[name] for name in names]})
    assert frames[0]["params"]["rows"] == [["a\ufffdb.md"], ["so\ufffdft.md"]]
    assert frames[0]["params"]["files"] == {"File": [str(tmp_path.resolve() / name) for name in names]}


@pytest.mark.parametrize(
    "sent, extra",
    [
        ({"kind": "button", "label": "Stop", "elapsed": 3}, {"kind": "button", "label": "Stop", "elapsed": 3}),
        ({"kind": "button", "label": "Stop", "elapsed": -1}, {}),
        ({"label": "Stop", "elapsed": 3}, {}),
    ],
)
def test_prompt_user_passes_on_the_parts_of_a_button_question(sent, extra):
    # bug: the button is dropped on the way, or a wrong part of it fails the question
    frames, ui = make()
    thread, out = in_thread(lambda: ui.prompt_user({"prompt": "Press Enter", **sent}))
    while not frames:
        thread.join(0.01)
    assert frames[0]["params"] == {"prompt": "Press Enter", **extra}
    assert ui.asks.answer(frames[0]["ask"], {"text": ""})
    thread.join(5)
    assert out == [{"text": ""}]
