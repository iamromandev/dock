"""Fixtures for the weights tests: a tiny plugin with [weights] and a matching lock, and a tmp hub."""

import json

import pytest
from hostkit.manifest import Manifest

from weightdata import PLUGIN_TOML, WEIGHTS_TOML, lock_data


@pytest.fixture
def make_plugin(tmp_path):
    def make(weights=WEIGHTS_TOML, lock="default", toml=PLUGIN_TOML, name="plugin"):
        lock = lock_data() if lock == "default" else lock
        root = tmp_path / name
        root.mkdir(exist_ok=True)
        (root / "plugin.toml").write_text(toml + weights)
        (root / "Dockerfile").write_text("FROM scratch\n")
        if lock is not None:
            (root / "weights.lock.json").write_text(json.dumps(lock))
        return root

    return make


@pytest.fixture
def manifest(make_plugin) -> Manifest:
    return Manifest.load(make_plugin())


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "userhome"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.delenv("DOCK_X_CACHE", raising=False)
    return h


@pytest.fixture
def hub(tmp_path, home):  # depends on home: nothing a test writes can reach the real home folder
    return tmp_path / "hub"


@pytest.fixture
def store(tmp_path):
    from hostkit.store import Store

    return Store(tmp_path / "dockhome", notice=lambda _m: None)


class Machine:
    """One dock home with the sample plugin installed, its own hub, and an identity."""

    def __init__(self, store, ident, hub, manifest):
        self.store, self.ident, self.hub, self.manifest = store, ident, hub, manifest
        self.live = None
        self.lines: list[str] = []

    @property
    def spec(self):
        return self.manifest.weights


@pytest.fixture
def world(tmp_path, home, make_plugin):
    """Machines on loopback with real TLS: `machine(name)`, `trust(a, b)` (a accepts b), `serve(m)`."""
    from hostkit.mesh import gateway
    from hostkit.mesh import identity as ident
    from hostkit.mesh.peers import Peer, Peers
    from hostkit.store import Store
    from meshinfo.test_info_op import Live

    from weightdata import CONTENT

    made: list[Machine] = []

    class World:
        def machine(self, name, fill=True):
            store = Store(tmp_path / name, notice=lambda _m: None)
            m = Machine(store, ident.load_or_create(store, name=name), tmp_path / f"hub-{name}", None)
            m.manifest = store.install(make_plugin(name=f"plugin-{name}"))
            if fill:
                self.fill(m)
            made.append(m)
            return m

        def fill(self, m, skip=()):
            from hostkit import weights

            for e in m.spec.lock:
                if e.path not in skip:
                    weights.write_verified(e, [CONTENT[e.path]], m.spec, m.hub)

        def trust(self, a, b):
            """a accepts b's client certificate."""
            Peers(a.store).add(
                Peer(
                    name=b.ident.name,
                    fingerprint=b.ident.fingerprint,
                    address="127.0.0.1",
                    port=0,
                    proto=1,
                    cert_pem=b.ident.cert_pem.decode(),
                )
            )

        def know(self, client, server):
            """client dials server's gateway (which must be serving)."""
            Peers(client.store).add(
                Peer(
                    name=server.ident.name,
                    fingerprint=server.ident.fingerprint,
                    address="127.0.0.1",
                    port=server.live.gw.port,
                    proto=1,
                    cert_pem=server.ident.cert_pem.decode(),
                )
            )

        def serve(self, m, sharing=True, **kw):
            from hostkit.mesh.share import ShareSettings

            if sharing:
                ShareSettings(m.store).set_weights(True)
            gw = gateway.Gateway(
                m.ident,
                Peers(m.store),
                {},
                port=0,
                bind="127.0.0.1",
                emit=m.lines.append,
                store=m.store,
                hub=m.hub,
                **kw,
            )
            m.live = Live(gw)
            assert gw.verify_done.wait(10)
            return m.live

    yield World()
    for m in made:
        if m.live is not None:
            m.live.stop()
