import ipaddress
import socket
import threading
import time

import pytest

PUBLIC = "93.184.216.34"


class Net:
    """DNS and TCP stand-ins: names map to addresses, every TCP connection really goes to 127.0.0.1:`port`."""

    def __init__(self):
        self.dns = {"radio.example": [PUBLIC]}
        self.port = None
        self.connected = []  # the (address, port) each connection was asked for


@pytest.fixture
def net(monkeypatch):
    n = Net()
    real_connect = socket.create_connection

    def getaddrinfo(host, port, *args, **kwargs):
        addrs = n.dns.get(host)
        if addrs is None:
            try:
                ipaddress.ip_address(host)
            except ValueError:
                raise OSError("unknown host") from None
            addrs = [host]
        return [(10 if ":" in a else 2, 1, 6, "", (a, port or 0)) for a in addrs]

    def create_connection(address, timeout=None, *args, **kwargs):
        n.connected.append(address)
        if n.port is None:
            raise ConnectionRefusedError("no test server")
        return real_connect(("127.0.0.1", n.port), timeout)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", create_connection)
    return n


class RawServer:
    """A raw-socket server: sends `head`, then `body`, optionally one byte per `drip_head` / `drip` seconds."""

    def __init__(self, head, body, drip=0, drip_head=0):
        self.head, self.body, self.drip, self.drip_head = head, body, drip, drip_head
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.requests = []
        self.connections = 0
        threading.Thread(target=self.run, daemon=True).start()

    url = "http://radio.example/stream"

    def run(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self.serve, args=(conn,), daemon=True).start()

    @staticmethod
    def send(conn, data, drip):
        if not drip:
            conn.sendall(data)
            return
        for i in range(len(data)):
            conn.sendall(data[i : i + 1])
            time.sleep(drip)

    def serve(self, conn):
        try:
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                data += chunk
            self.requests.append(data.decode())
            self.send(conn, self.head, self.drip_head)
            self.send(conn, self.body, self.drip)
            time.sleep(0.2)
        except OSError:
            pass
        finally:
            conn.close()


@pytest.fixture
def serve(net):
    """Make a RawServer; later connections to any fake host go to the most recently made one."""
    servers = []

    def make(*args, **kw):
        servers.append(RawServer(*args, **kw))
        net.port = servers[-1].port
        return servers[-1]

    yield make
    for s in servers:
        s.sock.close()
