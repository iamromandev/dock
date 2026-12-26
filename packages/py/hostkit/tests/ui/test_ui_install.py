"""Installing a plugin with a [commands.ui] section, into a temp dock home. No runtime needed."""

from pathlib import Path

import pytest

from hostkit.manifest import Manifest, ManifestError
from hostkit.store import Store

PLUGINS = Path(__file__).resolve().parents[5] / "plugins"

MANIFEST = """\
id = "dev.dock.sample"
version = "{version}"
api_version = "2"
description = "x"

[run]
container = {{ cmd = "python3", args = ["/plugin/main.py"] }}

[[commands]]
name = "go"
inputs = [{{ name = "prompt", type = "string" }}]
{ui}
"""


def make_plugin(root, version: str, ui: str):
    root.mkdir()
    (root / "plugin.toml").write_text(MANIFEST.format(version=version, ui=ui))
    (root / "Dockerfile").write_text("FROM scratch\n")
    return root


# AC11. Bug caught: a bad section is found only after the installed version was replaced, or not at all.
def test_a_bad_section_fails_the_install_and_the_earlier_version_stays(tmp_path):
    store = Store(tmp_path / "home")
    good = make_plugin(tmp_path / "good", "1.0.0", '[commands.ui]\ntitle = "Go"\n')
    bad = make_plugin(tmp_path / "bad", "1.0.1", '[commands.ui.fields]\nprompt = { widget = "choice" }\n')
    store.install(good)
    with pytest.raises(ManifestError, match=r"plugin\.toml: command 'go': ui field 'prompt': "):
        store.install(bad)
    assert store.index()["dev.dock.sample"]["version"] == "1.0.0"
    assert store.resolve("dev.dock.sample:go")[0].command("go").ui == {"title": "Go"}


# file-picker AC2. Bug caught: a plugin that may not read files installs with a file field, one that may is refused, or a
# `permissions` of a wrong type ends in a traceback.
def test_a_file_field_installs_only_with_the_permission_to_read_files(tmp_path):
    store = Store(tmp_path / "home")
    ui = '[commands.ui.fields]\nprompt = { widget = "file" }\n'
    store.install(make_plugin(tmp_path / "good", "1.0.0", ui + '[capabilities]\npermissions = ["fs:read:in"]\n'))
    for version, caps in (("1.0.1", ""), ("1.0.2", "[capabilities]\npermissions = 5\n")):
        bad = make_plugin(tmp_path / version, version, ui + caps)
        with pytest.raises(ManifestError, match=r"command 'go': ui field 'prompt': .*fs:read:in"):
            store.install(bad)
    assert store.index()["dev.dock.sample"]["version"] == "1.0.0"
    assert store.resolve("dev.dock.sample:go")[0].command("go").ui == {"fields": {"prompt": {"widget": "file"}}}


# R20, R13. Bug caught: a command without a section gets one.
def test_a_command_without_a_section_has_no_ui(tmp_path):
    assert Manifest.load(make_plugin(tmp_path / "p", "1.0.0", "")).command("go").ui is None


# AC19, R21. Bug caught: the section of a real plugin is refused, or a key of it is misspelt and dropped.
def test_the_image_manifest_loads_with_its_form():
    ui = Manifest.load(PLUGINS / "image").command("image").ui
    assert ui is not None
    assert (ui["title"], ui["submit"]) == ("Create image", "Generate")
    fields = ui["fields"]
    assert fields["prompt"]["widget"] == "multiline"
    for side in ("width", "height"):
        keys = fields[side]
        assert (keys["widget"], keys["min"], keys["max"], keys["step"]) == ("slider", 256, 2048, 16), side
    assert (fields["steps"]["min"], fields["steps"]["max"]) == (1, 50)
    assert fields["seed"] == {"label": "Seed", "group": "Advanced", "min": 0, "max": 2**32 - 1}
    assert [n for n, f in fields.items() if f.get("group") == "Advanced"] == ["output", "steps", "seed", "model"]


# AC20, R22. Bug caught: the section of a real plugin is refused, or a key of it is misspelt and dropped.
def test_the_music_manifest_loads_with_its_form():
    ui = Manifest.load(PLUGINS / "music").command("music").ui
    assert ui is not None
    assert (ui["title"], ui["submit"]) == ("Create music", "Generate")
    assert ui["fields"] == {
        "prompt": {"label": "Prompt", "widget": "multiline"},
        "seconds": {"label": "Seconds", "widget": "slider", "min": 1, "max": 90},
        "seed": {"label": "Seed", "group": "Advanced", "min": 0, "max": 2**32 - 1},
        "output": {"label": "File name", "group": "Advanced"},
    }


# AC21, R23. Bug caught: as above.
def test_the_story_manifest_loads_with_its_form():
    ui = Manifest.load(PLUGINS / "story").command("story").ui
    assert ui is not None
    assert (ui["title"], ui["submit"]) == ("Write story", "Write")
    assert ui["fields"] == {
        "prompt": {"label": "Prompt", "widget": "multiline"},
        "audience": {"label": "Audience", "widget": "choice", "choices": ["kids", "adult"]},
        "length": {"label": "Length", "widget": "choice", "choices": ["short", "medium", "long"]},
        "output": {"label": "File name", "group": "Advanced"},
    }


# file-picker AC20, R20. Bug caught: the section of a real plugin is refused, or a key of it is misspelt and dropped.
def test_the_transcribe_manifest_loads_with_its_form():
    ui = Manifest.load(PLUGINS / "transcribe").command("transcribe").ui
    assert ui is not None
    assert (ui["title"], ui["submit"]) == ("Transcribe", "Transcribe")
    assert ui["fields"] == {
        "file": {"label": "File", "widget": "file"},
        "format": {"label": "Formats", "help": "txt, srt or vtt, separated by commas"},
        "language": {"label": "Language", "group": "Advanced", "help": "A code such as en; found by itself when empty"},
        "output": {"label": "File name", "group": "Advanced"},
    }


# file-picker AC21, R21. Bug caught: as above.
def test_the_convert_manifest_loads_with_its_form():
    ui = Manifest.load(PLUGINS / "convert").command("convert").ui
    assert ui is not None
    assert (ui["title"], ui["submit"]) == ("Convert media", "Convert")
    targets = ["mp3", "m4a", "aac", "wav", "flac", "ogg", "opus", "mp4", "mkv", "webm", "mov", "gif"]
    assert ui["fields"] == {
        "file": {"label": "File", "widget": "file"},
        "to": {"label": "Format", "widget": "choice", "choices": targets},
        "start": {"label": "Start", "group": "Advanced", "help": "ss, mm:ss or hh:mm:ss, such as 90 or 1:30"},
        "end": {"label": "End", "group": "Advanced", "help": "ss, mm:ss or hh:mm:ss, such as 90 or 1:30"},
        "size": {"label": "Size", "group": "Advanced", "help": "Height of a video or gif, 16p to 4320p, such as 720p"},
        "quality": {"label": "Quality", "widget": "choice", "choices": ["low", "medium", "high"]},
        "out": {"label": "File name", "group": "Advanced"},
    }


# file-picker AC22, R22. Bug caught: as above.
def test_the_subtitle_manifest_loads_with_its_form():
    ui = Manifest.load(PLUGINS / "subtitle").command("subtitle").ui
    assert ui is not None
    assert (ui["title"], ui["submit"]) == ("Add subtitles", "Add subtitles")
    assert ui["fields"] == {
        "video": {"label": "Video", "widget": "file", "accept": ["mp4", "mov", "mkv", "webm"]},
        "subs": {"label": "Subtitles", "widget": "file", "accept": ["srt", "vtt"]},
        "burn": {"label": "Burn into the picture"},
        "lang": {"label": "Language", "group": "Advanced", "help": "2 or 3 lowercase letters, such as en or eng"},
        "output": {"label": "File name", "group": "Advanced"},
    }


# file-picker AC23, R23. Bug caught: as above.
def test_the_describe_manifest_loads_with_its_form():
    ui = Manifest.load(PLUGINS / "describe").command("describe").ui
    assert ui is not None
    assert (ui["title"], ui["submit"]) == ("Describe images", "Describe")
    images = ["heic", "heif", "jpg", "jpeg", "png", "webp", "tif", "tiff", "avif"]
    assert ui["fields"] == {
        "files": {"label": "Images", "widget": "file", "accept": images},
        "subfolders": {
            "label": "Include subfolders", "group": "Advanced",
            "help": "Also use images in the folders inside a named folder; no effect on chosen files",
        },
        "model": {"label": "Model", "group": "Advanced", "help": "A vision model of Ollama; qwen2.5vl:7b when empty"},
        "output": {"label": "File name", "group": "Advanced"},
        "forget": {
            "label": "Forget remembered descriptions", "group": "Advanced",
            "help": "Stands alone: choose no images and leave the rest empty",
        },
    }
