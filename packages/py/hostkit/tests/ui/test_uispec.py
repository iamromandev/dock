"""[commands.ui] in plugin.toml: what is refused, what is ignored and what clients get. No runtime needed."""

import pytest

from hostkit.inputs import InputSpec
from hostkit.uispec import ui_from_toml

INPUTS = [
    InputSpec("prompt", "string", required=True),
    InputSpec("width", "int", default=512),
    InputSpec("seed", "int"),
    InputSpec("mode", "string", default="a"),
    InputSpec("quiet", "bool"),
    InputSpec("clips", "list"),
]


def field(name: str, **keys) -> dict:
    return {"fields": {name: keys}}


# (id, the ui table, the field the message must name or None for the table itself, part of the reason)
REFUSED = [
    ("ui not a table", "x", None, "table"),
    ("fields not a table", {"fields": []}, None, "'fields' must be a table"),
    ("field not a table", {"fields": {"prompt": "x"}}, "prompt", "table"),
    ("title type", {"title": 1}, None, "title"),
    ("submit empty", {"submit": ""}, None, "submit"),
    ("title control", {"title": "a\nb"}, None, "title"),
    ("title blank", {"title": "   "}, None, "whitespace"),
    ("submit blank", {"submit": "\u3000"}, None, "whitespace"),
    ("title long", {"title": "x" * 65}, None, "64"),
    ("label type", field("prompt", label=1), "prompt", "label"),
    ("label bidi", field("prompt", label="a\u202eb"), "prompt", "label"),
    ("group empty", field("prompt", group=""), "prompt", "group"),
    ("label blank", field("prompt", label=" "), "prompt", "whitespace"),
    ("group blank", field("prompt", group=" "), "prompt", "whitespace"),
    ("help blank", field("prompt", help=" \u00a0"), "prompt", "whitespace"),
    ("help long", field("prompt", help="x" * 301), "prompt", "300"),
    ("widget type", field("prompt", widget=1), "prompt", "widget"),
    ("undeclared input", field("nope", label="x"), "nope", "input"),
    ("min type", field("width", min="1"), "width", "min"),
    ("max bool", field("width", max=True), "width", "max"),
    ("step over 64 bits", field("width", step=2**63), "width", "step"),
    ("min under 64 bits", field("width", min=-(2**63) - 1), "width", "min"),
    ("min on a string", field("prompt", min=1), "prompt", "int"),
    ("step on a bool", field("quiet", step=1), "quiet", "int"),
    ("min not below max", field("width", min=600, max=600), "width", "below"),
    ("step zero", field("width", step=0), "width", "step"),
    ("choices type", field("prompt", choices="a"), "prompt", "choices"),
    ("choice not text", field("prompt", choices=[1]), "prompt", "choices"),
    ("choice blank", field("prompt", choices=["a", " "]), "prompt", "whitespace"),
    ("choice control", field("prompt", choices=["a\tb"]), "prompt", "choices"),
    ("choices on an int", field("width", choices=["1"]), "width", "string"),
    ("choices empty", field("prompt", choices=[]), "prompt", "choices"),
    ("choices twice", field("prompt", choices=["a", "a"]), "prompt", "twice"),
    ("choices many", field("prompt", choices=[str(n) for n in range(257)]), "prompt", "256"),
    ("slider without min", field("width", widget="slider", max=600), "width", "slider"),
    ("slider without max", field("width", widget="slider", min=1), "width", "slider"),
    ("slider without default", field("seed", widget="slider", min=1, max=9), "seed", "slider"),
    ("choice without choices", field("prompt", widget="choice"), "prompt", "choices"),
    ("multiline on an int", field("width", widget="multiline"), "width", "string"),
    ("default below min", field("width", min=600), "width", "default"),
    ("default above max", field("width", max=500), "width", "default"),
    ("default not a choice", field("mode", choices=["b"]), "mode", "default"),
    ("file on an int", field("seed", widget="file"), "seed", "string or list"),
    ("file on a bool", field("quiet", widget="file"), "quiet", "string or list"),
    ("file with a default", field("mode", widget="file"), "mode", "default"),
    ("accept without a widget", field("prompt", accept=["srt"]), "prompt", "'accept' needs"),
    ("accept beside another widget", field("prompt", widget="multiline", accept=["srt"]), "prompt", "'accept' needs"),
    ("accept type", field("prompt", widget="file", accept="srt"), "prompt", "'accept' must be a list"),
    ("accept empty", field("prompt", widget="file", accept=[]), "prompt", "1 to 32"),
    ("accept many", field("prompt", widget="file", accept=[f"a{n}" for n in range(33)]), "prompt", "1 to 32"),
    ("accept twice", field("prompt", widget="file", accept=["srt", "srt"]), "prompt", "twice"),
    ("accept not text", field("prompt", widget="file", accept=[1]), "prompt", "without a dot"),
    ("accept dot and case", field("prompt", widget="file", accept=[".MP4"]), "prompt", "without a dot"),
    ("accept line end", field("prompt", widget="file", accept=["srt\n"]), "prompt", "without a dot"),
    ("accept long", field("prompt", widget="file", accept=["a" * 11]), "prompt", "without a dot"),
]


# AC11, R12. Bug caught: a malformed section installs, or the author is not told where it is wrong.
@pytest.mark.parametrize("raw, name, reason", [c[1:] for c in REFUSED], ids=[c[0] for c in REFUSED])
def test_a_malformed_section_is_refused_naming_command_and_field(raw, name, reason):
    with pytest.raises(ValueError) as e:
        ui_from_toml("go", raw, INPUTS, reads_files=True)
    where = "command 'go': ui: " if name is None else f"command 'go': ui field '{name}': "
    assert str(e.value).startswith(where) and reason in str(e.value), str(e.value)


# AC11, R12. Bug caught: a field is accepted on a command whose inputs are not declared.
@pytest.mark.parametrize("inputs", [None, []])
def test_a_field_needs_declared_inputs(inputs):
    with pytest.raises(ValueError, match=r"command 'go': ui field 'a': .*declares no inputs"):
        ui_from_toml("go", field("a", label="A"), inputs)


# AC12, R13, R14. Bug caught: an unknown key or widget stops the install or reaches the client.
def test_unknown_keys_and_widgets_are_dropped():
    raw = {
        "title": "T",
        "colour": "red",
        "fields": {
            # an unknown widget takes its own rules with it, not the field's
            "width": {"widget": "dial", "label": "W", "colour": "red"},
            "prompt": {"widget": ""},
        },
    }
    assert ui_from_toml("go", raw, INPUTS) == {"title": "T", "fields": {"width": {"label": "W"}}}


# R14. Bug caught: a valid key is lost, fields keep the order of the file, or large integers are changed.
def test_a_valid_section_is_kept_with_fields_in_the_order_of_the_inputs():
    keys = {"label": "Width", "help": "h" * 300, "group": "G", "widget": "slider"}
    keys |= {"min": -(2**63), "max": 2**63 - 1, "step": 16}
    raw = {
        "title": "x" * 64,
        "submit": "Go",
        "fields": {
            "mode": {"widget": "choice", "choices": ["a", "b"]},
            "width": keys,
            "prompt": {"widget": "multiline"},
        },
    }
    clean = ui_from_toml("go", raw, INPUTS)
    assert clean == raw
    assert list(clean["fields"]) == ["prompt", "width", "mode"]


# file-picker AC2, AC3. Bug caught: the widget or `accept` is dropped as unknown, or refused on a list input.
def test_a_file_field_is_kept_with_what_it_accepts():
    accept = [f"a{n}" for n in range(31)] + ["0123456789"]
    raw = {"fields": {"prompt": {"widget": "file", "accept": accept}, "clips": {"widget": "file"}}}
    assert ui_from_toml("go", raw, INPUTS, reads_files=True) == raw


# Edge case. Bug caught: an empty section is sent as an empty object, or refused.
@pytest.mark.parametrize("raw", [{}, {"fields": {}}, {"colour": 1}, {"fields": {"prompt": {}}}])
def test_a_section_with_nothing_known_is_none(raw):
    assert ui_from_toml("go", raw, INPUTS) is None
