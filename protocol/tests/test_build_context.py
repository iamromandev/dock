"""A plugin that declares kit = "dock_plugin" is built from a copy that holds the kit, with no Docker needed."""

from pathlib import Path

import pytest

from conformance import runtime

KIT = Path(runtime.__file__).resolve().parents[2] / "packages" / "py" / "plugin-kit" / "src" / "dock_plugin"


def test_kit_plugin_is_built_from_a_copy_with_the_kit_and_plain_ones_in_place(tmp_path):
    plugin = tmp_path / "p"
    plugin.mkdir()
    (plugin / "plugin.toml").write_text(
        'id = "dev.t.p"\nversion = "1"\nkit = "dock_plugin"\n[run]\ncontainer = { cmd = "x" }\n'
    )
    assert runtime.load_manifest(plugin).kit == "dock_plugin"
    with runtime.build_context(plugin) as ctx:
        assert ctx != plugin and (ctx / "plugin.toml").is_file()
        assert {p.name for p in (ctx / "dock_plugin").glob("*.py")} == {p.name for p in KIT.glob("*.py")}
    assert not ctx.exists() and not (plugin / "dock_plugin").exists()

    (plugin / "plugin.toml").write_text('id = "dev.t.p"\nversion = "1"\n[run]\ncontainer = { cmd = "x" }\n')
    with runtime.build_context(plugin) as ctx:
        assert ctx == plugin


def make(tmp_path, kit_line='kit = "dock_plugin"\n'):
    plugin = tmp_path / "p"
    (plugin / ".git").mkdir(parents=True)
    (plugin / ".git" / "x").write_text("x")
    (plugin / "plugin.toml").write_text(
        f'id = "dev.t.p"\nversion = "1"\n{kit_line}[run]\ncontainer = {{ cmd = "x" }}\n'
    )
    return plugin


def test_context_ignores_what_the_store_ignores_and_writes_the_note(tmp_path):
    with runtime.build_context(make(tmp_path)) as ctx:
        assert not (ctx / ".git").exists()
        assert (ctx / "dock_plugin" / "VENDORED").read_text().startswith("dock added this folder")


def test_other_kit_value_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="kit"):
        runtime.load_manifest(make(tmp_path, 'kit = "other"\n'))


def test_context_is_removed_when_the_body_raises_even_if_read_only(tmp_path):
    seen = []
    with pytest.raises(RuntimeError):
        with runtime.build_context(make(tmp_path)) as ctx:
            seen.append(ctx)
            (ctx / "dock_plugin").chmod(0o500)
            raise RuntimeError("boom")
    assert not seen[0].exists()
