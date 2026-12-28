"""What the catalog offers next to what is installed (`manage.shelf`). Nothing here needs a container runtime."""

from __future__ import annotations

import json

import pytest
from test_catalog import make_plugin

from hostkit import catalog, manage
from hostkit.store import Store

PID = "dev.t.p"


class Home:
    """A throwaway dock home, a catalog folder beside it and the warnings of the last `shelf`."""

    def __init__(self, tmp):
        self.tmp = tmp
        self.store = Store(tmp / "home")
        self.cat = tmp / "cat"
        self.cat.mkdir()
        self.warnings: list[str] = []

    def configure(self, *folders):
        paths = ", ".join(json.dumps(str(f)) for f in folders)
        (self.store.home / "config.toml").write_text(f"[catalog]\npaths = [{paths}]\n")

    def put(self, folder, version="0.1.0", plugin_id=PID, extra="", parent=None):
        root = make_plugin(parent or self.cat, folder, plugin_id, version)
        with (root / "plugin.toml").open("a") as f:
            f.write(extra)
        return root

    def install(self, version="0.1.0", plugin_id=PID, extra="", **kw):
        folder = self.put(f"{plugin_id}-{version}", version, plugin_id, extra, parent=self.tmp / "src")
        return self.store.install(folder, **kw)

    def shelf(self):
        self.warnings = []
        return manage.shelf(self.store, self.warnings.append)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, "builtin_dir", lambda: None)  # the repo's plugins are not these tests' catalog
    return Home(tmp_path)


def server(*args, cmd="serve", port=2000):
    return f"\n[server]\ncmd = {json.dumps(cmd)}\nargs = {json.dumps(list(args))}\nport = {port}\n"


# AC7, R8. Bug caught: the same or an older version is offered as an update, or without [catalog] paths the built-in
# folder is ignored, as `dock plugin update` does.
@pytest.mark.parametrize(("offered", "update"), [("0.2.4", True), ("0.2.3", False), ("0.2.2", False)])
def test_only_a_newer_version_is_an_update_also_without_catalog_paths(home, monkeypatch, offered, update):
    home.install("0.2.3")
    home.put("p", offered)
    monkeypatch.setattr(catalog, "builtin_dir", lambda: home.cat)
    shelf = home.shelf()
    assert {pid: o.manifest.version for pid, o in shelf.updates.items()} == ({PID: offered} if update else {})
    assert shelf.missing == [] and home.warnings == []


# AC11, R13. Bug caught: a plugin that several folders hold gets a command that `dock plugin install <id>` refuses, a
# lower version is offered, or a tie of the newest version loses the update.
def test_missing_plugins_and_updates_are_the_highest_version_and_say_when_several_folders_have_the_id(home):
    home.install("0.1.0", "dev.t.tie")
    home.install("0.1.0", "dev.t.one")
    home.put("one", "0.2.0", "dev.t.one")
    home.put("tie-a", "0.2.0", "dev.t.tie")
    home.put("tie-b", "0.2.0", "dev.t.tie")
    home.put("same-a", "1.0.0", "dev.t.same")
    home.put("same-b", "1.0.0", "dev.t.same")
    home.put("mixed-a", "1.0.0", "dev.t.mixed")
    home.put("mixed-b", "1.1.0", "dev.t.mixed")
    home.put("new", "0.3.0", "dev.t.new")
    home.configure(home.cat)
    shelf = home.shelf()
    assert [(o.manifest.id, o.manifest.version, o.folder.name, o.several) for o in shelf.missing] == [
        ("dev.t.mixed", "1.1.0", "mixed-b", True),
        ("dev.t.new", "0.3.0", "new", False),
        ("dev.t.same", "1.0.0", "same-a", True),
    ]
    assert {p: (o.manifest.version, o.several) for p, o in shelf.updates.items()} == {
        "dev.t.one": ("0.2.0", False),
        "dev.t.tie": ("0.2.0", True),
    }


# AC11, R13. Bug caught: one broken manifest, missing folder or odd version empties the catalog, or goes unsaid.
def test_a_broken_entry_costs_only_itself_and_is_warned_about(home):
    broken = home.put("broken", plugin_id="dev.t.broken")
    (broken / "plugin.toml").write_text("not [ toml")
    binary = home.put("binary", plugin_id="dev.t.binary")
    (binary / "plugin.toml").write_bytes(b"\xff\xfe")
    shapeless = home.put("shapeless", plugin_id="dev.t.shapeless")
    lines = (shapeless / "plugin.toml").read_text().split("[[commands]]")[0]
    (shapeless / "plugin.toml").write_text("commands = [1]\n" + lines)
    odd = home.put("odd", "dev", "dev.t.odd")
    deep = home.put("deep", plugin_id="dev.t.deep")
    (deep / "plugin.toml").write_text("x = " + "[" * 2000 + "]" * 2000)
    home.put("good", plugin_id="dev.t.good")
    home.configure(home.tmp / "nowhere", home.cat)
    shelf = home.shelf()
    assert [o.manifest.id for o in shelf.missing] == ["dev.t.good"]
    assert len(home.warnings) == 6, home.warnings
    for named in (home.tmp / "nowhere", broken, binary, shapeless, odd, deep):
        assert sum(str(named) in w for w in home.warnings) == 1, home.warnings


# R13. Bug caught: a wrong [catalog] table fails the whole list of the client.
def test_a_broken_catalog_table_is_one_warning_and_an_empty_shelf(home):
    home.put("p")
    (home.store.home / "config.toml").write_text('[catalog]\npaths = "x"\n')
    assert home.shelf() == manage.Shelf([], {})
    assert len(home.warnings) == 1 and "[catalog] paths" in home.warnings[0]


# Bug caught: a command with a hidden character is shown as something else than what gets approved, or its arguments
# are joined so that the user cannot tell them apart.
def test_an_own_program_is_shown_quoted_and_an_unprintable_one_is_left_out(home):
    home.put("ok", plugin_id="dev.t.ok", extra=server("a b", "c"))
    bad = home.put("bad", plugin_id="dev.t.bad", extra=server("x\u202ey"))
    home.configure(home.cat)
    (offer,) = home.shelf().missing
    assert manage.program(offer.manifest) == manage.Program("serve 'a b' c", 2000)
    assert len(home.warnings) == 1 and str(bad) in home.warnings[0]


# R27. Bug caught: the app says that a plugin can be installed again when the catalog has only copies that are never
# offered.
def test_only_an_id_with_a_usable_copy_counts_as_held_by_the_catalog(home):
    home.put("beta", "2.0.0-beta", "dev.t.beta")
    home.put("bad", plugin_id="dev.t.bad", extra=server("x\u202ey"))
    home.put("ok", "1.0.0", "dev.t.ok")
    home.put("ok-beta", "2.0.0-beta", "dev.t.ok")
    home.install("1.0.0", "dev.t.ok")
    home.configure(home.cat)
    assert home.shelf().ids == {"dev.t.ok"}


# R8, R18. Bug caught: a grant that the user already gave is asked again, or the own program is one of the grants, so
# that a yes to them would also approve it, whether or not an approval holds.
@pytest.mark.parametrize("approved", [True, False])
def test_an_update_asks_only_for_new_grants_and_never_for_the_program(home, approved):
    old = home.install(
        "0.1.0",
        extra='\n[capabilities]\npermissions = ["network"]\nenv = ["DOCK_A"]\n' + server(),
        server_granted=approved,
    )
    home.put(
        "p",
        "0.2.0",
        extra='\n[capabilities]\npermissions = ["network", "llm"]\nenv = ["DOCK_A", "DOCK_B"]\n' + server(),
    )
    home.configure(home.cat)
    new = home.shelf().updates[PID].manifest
    assert manage.asks(new, old, home.store) == ["perm:llm", "env:DOCK_B"]
    assert manage.asks(new, None, home.store) == ["perm:network", "perm:llm", "env:DOCK_A", "env:DOCK_B"]


# R7, R21. Bug caught: the model plugin that llm.chat starts is not named, is named twice, or needs itself.
def test_needs_names_the_used_servers_and_the_model_plugin(home):
    home.put("a", plugin_id="dev.t.a", extra='\n[capabilities]\npermissions = ["llm"]\n')
    home.put("dock-llm", plugin_id="dev.dock.llm", extra='\n[capabilities]\npermissions = ["llm"]\n')
    b = home.put("b", plugin_id="dev.t.b")
    text = (b / "plugin.toml").read_text()
    (b / "plugin.toml").write_text('uses_servers = ["dev.t.a", "dev.dock.llm"]\n' + text + '\n[capabilities]\npermissions = ["llm"]\n')
    home.configure(home.cat)
    needs = {o.manifest.id: manage.needs(o.manifest) for o in home.shelf().missing}
    assert needs == {"dev.dock.llm": [], "dev.t.a": ["dev.dock.llm"], "dev.t.b": ["dev.t.a", "dev.dock.llm"]}
