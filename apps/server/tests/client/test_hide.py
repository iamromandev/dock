import tempfile
from pathlib import Path

import pytest
import serverkit
from hostkit import catalog
from hostkit.manifest import ManifestError
from hostkit.store import Store

from src.client.hide import hide


def test_no_host_folder_is_left_in_a_reason(tmp_path, monkeypatch):
    # bug: a folder is hidden only as written or only with its links resolved, or one that no setting names is left
    monkeypatch.setattr(catalog, "builtin_dir", lambda: None)
    real = tmp_path / "real"
    (real / "cat").mkdir(parents=True)
    elsewhere = tmp_path / "else where" / "p"
    elsewhere.mkdir(parents=True)
    (elsewhere / "plugin.toml").write_text("x")
    (real / "cat" / "p").symlink_to(elsewhere)
    link = tmp_path / "link"
    link.symlink_to(real)
    store = Store(link / "home")
    (store.home / "config.toml").write_text(f'[catalog]\npaths = ["{link / "cat"}"]\n')
    cfg = serverkit.make_config(store)
    temp = Path(tempfile.gettempdir())
    folders = [store.home, store.home.resolve(), link / "cat", real / "cat", elsewhere, temp, temp.resolve(), Path.home()]
    for folder in folders:
        assert hide(f"cannot read {folder}/x: no", cfg, store) == "cannot read <dock>/x: no", folder
    text = "p: symlink a/b points outside (/Volumes/My Disk/x), '/opt/my own/y' or /srv/z; it holds perm:fs:read:in"
    assert hide(text, cfg, store) == (
        "p: symlink a/b points outside (<dock>), '<dock>' or <dock>; it holds perm:fs:read:in"
    )
    assert hide("points outside (../../other/x)", cfg, store) == "points outside (<dock>)"


@pytest.mark.parametrize(
    "target",
    [
        "sub/../../../Volumes/Secret (old)/x",
        "~/../../secret",
        "/opt/a (b)/secret",
        "../secret); plugin folders must (secret); plugin folders must/secret",
        "two\nlines/../../../secret",
    ],
)
def test_nothing_of_the_target_of_an_escaping_link_is_left(tmp_path, target):
    # bug: only a target that looks like a path is hidden, or only up to a bracket or to text that ends the reason
    store = Store(tmp_path / "home")
    folder = tmp_path / "p"
    folder.mkdir()
    (folder / "plugin.toml").write_text(
        'id = "dev.t.p"\nversion = "1"\napi_version = "2"\n[run]\ncontainer = { cmd = "x" }\n[[commands]]\nname = "c"\n'
    )
    (folder / "Dockerfile").write_text("FROM scratch\n")
    (folder / "evil").symlink_to(target)
    with pytest.raises(ManifestError) as e:
        store.install(folder)
    text = hide(str(e.value), serverkit.make_config(store), store)
    assert text.partition(": ")[2] == (
        "symlink evil points outside the plugin folder (<dock>); plugin folders must hold their files, "
        "not links to the host"
    )


def test_a_bare_path_with_a_space_is_hidden_to_the_next_punctuation(tmp_path):
    # bug: only the first word of a folder with a space in its name is hidden
    store = Store(tmp_path / "home")
    cfg = serverkit.make_config(store)
    assert hide("cannot read /Volumes/My Disk/x: no", cfg, store) == "cannot read <dock>: no"
    assert hide("no space on /Volumes/My Disk", cfg, store) == "no space on <dock>"


@pytest.mark.parametrize(
    "text", ["and/or 1/2", "Permission denied", "<dock>/x", "no answer from http://127.0.0.1:80/health in 5 s"]
)
def test_other_text_stays(tmp_path, text):
    # bug: any slash is taken for a folder, so a reason cannot be read
    store = Store(tmp_path / "home")
    assert hide(text, serverkit.make_config(store), store) == text
