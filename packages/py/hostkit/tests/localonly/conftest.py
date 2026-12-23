"""Fixtures for the `[server] local_only` tests: a real Store in a temp home and small plugins installed in it."""

import pytest
from hostkit.store import Store


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "home", notice=lambda _m: None)


@pytest.fixture
def install(store, tmp_path):
    """install(name, local_only=..., port=..., uses=...) installs dev.dock.<name> 1.0 with an approved [server] and a
    command <name>, using the servers of the plugins `uses`; called again it replaces the install, as a reinstall does."""

    def make(name: str, *, local_only: bool = False, port: int = 7999, uses: tuple[str, ...] = ()) -> str:
        root = tmp_path / "plugins" / name
        root.mkdir(parents=True, exist_ok=True)
        (root / "plugin.toml").write_text(
            f'id = "dev.dock.{name}"\nversion = "1.0"\napi_version = "2"\ndescription = "a sample"\n'
            f"uses_servers = {[f'dev.dock.{u}' for u in uses]}\n\n"
            '[run]\ncontainer = { cmd = "python3", args = ["/plugin/main.py"] }\n\n'
            f'[server]\ncmd = "true"\nport = {port}\n'
            + ("local_only = true\n" if local_only else "")
            + f'\n[[commands]]\nname = "{name}"\nsummary = "do it"\n'
        )
        (root / "Dockerfile").write_text("FROM scratch\n")
        return store.install(root, server_granted=True).id

    return make
