"""Automatic routes: mesh/auto.json, beside the fixed routes and replacing each other per server."""

import threading

import pytest
from hostkit.mesh.routes import AutoRoutes, Routes, routed
from hostkit.mesh.wire import MeshError


def test_an_auto_route_and_a_fixed_route_replace_each_other_and_forget_keeps_the_auto_one(store):
    # bug: both kinds are kept for one server, reading makes the folder, or forgetting a peer drops the auto route
    auto = AutoRoutes(store)
    assert auto.all() == [] and routed(store, "lipsync") is None
    assert not (auto.path.parent).exists()  # reading makes no folder
    auto.set("lipsync")
    assert auto.has("lipsync") and auto.all() == ["lipsync"] and routed(store, "lipsync") == "auto"
    assert auto.path.stat().st_mode & 0o777 == 0o600
    Routes(store).set("lipsync", "gpubox", "fp")  # a fixed route replaces the auto one
    assert routed(store, "lipsync") == "fixed" and auto.all() == []
    auto.set("lipsync")  # and an auto route replaces the fixed one
    assert routed(store, "lipsync") == "auto" and Routes(store).get("lipsync") is None
    Routes(store).allow("p", "gpubox", "lipsync", "fp")
    assert Routes(store).forget_peer("gpubox") == [] and auto.all() == ["lipsync"]
    assert (
        auto.unset("lipsync") is True and auto.unset("lipsync") is False and routed(store, "lipsync") is None
    )


@pytest.mark.parametrize("raw", ["not json", '{"servers": "x"}', '{"servers": [1]}', "[]"])
def test_a_damaged_auto_file_is_an_error_that_says_how_to_fix_it(store, raw):
    # bug: a damaged file reads as "no auto routes" and the server quietly runs here
    auto = AutoRoutes(store)
    auto.path.parent.mkdir(parents=True)
    auto.path.write_text(raw)
    with pytest.raises(MeshError, match="damaged"):
        auto.all()


def test_a_damaged_file_of_the_other_kind_stops_a_set_before_anything_is_written(store):
    # bug: set saves its own file first and only then reads the other one, so it fails with half the change on disk
    auto, routes = AutoRoutes(store), Routes(store)
    auto.set("news")
    routes.path.write_text("not json")
    before = auto.path.read_bytes()
    with pytest.raises(MeshError, match="damaged"):
        auto.set("lipsync")
    assert auto.path.read_bytes() == before
    routes.path.unlink()
    routes.set("lipsync", "gpubox", "fp")
    auto.path.write_text("not json")
    before = routes.path.read_bytes()
    with pytest.raises(MeshError, match="damaged"):
        routes.set("image", "gpubox", "fp")
    assert routes.path.read_bytes() == before


def test_fixed_and_auto_sets_at_the_same_time_end_with_exactly_one_kind_and_no_deadlock(store):
    # bug: the two sets interleave (no common lock) and leave a server with both kinds of route
    errors = []

    def run(fn):
        try:
            for _ in range(15):
                fn()
        except BaseException as e:
            errors.append(e)

    threads = [
        threading.Thread(target=run, args=(lambda: Routes(store).set("lipsync", "gpubox", "fp"),)),
        threading.Thread(target=run, args=(lambda: AutoRoutes(store).set("lipsync"),)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert not any(t.is_alive() for t in threads) and errors == []
    kinds = [Routes(store).get("lipsync") is not None, AutoRoutes(store).has("lipsync")]
    assert kinds.count(True) == 1
