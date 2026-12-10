"""Names and ports of hosted apps."""

import socket

import pytest
from hostkit.host import names
from hostkit.host.errors import HostError


@pytest.mark.parametrize("name", ["a", "my-app-2", "x" * 40])
def test_valid_names_pass_through(name):
    # bug: a good name is rejected or altered
    assert names.valid_name(name) == name


@pytest.mark.parametrize("name", ["", "My", "a_b", "a b", "x" * 41, "a/b", "-é"])
def test_invalid_names_are_refused(name):
    # bug: a name that is unsafe in a container name or a label is accepted
    with pytest.raises(HostError, match="name"):
        names.valid_name(name)


@pytest.mark.parametrize(
    ("base", "want"), [("My App_v2", "my-app-v2"), ("--api--", "api"), ("a" * 60 + "-b", "a" * 40)]
)
def test_clean_name_makes_a_valid_name_from_a_folder_basename(base, want):
    # bug: a folder called "My App" gives an invalid container name; truncation leaves a trailing dash
    assert names.clean_name(base) == want
    assert names.valid_name(want) == want


def test_clean_name_with_nothing_usable_is_an_error():
    # bug: an empty name is passed on to docker
    with pytest.raises(HostError, match="--name"):
        names.clean_name("___")


@pytest.mark.parametrize(("port", "ok"), [(1023, False), (1024, True), (65535, True), (65536, False)])
def test_port_range_is_1024_to_65535(port, ok):
    # bug: a privileged or out-of-range port is accepted
    if ok:
        assert names.check_port(port) == port
    else:
        with pytest.raises(HostError, match="port"):
            names.check_port(port)


def test_free_port_skips_a_busy_one_and_port_busy_sees_it():
    # bug: the default port is taken by something else and the container fails to publish
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        busy = s.getsockname()[1]
        assert names.port_busy(busy)
        got = names.free_port(start=busy)
        assert got > busy and not names.port_busy(got)
