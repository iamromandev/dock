import base64
import http.client
import io
import json
import os
import socket
import struct
import sys
import threading

import pytest
from PIL import Image

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import serve

HOST = "host.docker.internal:7863"


def encode(fmt, size=(6, 4)):
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, fmt)
    return buf.getvalue()


PNG = encode("PNG")
JPEG = encode("JPEG")


def b64(data):
    return base64.b64encode(data).decode()


@pytest.fixture
def server(monkeypatch):
    """The real server on a free port, with `model.read_page` replaced; yields (httpd, calls)."""
    calls = []

    def fake_read_page(image):
        calls.append(image)
        return "# Title\n"

    monkeypatch.setattr(serve.model, "read_page", fake_read_page)
    httpd = serve.make_server("127.0.0.1", 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd, calls
    httpd.shutdown()
    httpd.server_close()


def call(httpd, method, path, body=None, headers_over=None):
    conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
    if isinstance(body, dict):
        body = json.dumps(body)
    headers = {"Host": HOST}
    if body is not None:
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=body, headers={**headers, **(headers_over or {})})
    resp = conn.getresponse()
    return resp.status, json.loads(resp.read())


def req(**over):
    return {"image": b64(PNG), **over}


def read_all(sock):
    data = b""
    while chunk := sock.recv(4096):  # the server sends headers and body apart: read to the close
        data += chunk
    sock.close()
    return data


def test_health_lists_the_model(server):
    assert call(server[0], "GET", "/health") == (200, {"ok": True, "models": ["unlimited-ocr-2"]})


@pytest.mark.parametrize("data", [PNG, JPEG])
def test_ocr_returns_markdown_for_png_and_jpeg(server, data):
    status, out = call(server[0], "POST", "/ocr", {"image": b64(data)})
    assert (status, out) == (200, {"markdown": "# Title\n"})
    assert [(i.mode, i.size) for i in server[1]] == [("RGB", (6, 4))]


@pytest.mark.parametrize(
    ("body", "word"),
    [
        ({"image": "!!!not base64!!!"}, "base64"),
        ({"image": b64(b"GIF89a....")}, "PNG or JPEG"),
        ({"image": b64(PNG[: len(PNG) // 2])}, "cannot be decoded"),
        ({"image": b64(JPEG[: len(JPEG) // 2])}, "cannot be decoded"),
        ({"image": b64(encode("PNG", (7000, 7000)))}, "40000000"),
        ({"image": 5}, "image"),
        ({}, "image"),
    ],
)
def test_bad_image_is_400_and_never_reaches_the_model(server, body, word):
    status, out = call(server[0], "POST", "/ocr", body)
    assert status == 400
    assert word in out["error"]
    assert server[1] == []


def test_unknown_path_is_404(server):
    assert call(server[0], "GET", "/nope")[0] == 404
    assert call(server[0], "POST", "/nope", "{}")[0] == 404


def raw_post(httpd, header, body=b""):
    sock = socket.create_connection(("127.0.0.1", httpd.server_address[1]), timeout=5)
    sock.sendall(b"POST /ocr HTTP/1.1\r\nHost: " + HOST.encode() + b"\r\nContent-Type: application/json\r\n" + header + b"\r\n" + body)
    data = read_all(sock)
    return int(data.split()[1])


@pytest.mark.parametrize(
    ("header", "status"),
    [(b"Content-Length: 28000001\r\n", 413), (b"Content-Length: abc\r\n", 400), (b"Content-Length: -5\r\n", 400), (b"", 400),
     (b"Content-Length: 1_0\r\n", 400), (b"Content-Length: +5\r\n", 400)],
)
def test_bad_content_length_is_answered_without_reading_body(server, header, status):
    assert serve.MAX_BODY == 28_000_000
    # no body is sent and the client waits for the answer: a server that tried to read one would stall
    assert raw_post(server[0], header) == status


def test_model_failure_is_500_with_error_and_server_keeps_serving(server, monkeypatch, capsys):
    good = serve.model.read_page

    def boom(image):
        raise RuntimeError("out of " + "memory " * 200)

    monkeypatch.setattr(serve.model, "read_page", boom)
    status, out = call(server[0], "POST", "/ocr", req())
    assert status == 500
    assert out["error"].startswith("RuntimeError: out of memory")
    assert len(out["error"]) <= 500
    assert "Traceback" in capsys.readouterr().err
    monkeypatch.setattr(serve.model, "read_page", good)
    assert call(server[0], "POST", "/ocr", req())[0] == 200


def test_third_request_is_503_while_one_runs_and_one_waits(server, monkeypatch):
    gate, entered = threading.Event(), []

    def blocked(image):
        entered.append(image)
        gate.wait(5)
        return "x"

    monkeypatch.setattr(serve.model, "read_page", blocked)
    results = []
    threads = [threading.Thread(target=lambda: results.append(call(server[0], "POST", "/ocr", req())[0])) for _ in range(2)]
    for t in threads:
        t.start()
    for _ in range(100):
        if len(entered) == 2:
            break
        threading.Event().wait(0.05)
    assert len(entered) == 2
    status, out = call(server[0], "POST", "/ocr", req())
    assert (status, out) == (503, {"error": "busy: a request is already waiting"})
    gate.set()
    for t in threads:
        t.join(5)
    assert results == [200, 200]


def test_read_timeout_closes_a_stalled_connection(server, monkeypatch):
    assert serve.Handler.timeout == serve.READ_TIMEOUT == 30
    monkeypatch.setattr(serve.Handler, "timeout", 0.5)
    sock = socket.create_connection(("127.0.0.1", server[0].server_address[1]), timeout=5)
    sock.sendall(b"POST /ocr HTTP/1.1\r\nHost: %s\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\nab" % HOST.encode())
    try:
        assert sock.recv(4096) == b""
    except ConnectionResetError:
        pass
    sock.close()
    assert call(server[0], "POST", "/ocr", req())[0] == 200


@pytest.mark.parametrize("ctype", [None, "text/plain", "application/jsonx"])
def test_post_without_json_content_type_is_415(server, ctype):
    sock = socket.create_connection(("127.0.0.1", server[0].server_address[1]), timeout=5)
    ct = b"" if ctype is None else b"Content-Type: " + ctype.encode() + b"\r\n"
    sock.sendall(b"POST /ocr HTTP/1.1\r\nHost: " + HOST.encode() + b"\r\n" + ct + b"Content-Length: 2\r\n\r\n{}")
    data = read_all(sock)
    assert data.split()[1] == b"415"
    assert b"Content-Type must be application/json" in data


@pytest.mark.parametrize("ctype", ["application/json; charset=utf-8", "Application/JSON", "APPLICATION/json;charset=utf-8"])
def test_json_content_type_parameters_and_case_are_accepted(server, ctype):
    assert call(server[0], "POST", "/ocr", req(), {"Content-Type": ctype})[0] == 200


def test_client_gone_during_write_does_not_stop_the_server(server, monkeypatch):
    entered, release, written = threading.Event(), threading.Event(), threading.Event()
    orig_json = serve.Handler._json

    def slow_read_page(image):
        entered.set()
        release.wait(5)
        return "x"

    def json_then_signal(self, status, obj):
        orig_json(self, status, obj)
        written.set()

    monkeypatch.setattr(serve.model, "read_page", slow_read_page)
    monkeypatch.setattr(serve.Handler, "_json", json_then_signal)
    sock = socket.create_connection(("127.0.0.1", server[0].server_address[1]), timeout=5)
    body = json.dumps(req()).encode()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    sock.sendall(b"POST /ocr HTTP/1.1\r\nHost: %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n%s"
                 % (HOST.encode(), len(body), body))
    assert entered.wait(5)
    sock.close()  # RST
    release.set()
    assert written.wait(5)
    monkeypatch.setattr(serve.model, "read_page", lambda image: "x")
    assert call(server[0], "POST", "/ocr", req())[0] == 200


@pytest.mark.parametrize("host", ["evil.com", "127.0.0.1.evil.com", "localhost.evil.com:7863", "[::1]:7863"])
@pytest.mark.parametrize(("method", "path"), [("GET", "/health"), ("POST", "/ocr")])
def test_foreign_host_is_403(server, host, method, path):
    status, out = call(server[0], method, path, req() if method == "POST" else None, {"Host": host})
    assert (status, out) == (403, {"error": "forbidden host"})


def test_missing_host_is_403(server):
    sock = socket.create_connection(("127.0.0.1", server[0].server_address[1]), timeout=5)
    sock.sendall(b"GET /health HTTP/1.0\r\n\r\n")
    assert read_all(sock).split()[1] == b"403"


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "host.docker.internal", "LOCALHOST:80", "127.0.0.1:7863"])
def test_allowed_hosts(server, host):
    assert call(server[0], "GET", "/health", headers_over={"Host": host})[0] == 200


@pytest.mark.parametrize("method", ["PUT", "DELETE", "PATCH", "OPTIONS", "HEAD"])
def test_other_methods_are_405(server, method):
    conn = http.client.HTTPConnection("127.0.0.1", server[0].server_address[1], timeout=5)
    conn.request(method, "/ocr", headers={"Host": HOST})
    resp = conn.getresponse()
    body = resp.read()
    assert resp.status == 405
    if method != "HEAD":
        assert json.loads(body) == {"error": "method not allowed"}


def test_json_survives_a_broken_pipe_and_closes_the_connection():
    class Gone(io.BufferedIOBase):
        def write(self, data):
            raise BrokenPipeError

    class Quiet(serve.Handler):
        def send_response(self, code, message=None):
            pass

        def send_header(self, keyword, value):
            pass

        def end_headers(self):
            pass

    h = Quiet.__new__(Quiet)
    h.wfile = Gone()
    h.close_connection = False
    h._json(200, {})
    assert h.close_connection is True


def test_main_binds_loopback_on_env_port(monkeypatch):
    seen = []

    class Stub:
        def serve_forever(self):
            pass

    monkeypatch.setattr(serve, "make_server", lambda host, port: seen.append((host, port)) or Stub())
    monkeypatch.delenv("DOCK_SERVER_PORT", raising=False)
    monkeypatch.setenv("DOCK_OCR_PORT", "7999")
    serve.main()
    monkeypatch.setenv("DOCK_SERVER_PORT", "7998")  # what dock sets from [server].port: it wins over the old variable
    serve.main()
    monkeypatch.delenv("DOCK_OCR_PORT")
    serve.main()
    monkeypatch.delenv("DOCK_SERVER_PORT")
    serve.main()
    assert seen == [("127.0.0.1", 7999), ("127.0.0.1", 7998), ("127.0.0.1", 7998), ("127.0.0.1", 7863)]
