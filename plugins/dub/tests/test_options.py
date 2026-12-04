"""The option checks of the dub command, through the real stdio driver."""

import ast
from pathlib import Path

import pytest

from commands.options import VOICES

NARRATE = Path(__file__).resolve().parents[2] / "narrate"

USAGE = -32602


def test_valid_options_reach_the_file_checks(dub):
    # catches: a valid request being refused by the option checks
    r = dub({"to": "es", "from": "en", "voice": "em_alex"})
    assert r.code == 1 and "not an audio or video file" in " ".join(r.said("error")), r


@pytest.mark.parametrize("inputs", [
    {},  # --to missing
    {"to": "ja"},  # not a narrate language
    {"to": "es", "from": "es"},  # same language
    {"to": "es", "from": "englishes"},  # not a Whisper code (9 letters)
    {"to": "es", "from": "e"},
    {"to": "es", "from": "EN"},
    {"to": "es", "voice": "af_heart"},  # a voice of another language
])
def test_bad_options_are_usage_errors_before_any_work(dub, inputs):
    # catches: a check missing, so a bad request reaches the servers
    r = dub(inputs)
    assert r.error_code == USAGE, r


def voice_table(path):
    """The VOICES_BY_LANG literal of a Python file, read without importing it (the server needs mlx)."""
    tree = ast.parse(path.read_text())
    names = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
            try:
                names[node.targets[0].id] = eval(compile(ast.Expression(node.value), str(path), "eval"), {"__builtins__": {}}, names)
            except NameError:
                pass  # not a literal table
    return names["VOICES_BY_LANG"]


def test_the_voice_tables_of_dub_narrate_and_its_server_agree():
    # catches: the voice table drifting from narrate's, so dub offers a voice the server refuses
    server = voice_table(NARRATE / "server" / "src" / "serve.py")
    plugin = voice_table(NARRATE / "src" / "commands" / "check.py")
    assert VOICES.keys() <= server.keys() and all(VOICES[k] == server[k] for k in VOICES)
    assert plugin == {k: v for k, v in server.items() if k != "ja"}  # ja stays in the server: it is filtered out there
    assert set(VOICES) == {"en", "es", "fr", "it", "pt", "hi", "zh"}


def test_from_accepts_whisper_codes_of_up_to_eight_letters(dub):
    # catches: --from yue (Cantonese) or haw refused by a 2-letter pattern
    for code in ("yue", "haw"):
        r = dub({"to": "es", "from": code})
        assert r.error_code != USAGE, r
