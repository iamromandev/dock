"""The `plugins` message: what a client learns about the installed plugins and the catalog. No plugin is started."""

from __future__ import annotations

import json
import time

import dockenv
import pytest
import serverkit
from hostkit import catalog
from hostkit.store import Store
from serverkit import Client

from src.client import listing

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
    with (dm / "plugin.toml").open("a") as out:
        out.write(caps('["llm"]'))
    store = Store(dockenv.make_home("dock-server-", convert, dm))
    with serverkit.running(store) as (url, _srv):
        c = Client(url)
        c.hello()
        by_id = {p["id"]: p for p in listed(c)["plugins"]}
    first = by_id["dev.dock.convert"]
    assert (first["version"], first["description"]) == ("0.2.4", "Converts\ufffd files")
    assert first["commands"][0]["keywords"] == ["mp3", "a\ufffdb"]
    assert by_id["dev.dock.dm"]["commands"][0]["keywords"] == []
    assert by_id["dev.dock.dm"]["needs"] == ["dev.dock.llm"] and "needs" not in first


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
    assert "installed" not in before and "installed" not in after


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


def catalog_home(tmp_path, monkeypatch, installed=(), offered=()):
    """A store with `installed` plugin folders and a [catalog] folder `cat` that holds `offered` ones."""
    monkeypatch.setattr(catalog, "builtin_dir", lambda: None)  # the repo's plugins are not these tests' catalog
    store = Store(dockenv.make_home("dock-server-", *installed))
    cat = tmp_path / "cat"
    cat.mkdir(exist_ok=True)
    dockenv.add_config(store.home, f"[catalog]\npaths = [{json.dumps(str(cat))}]\n")
    return store, cat


def offer(tmp_path, folder, name, version, extra="", uses="", **kw):
    """A catalog plugin in `cat/folder`, with `extra` tables after its command."""
    root = tmp_path / "cat"
    root.mkdir(exist_ok=True)
    made = plugin(root, name, version, **kw).rename(root / folder)
    text = (made / "plugin.toml").read_text()
    (made / "plugin.toml").write_text(uses + text + extra)
    return made


def source(tmp_path, name, version="1.0.0", extra=""):
    """A plugin folder outside the catalog, to install from."""
    root = tmp_path / "src"
    root.mkdir(exist_ok=True)
    made = plugin(root, name, version)
    with (made / "plugin.toml").open("a") as f:
        f.write(extra)
    return made


def caps(permissions="[]", env="[]"):
    return f"\n[capabilities]\npermissions = {permissions}\nenv = {env}\n"


SERVER = '\n[server]\ncmd = "serve"\nargs = ["a b"]\nport = {port}\n'


def ask_catalog(store) -> dict:
    with serverkit.running(store) as (url, _srv):
        c = Client(url)
        c.hello()
        return listed(c, catalog=True)


def test_the_catalog_lists_what_is_not_installed_with_what_it_asks_for_and_no_folder(tmp_path, monkeypatch):
    # bug: an installed plugin is offered again, a grant or need is missing, or a host folder reaches the client
    store, _ = catalog_home(tmp_path, monkeypatch, [source(tmp_path, "dm")])
    offer(tmp_path, "dm", "dm", "1.0.0")
    offer(
        tmp_path,
        "bg",
        "bg",
        "0.1.0",
        caps('["network", "llm"]', '["DOCK_BG_URL"]') + SERVER.format(port=2000),
        description=r'"Cuts\u001b out"',
        keywords='keywords = ["cut"]\n[commands.ui]\ntitle = "Cut out"',
        summary='"s\\u202e"',
    )
    reply = ask_catalog(store)
    assert reply["available"] == [
        {
            "id": "dev.dock.bg",
            "version": "0.1.0",
            "description": "Cuts\ufffd out",
            "grants": ["perm:network", "perm:llm", "env:DOCK_BG_URL"],
            "needs": ["dev.dock.llm"],
            "program": {"command": "serve 'a b'", "port": 2000},
            "commands": [{"name": "bg", "summary": "s\ufffd", "keywords": ["cut"], "title": "Cut out"}],
        }
    ]
    text = json.dumps(reply)
    for folder in (tmp_path, store.home):
        assert str(folder) not in text and str(folder.resolve()) not in text


@pytest.mark.parametrize(("offered", "newer"), [("0.2.4", True), ("0.2.3", False), ("0.2.2", False)])
def test_an_installed_plugin_gets_an_update_with_only_the_new_grants(tmp_path, monkeypatch, offered, newer):
    # bug: the same version counts as newer, or the update asks for what the user already gave
    old = source(tmp_path, "img", "0.2.3", caps('["network"]'))
    store, _ = catalog_home(tmp_path, monkeypatch, [old])
    offer(tmp_path, "img", "img", offered, caps('["network", "llm"]'))
    reply = ask_catalog(store)
    update = {"version": "0.2.4", "adds": ["perm:llm"], "needs": ["dev.dock.llm"]}
    assert reply["plugins"][0].get("update") == (update if newer else None)
    assert reply["available"] == []


@pytest.mark.parametrize(("approved", "port", "asked"), [(True, 2000, False), (True, 2001, True), (False, 2000, True)])
def test_an_own_program_is_sent_with_an_update_only_while_it_needs_a_yes(
    tmp_path, monkeypatch, approved, port, asked
):
    # bug: an approval that holds is asked again, or a new port or a missing approval passes without a question
    monkeypatch.setattr(catalog, "builtin_dir", lambda: None)
    store, _ = catalog_home(tmp_path, monkeypatch)
    store.install(source(tmp_path, "img", "0.1.0", SERVER.format(port=2000)), server_granted=approved)
    offer(tmp_path, "img", "img", "0.2.0", SERVER.format(port=port))
    (listed_plugin,) = ask_catalog(store)["plugins"]
    assert listed_plugin["program"] == {"command": "serve 'a b'", "port": 2000, "approved": approved}
    assert listed_plugin["update"].get("program") == ({"command": "serve 'a b'", "port": port} if asked else None)


def test_a_double_or_broken_entry_costs_only_itself_and_the_log_names_it(tmp_path, monkeypatch, caplog):
    # bug: a broken entry empties the catalog, goes unsaid, or a double one looks installable by its id
    store, cat = catalog_home(tmp_path, monkeypatch)
    dockenv.add_config(store.home, "")
    offer(tmp_path, "twice-a", "twice", "1.0.0")
    offer(tmp_path, "twice-b", "twice", "1.0.0")
    offer(tmp_path, "good", "good", "1.0.0")
    broken = offer(tmp_path, "broken", "broken", "1.0.0")
    (broken / "plugin.toml").write_text("not [ toml")
    config = store.home / "config.toml"
    nowhere = tmp_path / "nowhere"
    config.write_text(config.read_text().replace(json.dumps(str(cat)), f"{json.dumps(str(nowhere))}, {json.dumps(str(cat))}"))
    by_id = {p["id"]: p for p in ask_catalog(store)["available"]}
    assert sorted(by_id) == ["dev.dock.good", "dev.dock.twice"]
    assert by_id["dev.dock.twice"]["several"] is True and "several" not in by_id["dev.dock.good"]
    assert str(nowhere) in caplog.text and str(broken.resolve()) in caplog.text


def test_a_broken_installed_plugin_with_a_newer_version_is_listed_without_commands(tmp_path, monkeypatch):
    # bug: a plugin that no longer loads cannot be updated from the app, or shows as not installed
    store, _ = catalog_home(tmp_path, monkeypatch, [source(tmp_path, "old"), source(tmp_path, "same")])
    for name in ("old", "same"):
        (store.get(f"dev.dock.{name}").root / "plugin.toml").write_text("not [ toml")
    offer(tmp_path, "old", "old", "1.1.0", caps('["network"]'))
    offer(tmp_path, "same", "same", "1.0.0")
    reply = ask_catalog(store)
    assert reply["plugins"] == [
        {
            "id": "dev.dock.old",
            "version": "1.0.0",
            "description": "",
            "commands": [],
            "update": {"version": "1.1.0", "adds": ["perm:network"]},
            "in_catalog": True,
        }
    ]
    assert reply["available"] == []
    assert reply["installed"] == ["dev.dock.old", "dev.dock.same"]


def test_an_update_from_several_catalog_folders_says_so(tmp_path, monkeypatch):
    # bug: the app offers `dock plugin install <id>`, which the terminal refuses for a double id
    store, _ = catalog_home(tmp_path, monkeypatch, [source(tmp_path, "img")])
    offer(tmp_path, "img-a", "img", "1.1.0")
    offer(tmp_path, "img-b", "img", "1.1.0")
    (listed_plugin,) = ask_catalog(store)["plugins"]
    assert listed_plugin["update"]["several"] is True


def test_the_update_of_a_plugin_of_an_old_protocol_adds_only_what_it_was_not_granted(tmp_path, monkeypatch):
    # bug: the old manifest is not read, so what the user already gave is asked for again
    store, _ = catalog_home(tmp_path, monkeypatch, [source(tmp_path, "img", extra=caps('["network"]'))])
    manifest = store.get("dev.dock.img").root / "plugin.toml"
    manifest.write_text(manifest.read_text().replace('api_version = "2"', 'api_version = "1"'))
    offer(tmp_path, "img", "img", "2.0.0", caps('["network", "llm"]'))
    (listed_plugin,) = ask_catalog(store)["plugins"]
    assert listed_plugin["commands"] == [] and listed_plugin["update"]["adds"] == ["perm:llm"]


def test_an_installed_manifest_of_the_wrong_shape_does_not_cost_the_client_the_list(tmp_path):
    # bug: bytes that are no text, or a command that is no table, raise what nobody expects and fail the whole list
    names = ("bytes", "shape", "dm")
    store = Store(dockenv.make_home("dock-server-", *(plugin(tmp_path, n) for n in names)))
    (store.get("dev.dock.bytes").root / "plugin.toml").write_bytes(b"\xff\xfe")
    shape = store.get("dev.dock.shape").root / "plugin.toml"
    shape.write_text("commands = [1]\n" + shape.read_text().split("[[commands]]")[0])
    with serverkit.running(store) as (url, _srv):
        c = Client(url)
        c.hello()
        reply = listed(c)
    assert [p["id"] for p in reply["plugins"]] == ["dev.dock.dm"]


def test_a_list_that_fails_is_answered_with_the_id_of_its_request(tmp_path, monkeypatch):
    # bug: the client cannot tell which request failed, so it waits for that list for ever
    def broken(*_args):
        raise RuntimeError("boom")

    store = Store(dockenv.make_home("dock-server-", plugin(tmp_path, "dm")))
    with serverkit.running(store) as (url, _srv):
        c = Client(url)
        c.hello()
        with monkeypatch.context() as m:
            m.setattr(listing, "installed", broken)
            c.send(type="list", id="L7")
            c.send(type="list", id=["no string"])
            failed, unnamed = c.recv(), c.recv()
        assert (failed["type"], failed["code"], failed["id"]) == ("error", "internal", "L7")
        assert unnamed["code"] == "internal" and "id" not in unnamed
        assert "boom" not in failed["message"]
        assert [p["id"] for p in listed(c)["plugins"]] == ["dev.dock.dm"]


def test_only_true_asks_for_the_catalog(tmp_path, monkeypatch):
    # bug: any value of `catalog` is taken as a yes, against the protocol
    store, _ = catalog_home(tmp_path, monkeypatch, [source(tmp_path, "dm")])
    offer(tmp_path, "new", "new", "1.0.0")
    with serverkit.running(store) as (url, _srv):
        c = Client(url)
        c.hello()
        for value in (False, 1, "true"):
            assert "available" not in listed(c, catalog=value)
        assert [p["id"] for p in listed(c, catalog=True)["available"]] == ["dev.dock.new"]


def test_a_list_with_33_catalog_and_14_installed_plugins_takes_at_most_a_second(tmp_path, monkeypatch):
    # bug: the catalog is read once per installed plugin
    old = [source(tmp_path, f"p{n}", "1.0.0") for n in range(14)]
    store, _ = catalog_home(tmp_path, monkeypatch, old)
    for n in range(33):
        offer(tmp_path, f"p{n}", f"p{n}", "1.1.0", caps('["network"]'))
    with serverkit.running(store) as (url, _srv):
        c = Client(url)
        c.hello()
        start = time.monotonic()
        reply = listed(c, catalog=True)
        took = time.monotonic() - start
    assert len(reply["available"]) == 19 and sum("update" in p for p in reply["plugins"]) == 14
    assert took < 1, took


def test_an_installed_plugin_says_whether_the_catalog_holds_it(tmp_path, monkeypatch):
    # bug: only a newer version or a single folder counts, so the app says that a plugin cannot be installed again
    names = ("older", "same", "newer", "twice", "gone", "broken")
    store, _ = catalog_home(tmp_path, monkeypatch, [source(tmp_path, n) for n in names])
    for folder, name, version in (
        ("older", "older", "0.9.0"),
        ("same", "same", "1.0.0"),
        ("newer", "newer", "1.1.0"),
        ("twice-a", "twice", "1.0.0"),
        ("twice-b", "twice", "0.9.0"),
        ("broken", "broken", "1.1.0"),
    ):
        offer(tmp_path, folder, name, version)
    (store.get("dev.dock.broken").root / "plugin.toml").write_text("not [ toml")
    said = {p["id"].removeprefix("dev.dock."): p.get("in_catalog") for p in ask_catalog(store)["plugins"]}
    assert said == {"older": True, "same": True, "newer": True, "twice": True, "gone": None, "broken": True}
    with serverkit.running(store) as (url, _srv):
        c = Client(url)
        c.hello()
        assert all("in_catalog" not in p for p in listed(c)["plugins"])


APP = """
[app]
title = "Radio"
screen = "{screen}"
command = "{name}"
colour = "blue"

[app.tables]
t = ["a"]

[[app.tabs]]
title = "All"
table = "t"
line = "{{a}}"
"""


def test_list_carries_the_checked_app_section_and_nothing_for_an_unknown_screen(tmp_path):
    # bug: the app never learns of the screen, gets unknown keys, or a plugin without a screen gets the key
    folders = [plugin(tmp_path, name) for name in ("radio", "grid", "image")]
    for folder, screen in zip(folders, ("list", "grid"), strict=False):
        with (folder / "plugin.toml").open("a") as out:
            out.write(APP.format(name=folder.name, screen=screen))
    by_id = {p["id"]: p for p in listing.installed(Store(dockenv.make_home("dock-server-", *folders)), print)}
    assert by_id["dev.dock.radio"]["app"] == {
        "title": "Radio",
        "screen": "list",
        "command": "radio",
        "tables": {"t": ["a"]},
        "tabs": [{"title": "All", "table": "t", "line": "{a}", "buttons": [], "actions": []}],
    }
    assert "app" not in by_id["dev.dock.grid"] and "app" not in by_id["dev.dock.image"]
