"""mDNS announce and browse, against a fake zeroconf backend (no multicast in the tests)."""

import pytest
from hostkit.mesh import discovery
from hostkit.mesh.wire import MESH_PROTO, MeshError


class FakeBackend:
    def __init__(self, found=()):
        self.found, self.registered, self.events = list(found), [], []

    def register(self, name, addresses, port, properties):
        self.registered.append((name, list(addresses), port, dict(properties)))

    def unregister(self, name):
        self.events.append(("unregister", name))

    def browse(self, timeout):
        self.events.append(("browse", timeout))
        return self.found

    def close(self):
        self.events.append(("close",))


def _found(name="alpha", addresses=("10.0.0.5",), port=7900, **props):
    props = {"proto": "1", "fp": "SHA256:abc", "role": "pairing"} | props
    return discovery.Found(name, list(addresses), port, props)


def test_announce_registers_the_service_with_proto_fp_and_role_and_the_closer_withdraws_it():
    # bug: a missing TXT key leaves browsers unable to tell hosts from joiners; a closer that skips unregister leaves a ghost
    backend = FakeBackend()
    close = discovery.announce(
        "alpha", 7900, "pairing", "SHA256:abc", factory=lambda: backend, addresses=["10.0.0.5"]
    )
    name, addresses, port, props = backend.registered[0]
    assert (name, addresses, port) == ("alpha", ["10.0.0.5"], 7900)
    assert props == {"proto": str(MESH_PROTO), "fp": "SHA256:abc", "role": "pairing"}
    close()
    close()  # twice is harmless
    assert backend.events == [("unregister", "alpha"), ("close",)]


def test_browse_returns_name_address_port_fingerprint_and_role():
    # bug: tuple fields in the wrong order feed the wrong address to the pairing
    backend = FakeBackend(
        [_found(), _found("beta", ("fe80::1", "10.0.0.6"), 7901, role="serving", fp="SHA256:def")]
    )
    got = discovery.browse(0.5, factory=lambda: backend)
    assert got == [
        ("alpha", "10.0.0.5", 7900, "SHA256:abc", "pairing"),
        ("beta", "10.0.0.6", 7901, "SHA256:def", "serving"),
    ]
    assert ("browse", 0.5) in backend.events and backend.events[-1] == ("close",)


def test_browse_skips_entries_it_cannot_use():
    # bug: one malformed announcement from a stranger crashes `dock mesh join`
    backend = FakeBackend(
        [_found(fp=""), _found(role=""), _found(addresses=()), _found(port=0), _found("good")]
    )
    assert [f[0] for f in discovery.browse(factory=lambda: backend)] == ["good"]


def test_a_backend_that_fails_is_a_discovery_error():
    # bug: a machine without multicast crashes with a traceback instead of saying to use --address
    def broken():
        raise OSError("no multicast")

    with pytest.raises(discovery.DiscoveryError, match="--address"):
        discovery.browse(factory=broken)
    with pytest.raises(MeshError):
        discovery.announce("alpha", 7900, "pairing", "SHA256:abc", factory=broken, addresses=["10.0.0.5"])


def test_browse_returns_at_most_a_few_machines_however_many_announce():
    # bug: a stranger announcing thousands of names makes `dock mesh join` slow and its output unreadable
    backend = FakeBackend([_found(f"box{i}", (f"10.0.1.{i}",)) for i in range(100)])
    got = discovery.browse(factory=lambda: backend)
    assert len(got) == discovery.MAX_FOUND == 16
    assert [f[0] for f in got] == [f"box{i}" for i in range(16)]
