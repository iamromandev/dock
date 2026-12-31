"""The [app] section of plugin.toml: what a client gets of it, and what a broken one says. No runtime needed."""

import tomllib

import pytest

from hostkit.appspec import app_from_toml, opens
from hostkit.inputs import specs_from_toml
from hostkit.manifest import Command

INPUTS = [
    {"name": "action", "type": "string", "required": True, "flag": None},
    {"name": "target", "type": "string"},
    {"name": "name", "type": "string", "flag": "--name"},
    {"name": "station", "type": "string", "flag": "--station"},
    {"name": "country", "type": "string", "flag": "--country"},
    {"name": "tag", "type": "string", "flag": "--tag"},
    {"name": "max", "type": "int", "flag": "--max"},
    {"name": "favorite", "type": "bool", "flag": "--favorite"},
    {"name": "files", "type": "list"},
]
INPUTS = [{k: v for k, v in i.items() if v is not None} for i in INPUTS]

VALID = """\
[app]
title = "Radio"
screen = "list"
command = "radio"
colour = "blue"
start = { action = "now" }

[app.tables]
stations = ["Id", "Station", "Country", "File", "Cover"]
now = ["Station"]
countries = ["Name"]

[app.search]
label = "Search stations"
run = { action = "search", target = "{text}", country = "{country}", max = 20 }

[app.filters.country]
label = "Country"
icon = "flag"
suggest = { table = "countries", column = "Name", run = { action = "channels", target = "countries" } }

[[app.tabs]]
title = "Stations"
table = "stations"
line = "{Station}"
detail = "{Country} {Station}"
hint = "Search for a station."
empty = "No stations found."
open_run = { action = "now" }
click = { run = { action = "play", station = "{Id}", max = "{Id}", favorite = true } }
buttons = [{ label = "Show", open = "File", colour = "red" }]
actions = [{ label = "All", run = { action = "play" } }]

[[app.tabs]]
title = "Covers"
table = "stations"
line = "{Station}"
click = { open = "Cover" }

[app.status]
table = "now"
line = "{Station}"
empty = "Nothing is playing"
button = { label = "Stop", run = { action = "stop", name = "{Station}" } }
"""


def commands() -> list[Command]:
    return [Command("radio", inputs=specs_from_toml("radio", INPUTS)), Command("bare")]


def read(toml: str):
    return app_from_toml(tomllib.loads(toml)["app"], commands())


# AC1, AC3, R3, R5. Bug caught: a key of a valid section is lost on the way to the client, or an unknown one is sent.
def test_a_valid_section_keeps_the_known_keys_and_drops_the_others():
    expected = tomllib.loads(VALID)["app"]
    del expected["colour"], expected["filters"]["country"]["icon"], expected["tabs"][0]["buttons"][0]["colour"]
    expected["tabs"][1] |= {"buttons": [], "actions": []}
    app = read(VALID)
    assert app == expected
    assert opens(app) == {"stations": {"File", "Cover"}}
    assert opens(None) == {}


# AC3, R3. Bug caught: a manifest for a screen of a newer dock is refused.
def test_an_unknown_screen_gives_no_section():
    assert read('[app]\nscreen = "grid"\ncells = 4\n') is None


def broken(old: str, new: str) -> str:
    assert old in VALID, old
    return VALID.replace(old, new, 1)


BUTTONS = 'buttons = [{ label = "Show", open = "File", colour = "red" }]'
TAB = '[[app.tabs]]\ntitle = "T"\ntable = "stations"\nline = "x"\n'
RUN = 'run = { action = "search", target = "{text}", country = "{country}", max = 20 }'

# AC2, R2. Bug caught (each case): the mistake installs and the screen breaks when it is used, or the message does not
# say where it is.
BROKEN = {
    "title missing": (broken('title = "Radio"\n', ""), ["'title'"]),
    "title empty": (broken('"Radio"', '" "'), ["'title'"]),
    "title too long": (broken('"Radio"', '"' + "x" * 65 + '"'), ["'title'", "64"]),
    "screen missing": (broken('screen = "list"\n', ""), ["'screen'"]),
    "screen not a text": (broken('screen = "list"', "screen = 1"), ["'screen'"]),
    "unknown command": (broken('command = "radio"', 'command = "radios"'), ["'command'", "'radios'"]),
    "command without inputs": (broken('command = "radio"', 'command = "bare"'), ["start", "'action'"]),
    "tables missing": ('[app]\ntitle = "a"\nscreen = "list"\ncommand = "radio"\n', ["'tables'"]),
    "table without columns": (broken('now = ["Station"]', "now = []"), ["'now'"]),
    "65 columns": (broken('now = ["Station"]', f"now = {[f'c{n}' for n in range(65)]}"), ["'now'", "64"]),
    "repeated column": (broken('now = ["Station"]', 'now = ["a", "a"]'), ["'now'"]),
    "17 tables": (
        broken('now = ["Station"]', 'now = ["Station"]\n' + "".join(f't{n} = ["a"]\n' for n in range(14))),
        ["'tables'", "16"],
    ),
    "unknown input": (broken('start = { action = "now" }', 'start = { acton = "now" }'), ["start", "'acton'"]),
    "missing required input": (broken('start = { action = "now" }', 'start = { target = "x" }'), ["'action'"]),
    "a number for a text": (broken('start = { action = "now" }', "start = { action = 1 }"), ["'action'"]),
    "a text for a number": (broken("max = 20", 'max = "twenty"'), ["search", "'max'"]),
    "a text for a switch": (broken("favorite = true", 'favorite = "{Id}"'), ["click", "'favorite'"]),
    "empty value": (broken('start = { action = "now" }', 'start = { action = "" }'), ["start", "'action'"]),
    "placeholder in start": (broken('{ action = "now" }', '{ action = "{text}" }'), ["start", "{text}"]),
    "column in search": (broken('"{text}"', '"{Station}"'), ["search", "{Station}"]),
    "unknown filter": (broken('"{country}"', '"{genre}"'), ["search", "{genre}"]),
    "search without label": (broken('label = "Search stations"\n', ""), ["search", "'label'"]),
    "search without run": (broken(RUN, ""), ["search", "'run'"]),
    "5 filters": (
        VALID + "".join(f'[app.filters.f{n}]\nlabel = "F"\n' for n in range(4)),
        ["'filters'", "4"],
    ),
    "a filter named text": (VALID + '[app.filters.text]\nlabel = "F"\n', ["'text'"]),
    "suggestions from an unknown table": (broken('table = "countries"', 'table = "lands"'), ["country", "'lands'"]),
    "suggestions from an unknown column": (broken('column = "Name"', 'column = "Nom"'), ["country", "'Nom'"]),
    "no tabs": (VALID.split("[[app.tabs]]")[0], ["'tabs'"]),
    "7 tabs": (VALID + TAB * 5, ["'tabs'", "6"]),
    "undeclared table": (broken('table = "stations"', 'table = "station"'), ["tab 1", "'station'"]),
    "unknown column": (broken('line = "{Station}"', 'line = "{Staton}"'), ["tab 1", "'line'", "{Staton}"]),
    "unknown column in a click": (broken('station = "{Id}"', 'station = "{ID}"'), ["click", "{ID}"]),
    "a row value in a list button": (broken('{ action = "play" }', '{ action = "{Id}" }'), ["action 1", "{Id}"]),
    "open of an unknown column": (broken('open = "File"', 'open = "Path"'), ["button 1", "'Path'"]),
    "run and open": (broken('open = "File",', 'open = "File", run = { action = "a" },'), ["button 1", "'open'"]),
    "neither run nor open": (broken('open = "File",', ""), ["button 1", "'run'"]),
    "open for the whole list": (broken('run = { action = "play" } }', 'open = "File" }'), ["action 1", "'open'"]),
    "button without label": (broken('label = "Show", ', ""), ["button 1", "'label'"]),
    "4 buttons": (broken(BUTTONS, "buttons = [" + '{ label = "a", open = "File" },' * 4 + "]"), ["'buttons'", "3"]),
    "label with ESC": (broken('label = "Show"', 'label = "a\\u001bb"'), ["'label'", "control"]),
    "line too long": (broken('line = "{Station}"', 'line = "' + "x" * 301 + '"'), ["'line'", "300"]),
    "hint with a bidi mark": (broken('"Search for a station."', '"a\\u202eb"'), ["'hint'", "bidi"]),
    "status without empty": (broken('empty = "Nothing is playing"\n', ""), ["status", "'empty'"]),
    "status of an unknown table": (broken('table = "now"', 'table = "then"'), ["status", "'then'"]),
    "a hidden character in a name": (broken('start = { action = "now" }', 'start = { "a\\u001bc" = "x" }'), ["start"]),
    "a hidden character in a value": (
        broken('start = { action = "now" }', 'start = { action = "a\\u202eb" }'),
        ["start", "'action'", "bidi"],
    ),
    "a hidden character in a table name": (
        broken('now = ["Station"]', 'now = ["Station"]\n"a\\u001bb" = ["x"]'),
        ["tables", "the name", "control"],
    ),
    "a hidden character in a column name": (
        broken('now = ["Station"]', 'now = ["Station", "a\\u001bb"]'),
        ["tables", "column of 'now'", "control"],
    ),
    "a hidden character in a filter name": (
        VALID + '[app.filters."a\\u001bb"]\nlabel = "F"\n',
        ["filters", "the name", "control"],
    ),
    "a placeholder in a list": (
        broken("favorite = true", 'files = ["{Id}"]'),
        ["click", "'files'", "placeholder"],
    ),
    "a wrong type in a list": (
        broken('start = { action = "now" }', 'start = { action = "now", files = [1] }'),
        ["start", "'files'", "list"],
    ),
}


@pytest.mark.parametrize("toml, words", BROKEN.values(), ids=BROKEN)
def test_a_broken_section_names_the_place_and_the_name(toml, words):
    with pytest.raises(ValueError) as e:
        read(toml)
    message = str(e.value)
    assert message.startswith("app: ") and message.isprintable()
    for word in words:
        assert word in message


def test_a_section_that_is_no_table_is_refused():
    with pytest.raises(ValueError, match="app: must be a table"):
        app_from_toml("list", commands())
