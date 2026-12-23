"""A plugin whose server is `local_only` is never shared over the mesh."""

import pytest
from hostkit.mesh import runner
from hostkit.mesh.wire import MeshError


@pytest.mark.parametrize("names", [["helper"], ["image", "helper"]])
def test_serve_refuses_a_local_only_server_with_the_reason_and_other_servers_can_still_be_shared(
    store, install, names, monkeypatch
):
    # bug: the helper offered to other machines, or refused as "not installed", which sends the user the wrong way
    install("helper", local_only=True)
    install("image", port=7860)
    started = []

    async def fake_run(*a):
        started.append(a)

    monkeypatch.setattr(runner, "_run", fake_run)  # a gateway that does start would run until Ctrl-C
    with pytest.raises(MeshError, match=r"'helper' only works on this machine \(its plugin sets local_only\)"):
        runner.serve(store, names)
    assert started == []
    assert runner.validate(store, ["image"]) == {"image": (7860, "dev.dock.image")}
    assert set(runner.shareable(store)) == {"llm", "image"}


def test_a_running_gateway_stops_serving_a_plugin_that_became_local_only(store, install):
    # bug: a gateway started before the plugin was updated goes on connecting peers to its server
    install("helper")
    install("image", port=7860)
    resolve = runner._resolver(store, runner.validate(store, ["helper", "image"]))
    assert resolve("helper") == 7999
    install("helper", local_only=True)
    assert resolve("helper") is None and resolve("image") == 7860
