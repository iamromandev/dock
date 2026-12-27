"""The `plugins` message: what a client learns about the installed plugins. No plugin is started."""

from __future__ import annotations

import dockenv
import serverkit
from hostkit.store import Store
from serverkit import Client

MANIFEST = """\
id = "dev.dock.{name}"
version = "{version}"
api_version = "2"
description = {description}

[run]
container = {{ cmd = "python3", args = ["/plugin/main.py"] }}

[[commands]]
name = "{name}"
summary = {summary}
{keywords}
"""


def plugin(root, name, version="1.0.0", description='"d"', keywords="", summary='"s"'):
    folder = root / name
    folder.mkdir()
    text = MANIFEST.format(name=name, version=version, description=description, keywords=keywords, summary=summary)
    (folder / "plugin.toml").write_text(text)
    (folder / "Dockerfile").write_text("FROM scratch\n")
    return folder


def listed(c, **more) -> dict:
    c.send(type="list", id="L", **more)
    return c.recv()


def test_list_carries_version_description_and_keywords_with_hidden_characters_replaced(tmp_path):
    # bug: a new field is missing, or a control character of a manifest reaches the client
    convert = plugin(
        tmp_path, "convert", "0.2.4", r'"Converts\u001b files"', r'keywords = ["mp3", "a\u202eb"]'
    )
    dm = plugin(tmp_path, "dm", "0.8.0")
    store = Store(dockenv.make_home("dock-server-", convert, dm))
    with serverkit.running(store) as (url, _srv):
        c = Client(url)
        c.hello()
        by_id = {p["id"]: p for p in listed(c)["plugins"]}
    first = by_id["dev.dock.convert"]
    assert (first["version"], first["description"]) == ("0.2.4", "Converts\ufffd files")
    assert first["commands"][0]["keywords"] == ["mp3", "a\ufffdb"]
    assert by_id["dev.dock.dm"]["commands"][0]["keywords"] == []


def test_a_plugin_installed_by_another_process_is_in_the_next_list(tmp_path):
    # bug: the server keeps the list it read first, or a plain `list` gets the catalog too
    store = Store(dockenv.make_home("dock-server-", plugin(tmp_path, "dm")))
    with serverkit.running(store) as (url, _srv):
        c = Client(url)
        c.hello()
        before = listed(c)
        Store(store.home).install(plugin(tmp_path, "later"))
        after = listed(c)
    assert [p["id"] for p in before["plugins"]] == ["dev.dock.dm"]
    assert [p["id"] for p in after["plugins"]] == ["dev.dock.dm", "dev.dock.later"]
    assert "available" not in before and "available" not in after


def test_a_command_that_only_the_index_knows_does_not_cost_the_client_the_list(tmp_path):
    # bug: a plugin updated in a terminal between the read of the index and of its manifest fails the whole list
    store = Store(dockenv.make_home("dock-server-", plugin(tmp_path, "dm")))
    index = store.index()
    index["dev.dock.dm"]["commands"]["gone"] = "s"
    store._save_index(index)
    with serverkit.running(store) as (url, _srv):
        c = Client(url)
        c.hello()
        reply = listed(c)
    assert [x["name"] for x in reply["plugins"][0]["commands"]] == ["dm"]


def test_a_summary_is_cleaned_and_one_that_is_no_text_is_sent_empty(tmp_path):
    # bug: a control character reaches the client, or a number makes the app drop the whole message
    dirty = plugin(tmp_path, "dirty", summary=r'"a\u001bb"')
    number = plugin(tmp_path, "number", summary="5")
    store = Store(dockenv.make_home("dock-server-", dirty, number))
    with serverkit.running(store) as (url, _srv):
        c = Client(url)
        c.hello()
        by_id = {p["id"]: p["commands"][0]["summary"] for p in listed(c)["plugins"]}
    assert by_id == {"dev.dock.dirty": "a\ufffdb", "dev.dock.number": ""}
