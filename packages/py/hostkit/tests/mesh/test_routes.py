"""routes.json: which peer runs which server, and which plugins may use it."""

import os
import stat

import pytest
from hostkit.mesh.routes import Routes
from hostkit.mesh.wire import MeshError


def test_routes_and_consents_are_stored_privately_and_survive_a_reload(store):
    # bug: routes.json is world-readable, a set/unset is lost, or a consent is not kept per (plugin, peer, server, fp)
    routes = Routes(store)
    assert routes.all() == {} and routes.get("llm") is None
    routes.set("llm", "mini", "fp-m")
    routes.set("news", "mini", "fp-m")
    routes.set("llm", "nas", "fp-n")  # one route per server: the second set replaces the first
    routes.allow("dev.dock.news", "mini", "news", "fp-m")
    routes.allow("dev.dock.news", "mini", "news", "fp-m")
    again = Routes(store)
    assert again.all() == {"llm": "nas", "news": "mini"} and again.fingerprint("llm") == "fp-n"
    assert again.consented("dev.dock.news", "mini", "news", "fp-m")
    assert not again.consented("dev.dock.news", "nas", "news", "fp-n") and not again.consented(
        "dev.dock.llm", "mini", "news", "fp-m"
    )
    assert not again.consented(
        "dev.dock.news", "mini", "image", "fp-m"
    )  # another server of the same peer: asked again
    assert not again.consented("dev.dock.news", "mini", "news", "fp-other")  # the same name, another machine
    assert stat.S_IMODE(os.stat(routes.path).st_mode) == 0o600
    assert again.unset("news") == "mini" and again.unset("news") is None
    assert again.all() == {"llm": "nas"} and again.consented(
        "dev.dock.news", "mini", "news", "fp-m"
    )  # outlives its route


def test_forgetting_a_peer_drops_its_routes_and_consents_and_no_one_elses(store):
    # bug: a forgotten peer keeps its routes (runs would still go there) or consents, or another peer's are removed
    routes = Routes(store)
    for server, peer in (("llm", "mini"), ("image", "mini"), ("news", "nas")):
        routes.set(server, peer, "fp-" + peer)
    routes.allow("dev.dock.llm", "mini", "llm", "fp-mini")
    routes.allow("dev.dock.llm", "nas", "llm", "fp-nas")
    assert routes.forget_peer("mini") == ["image", "llm"]
    assert routes.all() == {"news": "nas"}
    assert not routes.consented("dev.dock.llm", "mini", "llm", "fp-mini") and routes.consented(
        "dev.dock.llm", "nas", "llm", "fp-nas"
    )
    assert routes.forget_peer("mini") == []


@pytest.mark.parametrize(
    "raw",
    [
        '{"routes": ["llm"], "consents": {}}',
        '{"routes": {"llm": "mini"}, "consents": {}}',  # the shape before fingerprints
        '{"routes": {}, "consents": {"p": ["mini"]}}',
    ],
)
def test_a_damaged_routes_file_is_an_error_that_says_how_to_fix_it(store, raw):
    # bug: a corrupt file reads as "no routes", so a run silently goes local, or the error leaves the user stuck
    routes = Routes(store)
    routes.set("llm", "mini", "fp")
    routes.path.write_text(raw)
    with pytest.raises(MeshError, match=r"routes\.json is damaged.*delete it"):
        routes.all()
