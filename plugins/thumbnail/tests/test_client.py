"""The image server client against a fake server."""

import base64

import pytest
from conftest import free_port

from clients import client
from plugkit import cancel
from plugkit.cancel import Failure

BODY = {"prompt": "a cat", "width": 256, "height": 256}


def fetch(url, on_step=lambda s, n: None):
    return client.fetch(url, BODY, cancel.Call(), on_step, 5)


def b64(data):
    return base64.b64encode(data).decode()


def test_stream_gives_progress_then_the_png_and_seed(image_server):
    # catches: progress lost, the request body not sent as given, or the seed not returned
    server = image_server()
    steps = []
    data, seed = fetch(server.url, lambda s, n: steps.append((s, n)))
    assert steps == [(1, 2), (2, 2)] and seed == 7
    assert data.startswith(b"\x89PNG") and server.requests == [BODY]


def test_an_error_line_becomes_a_one_line_error_with_the_message(image_server):
    # catches: a bare error, or a multi-line server message passed through
    server = image_server(lines=[{"error": "out of memory\n  traceback line"}])
    with pytest.raises(Failure) as e:
        fetch(server.url)
    assert "out of memory" in str(e.value) and "\n" not in str(e.value)


def test_server_down_names_the_server():
    # catches: a bare "connection refused" with no hint of which server
    url = f"http://127.0.0.1:{free_port()}"
    with pytest.raises(Failure, match="cannot reach the image server at " + url):
        fetch(url)


def test_a_stream_over_the_cap_is_refused(image_server, monkeypatch):
    # catches: an unbounded read of a server that never stops
    monkeypatch.setattr(client, "MAX_STREAM", 1000)
    server = image_server(lines=[{"png": b64(b"x" * 5000), "seed": 1}])
    with pytest.raises(Failure, match="too large"):
        fetch(server.url)


def test_many_small_progress_lines_count_towards_the_cap(image_server, monkeypatch):
    # catches: a cap applied per line only
    monkeypatch.setattr(client, "MAX_STREAM", 1000)
    server = image_server(lines=[{"step": 1, "steps": 2}] * 200)
    with pytest.raises(Failure, match="too large"):
        fetch(server.url)


def test_data_that_is_not_a_png_is_refused(image_server):
    # catches: arbitrary bytes accepted as the picture
    server = image_server(lines=[{"png": b64(b"GIF89a....."), "seed": 1}])
    with pytest.raises(Failure, match="not a PNG"):
        fetch(server.url)


def test_a_stream_without_an_image_is_an_error(image_server):
    # catches: an empty answer returning None
    server = image_server(lines=[{"step": 1, "steps": 2}])
    with pytest.raises(Failure, match="without an image"):
        fetch(server.url)

