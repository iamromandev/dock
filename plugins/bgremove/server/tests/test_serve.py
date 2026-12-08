"""The HTTP server with a fake engine: no torch, no model."""

import http.client
import io
import json
import threading

import pytest
from PIL import Image

import serve


class Fake:
    name = "fake"

    def mask(self, img):
        return Image.new("L", img.size, 200)


class Broken:
    name = "broken"

    def mask(self, img):
        raise RuntimeError("model broke")


def start(engine):
    s = serve.make_server("127.0.0.1", 0, engine)
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    return s


@pytest.fixture
def server():
    s = start(Fake())
    yield s
    s.shutdown()
    s.server_close()


def image(size=(64, 48), fmt="PNG"):
    buf = io.BytesIO()
    Image.new("RGB", size, (10, 120, 200)).save(buf, fmt)
    return buf.getvalue()


def call(server, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    c.request(method, path, body, {"Content-Type": "image/png", **(headers or {})})
    r = c.getresponse()
    return r.status, r.getheader("Content-Type"), r.read()


def test_main_binds_loopback_on_the_port_from_the_environment(monkeypatch):
    import engine

    made = []

    class Stop(Exception):
        pass

    def make_server(host, port, eng):
        made.append((host, port))
        raise Stop

    monkeypatch.setattr(engine, "BiRefNetEngine", Fake)
    monkeypatch.setattr(serve, "make_server", make_server)
    monkeypatch.setenv("DOCK_SERVER_PORT", "12345")
    with pytest.raises(Stop):
        serve.main()
    assert made == [("127.0.0.1", 12345)]


def test_health_names_the_engine(server):
    status, _, data = call(server, "GET", "/health")
    assert (status, json.loads(data)) == (200, {"ok": True, "engine": "fake"})


@pytest.mark.parametrize(("fmt", "ctype"), [("PNG", "image/png"), ("JPEG", "image/jpeg")])
def test_an_image_comes_back_as_an_l_png_mask_of_the_same_size(server, fmt, ctype):
    status, out_type, data = call(server, "POST", "/mask", image((70, 50), fmt), {"Content-Type": ctype})
    assert (status, out_type) == (200, "image/png")
    mask = Image.open(io.BytesIO(data))
    assert (mask.format, mask.mode, mask.size) == ("PNG", "L", (70, 50))
    assert mask.getpixel((3, 3)) == 200


def test_a_2048_px_side_is_accepted(server):
    assert call(server, "POST", "/mask", image((2048, 64)))[0] == 200


@pytest.mark.parametrize(
    "body",
    [image((2049, 64)), image((64, 2049)), b"not an image", b"", image(fmt="GIF")],
    ids=["wide", "tall", "garbage", "empty", "gif"],
)
def test_bad_images_are_a_400_with_an_error(server, body):
    status, _, data = call(server, "POST", "/mask", body)
    assert status == 400
    assert json.loads(data)["error"]


def test_an_engine_failure_is_a_500_with_the_error():
    s = start(Broken())
    try:
        status, _, data = call(s, "POST", "/mask", image())
    finally:
        s.shutdown()
        s.server_close()
    assert status == 500
    assert "model broke" in json.loads(data)["error"]


@pytest.mark.parametrize(("method", "path"), [("GET", "/health"), ("POST", "/mask")])
def test_a_foreign_host_header_is_403(server, method, path):
    body = image() if method == "POST" else None
    assert call(server, method, path, body, {"Host": "evil.example:7868"})[0] == 403


def test_the_container_host_name_is_allowed(server):
    assert call(server, "GET", "/health", headers={"Host": "host.docker.internal:7868"})[0] == 200


def test_other_content_types_are_415(server):
    assert call(server, "POST", "/mask", image(), {"Content-Type": "text/plain"})[0] == 415


def test_other_methods_are_405(server):
    assert call(server, "PUT", "/mask", b"x")[0] == 405


def status_of_headers_only(server, length):
    """The status for a POST that announces `length` bytes but never sends them: proves the body is not awaited."""
    c = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    c.putrequest("POST", "/mask")
    c.putheader("Content-Type", "image/png")
    c.putheader("Content-Length", str(length))
    c.endheaders()
    return c.getresponse().status


def test_an_oversize_body_is_413(server):
    assert status_of_headers_only(server, serve.MAX_BODY + 1) == 413


def test_a_busy_server_is_503_before_the_body_is_read(server):
    assert serve._busy.acquire(blocking=False)
    try:
        assert status_of_headers_only(server, 1000) == 503
    finally:
        serve._busy.release()
