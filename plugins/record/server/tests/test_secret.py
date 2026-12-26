"""Where the token goes and how it is written."""

import re
import stat

import pytest

import secret


def install(home, parent="plugin", folder="0.1.0"):
    """A folder that says it is dev.dock.record 0.1.0, at <home>/<parent>/dev.dock.record/<folder>."""
    root = home / parent / "dev.dock.record" / folder
    root.mkdir(parents=True)
    (root / "plugin.toml").write_text('id = "dev.dock.record"\nversion = "0.1.0"\n')
    return root


def test_the_data_folder_is_found_from_the_installed_folder(tmp_path):
    assert secret.data_folder(install(tmp_path)) == tmp_path / "data" / "dev.dock.record"


@pytest.mark.parametrize("where", [{"parent": "plugins"}, {"folder": "0.2.0"}], ids=["not a store", "other version"])
def test_a_folder_that_is_not_an_install_is_refused(tmp_path, where):
    with pytest.raises(ValueError, match="--data-dir"):
        secret.data_folder(install(tmp_path, **where))


def test_the_token_file_is_private_and_holds_a_new_256_bit_token_each_time(tmp_path):
    folder = tmp_path / "data" / "dev.dock.record"  # not there yet: the helper can start before the first container
    first = secret.write(folder)
    second = secret.write(folder)
    assert first != second
    assert re.fullmatch(r"[0-9a-f]{64}", second)
    assert (folder / "token").read_text() == second
    assert stat.S_IMODE((folder / "token").stat().st_mode) == 0o600
    assert [p.name for p in folder.iterdir()] == ["token"]  # no temporary file is left


def test_a_link_in_place_of_the_token_is_replaced_and_its_target_kept(tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("mine")
    folder = tmp_path / "data"
    folder.mkdir()
    (folder / "token").symlink_to(outside)
    token = secret.write(folder)
    assert outside.read_text() == "mine"
    assert not (folder / "token").is_symlink()
    assert (folder / "token").read_text() == token
