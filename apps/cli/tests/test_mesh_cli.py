"""`dock mesh pair|join|peers|forget`: help, listing, forgetting, and a pairing end to end on loopback."""

import asyncio
import io
import json
import socket
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import pytest
from hostkit.mesh import identity, tlsctx, wire
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.routes import AutoRoutes, Routes
from hostkit.store import Store
from src.commands import mesh
from src.commands.host import cmd_host
from src.commands.mesh import cmd_mesh
from src.main import main

CODE = "314159"


@pytest.fixture
def stores(tmp_path):
    return Store(tmp_path / "a", notice=lambda _m: None), Store(tmp_path / "b", notice=lambda _m: None)


def _peer(name, fp="SHA256:aaa", port=7900):
    return Peer(name=name, fingerprint=fp, address="10.0.0.2", port=port, proto=1, added=1.0)


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _NoImages:
    """A runtime with no containers and no images; records the verbs it was asked."""

    def __init__(self):
        self.verbs = []

    def run(self, args):
        from hostkit.host.runtime import Result

        self.verbs.append(args[0])
        return Result(0 if args[0] == "ps" else 1, "")


def _serve_tls(ident, answer):
    """A TLS server on loopback that reads one header and replies answer(header); returns its port."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()

    def run():
        ctx = tlsctx.server_ctx(ident)
        while True:
            try:
                conn = listener.accept()[0]
                tls, _ = tlsctx.server_handshake(ctx, conn, None)
                with tls:
                    wire.write_header(tls, answer(wire.read_header(tls)))
            except (OSError, mesh.MeshError):
                if listener.fileno() < 0:
                    return

    threading.Thread(target=run, daemon=True).start()
    return listener


def _check_ask_info(tmp_path):
    # bug: _ask_info breaks against a real gateway, or an older dock's "unknown op" is not a fallback to the list op
    from hostkit.mesh import gateway

    server = Store(tmp_path / "srv", notice=lambda _m: None)
    client = Store(tmp_path / "cli", notice=lambda _m: None)
    s_id, c_id = identity.load_or_create(server, name="srv"), identity.load_or_create(client, name="cli")
    Peers(server).add(Peer(name="cli", fingerprint=c_id.fingerprint, address="127.0.0.1", port=0, proto=1,
                           cert_pem=c_id.cert_pem.decode()))
    gw = gateway.Gateway(s_id, Peers(server), {"echo": _free_port()}, port=0, bind="127.0.0.1", emit=lambda _l: None,
                         details=lambda: {"gpu": {"kind": "cuda", "name": "RTX", "memory_mb": 8}, "cpus": 4,
                                          "os": "linux", "arch": "x86_64", "dock": "0.2.0"})
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def run():
        asyncio.set_event_loop(loop)
        loop.run_until_complete(gw.start())
        ready.set()
        loop.run_forever()

    threading.Thread(target=run, daemon=True).start()
    assert ready.wait(5)
    try:
        peer = Peer(name="srv", fingerprint=s_id.fingerprint, address="127.0.0.1", port=gw.port, proto=1)
        got = mesh._ask_info(c_id, peer)
        assert got is not None and got["gpu"]["name"] == "RTX" and got["servers"]["echo"]["running"] is False
    finally:
        asyncio.run_coroutine_threadsafe(gw.close(), loop).result(5)
        loop.call_soon_threadsafe(loop.stop)
    old = _serve_tls(s_id, lambda _h: {"ok": False, "error": "unknown op"})
    try:
        peer = Peer(name="old", fingerprint=s_id.fingerprint, address="127.0.0.1", port=old.getsockname()[1], proto=1)
        assert mesh._ask_info(c_id, peer) is None
        Peers(client).add(peer)
        listed = []
        mesh._peers(client, lambda _p: True, lambda p: listed.append(p.name) or ["image"], None)
        assert listed == ["old"]
    finally:
        old.close()


def _weights_plugin(tmp_path, name, weights):
    """A plugin folder `dev.dock.<name>` with a command of that name; `weights` adds a [weights] with one file."""
    import hashlib

    folder = tmp_path / f"plugin-{name}"
    folder.mkdir()
    toml = (f'id = "dev.dock.{name}"\nversion = "1.0.0"\napi_version = "2"\ndescription = "x"\n\n'
            '[run]\ncontainer = { cmd = "python3", args = ["/plugin/main.py"] }\n\n'
            f'[[commands]]\nname = "{name}"\n')
    sha = hashlib.sha256(b"x").hexdigest()
    if weights:
        toml += ('\n[weights]\nroots = { c = { default = "~/.cache/dock/cli-test" } }\n'
                 f'files = [{{ root = "c", path = "m.bin", sha256 = "{sha}", size = 1 }}]\n')
        (folder / "weights.lock.json").write_text(json.dumps({"version": 1, "entries": [
            {"kind": "file", "root": "c", "path": "m.bin", "size": 1, "sha256": sha}]}))
    (folder / "plugin.toml").write_text(toml)
    (folder / "Dockerfile").write_text("FROM scratch\n")
    return folder


def _check_weights(store, tmp_path, capsys):
    # bug: share setting not stored or not printed, pull exit codes or messages off, a progress line on a pipe, a plugin without
    # weights pulled, a bad `share` command line accepted, serve with no name refused while sharing on or allowed while off
    from hostkit.mesh.pull import Result

    store.install(_weights_plugin(tmp_path, "bgremove", True))
    store.install(_weights_plugin(tmp_path, "plain", False))
    capsys.readouterr()
    assert cmd_mesh(store, ["share", "weights", "status"]) == 0 and capsys.readouterr().out == "weight sharing: off\n"
    assert cmd_mesh(store, ["share", "weights", "on"]) == 0
    assert "weight sharing: on" in capsys.readouterr().out
    assert cmd_mesh(store, ["share", "weights", "status"]) == 0 and capsys.readouterr().out == "weight sharing: on\n"
    served = []
    assert cmd_mesh(store, ["serve"], serve=lambda s, names, **kw: served.append(names)) == 0 and served == [[]]
    assert cmd_mesh(store, ["share", "weights", "off"]) == 0 and capsys.readouterr().out == "weight sharing: off\n"
    assert cmd_mesh(store, ["serve"], serve=lambda *a, **k: None) == 2  # no name and sharing off: the usage
    capsys.readouterr()
    for args in (["share"], ["share", "weights"], ["share", "weights", "maybe"], ["share", "models", "on"], ["pull"],
                 ["pull", "a", "b"]):
        assert cmd_mesh(store, args) == 2, args
    capsys.readouterr()

    def fake(result, ticks=(), seen=None):
        def pull(st, plugin_id, *, progress=None, **kw):
            if seen is not None:
                seen.append(plugin_id)
            for tick in ticks:
                progress(*tick)
            return result
        return pull

    mb = 1_200_000
    done = Result("dev.dock.bgremove", peer="studio", copied=["a.bin", "b.json"], bytes=mb, seconds=0.5)
    seen = []
    tick = [(600_000, mb, "a-longer.bin"), (mb, mb, "b")]
    assert cmd_mesh(store, ["pull", "bgremove"], pull=fake(done, tick, seen), tty=True) == 0
    captured = capsys.readouterr()
    assert captured.out == "bgremove: 2 files, 1.2 MB from studio (0.5 s)\n" and seen == ["dev.dock.bgremove"]
    first = "bgremove: 0.6 / 1.2 MB  a-longer.bin"
    # a shorter line is padded to the one before it, so no tail of the old text stays on the terminal
    assert "\r" + first in captured.err and "\r" + "bgremove: 1.2 / 1.2 MB  b".ljust(len(first)) in captured.err
    assert cmd_mesh(store, ["pull", "dev.dock.bgremove"], pull=fake(done, tick), tty=False) == 0  # an id works too
    captured = capsys.readouterr()
    assert captured.out == "bgremove: 2 files, 1.2 MB from studio (0.5 s)\n" and "\r" not in captured.err
    assert cmd_mesh(store, ["pull", "bgremove"], pull=fake(Result("x", already=True))) == 0
    assert capsys.readouterr().out == "bgremove: already present\n"
    nobody = Result("x", missing_after=3)
    assert cmd_mesh(store, ["pull", "bgremove"], pull=fake(nobody)) == 1
    assert capsys.readouterr().out == ("bgremove: no sharing peer has these weights; they will download from the "
                                       "internet on first use\n")
    # peers answered but every copy failed: not "nobody has it"
    failed = Result("x", missing_after=3, skipped=[("a.bin", "hash mismatch"), ("studio", "too many files to share")])
    assert cmd_mesh(store, ["pull", "bgremove"], pull=fake(failed)) == 1
    assert capsys.readouterr().out.splitlines() == [
        "bgremove: nothing could be copied", "skipped a.bin: hash mismatch", "skipped studio: too many files to share"]
    part = Result("x", peer="studio", copied=["a"], bytes=mb, seconds=1.0, missing_after=1,
                  skipped=[("b.bin", "hash mismatch")])
    assert cmd_mesh(store, ["pull", "bgremove"], pull=fake(part)) == 1
    assert capsys.readouterr().out.splitlines()[1:] == ["skipped b.bin: hash mismatch"]
    assert cmd_mesh(store, ["pull", "plain"], pull=fake(done)) == 1
    assert capsys.readouterr().out == "plain: declares no weights\n"
    assert cmd_mesh(store, ["pull", "ghost"], pull=fake(done)) == 1 and "ghost" in capsys.readouterr().err

    def refuses(*a, **k):
        raise mesh.MeshError("no machines paired")
    assert cmd_mesh(store, ["pull", "bgremove"], pull=refuses) == 1
    assert "dock: mesh: no machines paired" in capsys.readouterr().err


def _check_peer_details(store, capsys):
    # bug: details printed for an offline peer, an old peer (no `info` op) dropped or crashing the table, or raw peer text unsanitized
    peers = Peers(store)
    peers.add(_peer("new", "SHA256:aaa", 7901))
    peers.add(_peer("old", "SHA256:bbb", 7902))
    peers.add(_peer("off", "SHA256:ccc", 7903))
    details = {
        "ok": True, "gpu": {"kind": "cuda", "name": "RTX\x1b[2J 4090", "memory_mb": 24576},
        "memory_mb": {"total": 65536, "available": None}, "cpus": 16, "os": "linux", "arch": "x86_64", "dock": "0.2.0",
        "servers": {"lipsync": {"running": False, "sessions": 0}, "llm": {"running": True, "sessions": 0},
                    "tts": {"running": True, "sessions": 2}},
    }
    assert cmd_mesh(store, ["peers"], probe=lambda p: p.name != "off", info=lambda p: details if p.name == "new" else None,
                    servers=lambda p: ["image"] if p.name == "old" else None) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out
    lines = out.splitlines()
    new_at = next(i for i, line in enumerate(lines) if line.startswith("new"))
    assert lines[new_at + 1] == (
        "    cuda RTX\ufffd[2J 4090 24576 MB · mem ?/65536 MB · 16 cpus · linux x86_64 · dock 0.2.0 · "
        "lipsync stopped, llm idle, tts 2 sessions")
    old_at = next(i for i, line in enumerate(lines) if line.startswith("old"))
    assert lines[old_at].split()[-1] == "image" and lines[old_at + 1] == "    details unknown"
    assert mesh._detail_line({"gpu": {"kind": None, "name": None, "memory_mb": None}}).startswith("gpu ? · ")
    off_at = next(i for i, line in enumerate(lines) if line.startswith("off"))
    assert off_at == len(lines) - 1 and lines[off_at].split()[3:] == ["no", "-"]


def test_help_lists_the_commands_and_a_bad_command_line_prints_the_usage_and_exits_2(stores, capsys, tmp_path, monkeypatch):
    # bug: a command missing from `dock help` cannot be found; a typo silently does nothing
    monkeypatch.setenv("DOCK_HOME", str(tmp_path / "h"))
    assert main(["help"]) == 0
    out = capsys.readouterr().out
    for text in ("mesh pair [--port 7900]", "mesh join [--address", "mesh peers", "mesh forget <peer>",
                 "mesh serve <server>... [--background] [--port 7900]", "mesh stop", "mesh share weights on|off|status", "mesh share jobs on|off|status", "jobs send", "jobs log <id>", "jobs get <id>", "mesh pull <plugin>", "mesh use <server> <peer>", "mesh use <server> --local", "mesh use <server> --auto", "mesh routes",
                 "full access to what is shared",
                 "pull and delete included", "100.64.0.0/10 is refused", "keep running after stop",
                 "host <folder>", "--rebuild", "--allow-root", "--yes", "host list", "host logs <name>", "host stop <name>"):
        assert text in out
    for args in ([], ["bogus"], ["peers", "x"], ["forget"], ["join", "--bogus"], ["join", CODE, "extra"],
                 ["serve"], ["serve", "--port", "0", "llm"], ["serve", "llm", "--bogus"], ["stop", "x"],
                 ["use"], ["use", "llm"], ["use", "llm", "a", "b"], ["use", "llm", "--bogus"], ["routes", "x"],
                 ["pair", "--port", "abc"], ["pair", "--port", "0"], ["join", CODE, "--address", "h:99999"]):
        assert cmd_mesh(stores[0], args) == 2, args
    assert "usage: dock mesh pair" in capsys.readouterr().err
    # `dock host` shares this test: its usage errors exit 2 and a bad folder exits 1, all before any runtime is asked
    for args in ([], ["list", "x"], ["stop"], ["stop", "a", "b"], ["stop", "a", "--all"], ["logs"], ["logs", "a", "--tail", "x"],
                 ["x", "--bogus"], ["x", "--port", "abc"], ["x", "--env", "NOEQUALS"], ["x", "y"], ["x", "--name"]):
        assert cmd_host(stores[0], args, runner=object()) == 2, args
    assert "usage: dock host <folder>" in capsys.readouterr().err
    for args in (["./no-such-folder"], ["./no-such-folder", "--name", "Bad_Name"]):
        assert cmd_host(stores[0], args, runner=object()) == 1, args
    assert "dock: host: " in capsys.readouterr().err
    from src.commands.host import _start_args
    flagged, plain = _start_args(["x", "--allow-root"]), _start_args(["x"])
    assert flagged is not None and plain is not None and flagged["allow_root"] is True and plain["allow_root"] is False
    # a first build without a terminal and without --yes is refused, before anything is built
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "requirements.txt").write_text("flask\n")
    (tmp_path / "proj" / "app.py").write_text("from flask import Flask\napp = Flask(__name__)\n")
    rt = _NoImages()
    assert cmd_host(stores[0], [str(tmp_path / "proj"), "--port", "18999"], runner=rt, interactive=False) == 1
    assert "--yes" in capsys.readouterr().err and "build" not in rt.verbs


@pytest.mark.parametrize("where", ["up", "--auto"])
def test_use_refuses_a_local_only_server_with_its_own_reason(stores, capsys, tmp_path, where):
    # bug: an installed local_only plugin is called "not an installed plugin", with advice to install it on both machines
    root = tmp_path / "helper"
    root.mkdir()
    (root / "plugin.toml").write_text(
        'id = "dev.dock.helper"\nversion = "1.0"\napi_version = "2"\ndescription = "x"\n\n'
        '[run]\ncontainer = { cmd = "python3", args = ["/plugin/main.py"] }\n\n'
        '[server]\ncmd = "true"\nport = 7999\nlocal_only = true\n\n[[commands]]\nname = "helper"\n')
    (root / "Dockerfile").write_text("FROM scratch\n")
    stores[0].install(root)
    Peers(stores[0]).add(_peer("up"))
    assert cmd_mesh(stores[0], ["use", "helper", where]) == 1
    assert "'helper' only works on this machine (its plugin sets local_only)" in capsys.readouterr().err
    assert Routes(stores[0]).all() == {} and AutoRoutes(stores[0]).all() == []


def test_peers_lists_online_and_servers_forget_removes_one_and_serve_and_stop_call_the_runner(stores, capsys, tmp_path):
    # bug: online decided from anything but the probe, servers not from the list op, an unprintable name forging table lines,
    # forget removing the wrong peer, serve dropping its flags or names, or stop reporting success when nothing ran
    assert cmd_mesh(stores[0], ["peers"]) == 0
    assert "no machines paired" in capsys.readouterr().out
    peers = Peers(stores[0])
    peers.add(_peer("up", "SHA256:aaa", 7901))
    peers.add(_peer("down", "SHA256:bbb"))
    raw = json.loads(peers.path.read_text())  # a hand-edited file: `add` itself refuses such a name
    raw["peers"].append({**raw["peers"][0], "name": "evil\x1b[2J", "fingerprint": "SHA256:ccc"})
    peers.path.write_text(json.dumps(raw))
    listed = {"up": ["image", "llm"], "down": None}
    assert cmd_mesh(stores[0], ["peers"], probe=lambda p: p.name == "up", servers=lambda p: listed.get(p.name)) == 0
    out = capsys.readouterr().out
    lines = {line.split()[0]: line for line in out.splitlines()[1:]}
    assert out.splitlines()[0].split() == ["NAME", "FINGERPRINT", "ADDRESS", "ONLINE", "SERVERS"]
    assert lines["up"].split() == ["up", "SHA256:aaa", "10.0.0.2:7901", "yes", "image,llm"]
    assert lines["down"].split()[3:] == ["no", "-"]
    assert "\x1b" not in out
    _check_peer_details(stores[1], capsys)  # peers that answer `info`, an old one, an offline one
    # routes: set, listed, replaced, removed with --local; a wrong peer or server is refused; forget drops a peer's routes
    capsys.readouterr()
    assert cmd_mesh(stores[0], ["routes"]) == 0
    assert "no routes" in capsys.readouterr().out
    assert cmd_mesh(stores[0], ["use", "llm", "ghost"]) == 1 and cmd_mesh(stores[0], ["use", "nope", "up"]) == 1
    assert "no peer called 'ghost'" in capsys.readouterr().err and Routes(stores[0]).all() == {}
    assert cmd_mesh(stores[0], ["use", "llm", "down"]) == 0
    assert "llm" in capsys.readouterr().out and Routes(stores[0]).all() == {"llm": "down"}
    assert Routes(stores[0]).fingerprint("llm") == "SHA256:bbb"  # the machine it was set for
    assert cmd_mesh(stores[0], ["use", "llm", "up"]) == 0 and cmd_mesh(stores[0], ["routes"]) == 0
    assert [line.split() for line in capsys.readouterr().out.splitlines()[-2:]] == [["SERVER", "PEER"], ["llm", "up"]]
    assert cmd_mesh(stores[0], ["use", "llm", "--local"]) == 0 and Routes(stores[0]).all() == {}
    assert "runs here" in capsys.readouterr().out
    assert cmd_mesh(stores[0], ["use", "llm", "--local"]) == 0 and "had no route" in capsys.readouterr().out
    # auto routes: `use --auto` is listed as `auto`, a fixed route or --local replaces it, forget leaves it
    auto = AutoRoutes(stores[0])
    assert cmd_mesh(stores[0], ["use", "nope", "--auto"]) == 1 and auto.all() == []
    assert cmd_mesh(stores[0], ["use", "llm", "--auto"]) == 0
    said = capsys.readouterr().out
    assert "every run" in said and "never falls back" in said and auto.all() == ["llm"]
    assert cmd_mesh(stores[0], ["routes"]) == 0
    assert capsys.readouterr().out.splitlines()[-1].split() == ["llm", "auto"]
    assert cmd_mesh(stores[0], ["use", "llm", "up"]) == 0 and auto.all() == [] and Routes(stores[0]).all() == {"llm": "up"}
    assert cmd_mesh(stores[0], ["use", "llm", "--auto"]) == 0 and Routes(stores[0]).all() == {} and auto.all() == ["llm"]
    capsys.readouterr()
    assert cmd_mesh(stores[0], ["use", "llm", "--local"]) == 0 and auto.all() == []
    assert "runs here again" in capsys.readouterr().out
    # both kinds at once (an older dock set a fixed route): routed() gives the fixed one priority, so routes shows it
    Routes(stores[0]).set("llm", "up", "SHA256:aaa")
    auto._save(["llm"])
    assert cmd_mesh(stores[0], ["routes"]) == 0
    row = capsys.readouterr().out.splitlines()[-1]
    assert row.split()[:2] == ["llm", "up"] and "auto route ignored" in row
    auto._save([])
    Routes(stores[0]).set("llm", "down", "SHA256:bbb")
    Routes(stores[0]).allow("dev.dock.llm", "down", "llm", "SHA256:bbb")
    assert cmd_mesh(stores[0], ["forget", "down"]) == 0
    forgot = capsys.readouterr().out
    assert "open sessions end within about 2 seconds" in forgot and "removed routes: llm" in forgot
    assert Routes(stores[0]).all() == {} and not Routes(stores[0]).consented("dev.dock.llm", "down", "llm", "SHA256:bbb")
    assert [p.name for p in Peers(stores[0]).list()][:1] == ["up"] and peers.get("down") is None
    assert cmd_mesh(stores[0], ["forget", "down"]) == 1
    assert "no peer called 'down'" in capsys.readouterr().err
    Routes(stores[0]).set("llm", "up", "SHA256:aaa")
    Routes(stores[0]).path.write_text("not json")  # routes first: a forget that fails must not leave a peer without them
    assert cmd_mesh(stores[0], ["forget", "up"]) == 1
    assert "damaged" in capsys.readouterr().err and peers.get("up") is not None
    calls = []

    def serve(store, names, background=False, port=7900, exe=None):
        calls.append((names, background, port))
        return mesh.runner.Status(4242, port, names, 0.0) if background else None

    assert cmd_mesh(stores[0], ["serve", "image", "--background", "llm", "--port", "7911"], serve=serve) == 0
    shown = capsys.readouterr().out
    assert "image, llm" in shown and "4242" in shown and "full access" in shown and "100.64.0.0/10" in shown
    assert cmd_mesh(stores[0], ["serve", "llm"], serve=serve) == 0
    assert calls == [(["image", "llm"], True, 7911), (["llm"], False, 7900)]
    foreground = capsys.readouterr().err
    assert "full access" in foreground and "keep running after 'dock mesh stop'" in foreground
    assert cmd_mesh(stores[0], ["stop"], stop=lambda _s: True) == 0
    assert "stopped" in capsys.readouterr().out
    assert cmd_mesh(stores[0], ["stop"], stop=lambda _s: False) == 1
    assert "not running" in capsys.readouterr().err
    _check_ask_info(tmp_path)  # the real `info` over TLS, and an older dock answering "unknown op"
    _check_weights(stores[1], tmp_path, capsys)


@pytest.mark.parametrize("text, expected", [
    ("host", ("host", None)), ("10.0.0.5:7901", ("10.0.0.5", 7901)), ("[::1]:7901", ("::1", 7901)), ("::1", ("::1", None)),
])
def test_an_address_is_host_or_host_and_port(text, expected):
    # bug: splitting an IPv6 address on its last colon
    assert mesh.parse_address(text) == expected


def _run_pair(store, port, announced, **kw):
    out = []

    def announce(name, p, role, fp):
        announced.append((name, p, role, fp))
        return lambda: announced.append("closed")

    def run():
        out.append(cmd_mesh(store, ["pair", "--port", str(port)], code=CODE, bind="127.0.0.1", announce=announce, **kw))

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t, out


def _join(store, args, port, **kw):
    """Join once the pair thread listens (a bare connect is ignored by the host: it is no code guess)."""
    deadline = time.monotonic() + 5
    while True:
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            break
        except OSError:
            assert time.monotonic() < deadline, "the pair command never listened"
            time.sleep(0.02)
    return cmd_mesh(store, ["join", *args], **kw)


@pytest.mark.parametrize("mode", ["address-and-prompt", "found-on-the-network", "code-on-stdin"])
def test_pair_and_join_end_to_end_on_loopback(stores, capsys, monkeypatch, mode):
    # bug: the CLI wiring (code shown, listening address, announcing, discovery, code prompt, storing) breaks while the library works
    a, b = stores
    port, announced = _free_port(), []
    t, out = _run_pair(a, port, announced)
    if mode == "address-and-prompt":
        rc = _join(b, ["--address", f"127.0.0.1:{port}", "--name", "joiner"], port, ask_code=lambda: CODE)
    elif mode == "found-on-the-network":
        found = [("serving-box", "127.0.0.1", 1, "SHA256:x", "serving"), ("pair-box", "127.0.0.1", port, "SHA256:y", "pairing")]
        rc = _join(b, [CODE, "--name", "joiner"], port, browse=lambda: found)
    else:
        monkeypatch.setattr(sys, "stdin", io.StringIO(CODE + "\n"))
        rc = _join(b, ["--address", f"127.0.0.1:{port}", "--name", "joiner"], port)
    assert rc == 0
    t.join(10)
    assert out == [0]
    shown = capsys.readouterr().out
    assert CODE in shown and "expires" in shown and f"listening on 127.0.0.1:{port}" in shown
    assert announced[0][1:3] == (port, "pairing") and announced[0][3] == identity.load_or_create(a).fingerprint
    assert announced[-1] == "closed"
    assert Peers(a).get("joiner") is not None and len(Peers(b).list()) == 1
    assert Peers(b).list()[0].fingerprint == identity.load_or_create(a).fingerprint


def test_join_asks_for_an_address_when_several_or_none_pair_and_a_wrong_code_is_not_echoed(stores, capsys):
    # bug: guessing between two pairing machines could hand the code to the wrong one; the typed code leaking into an error line
    two = [("one", "10.0.0.1", 7900, "SHA256:x", "pairing"), ("two", "10.0.0.2", 7900, "SHA256:y", "pairing")]
    assert cmd_mesh(stores[1], ["join", CODE], browse=lambda: two) == 1
    err = capsys.readouterr().err
    assert "--address" in err and "one" in err and "two" in err
    assert cmd_mesh(stores[1], ["join", CODE], browse=lambda: []) == 1
    assert "--address" in capsys.readouterr().err
    a, b = stores
    port, announced = _free_port(), []
    t, out = _run_pair(a, port, announced)
    assert _join(b, ["000000", "--address", f"127.0.0.1:{port}"], port) == 1
    err = capsys.readouterr().err
    assert "wrong code" in err and "000000" not in err
    assert _join(b, [CODE, "--address", f"127.0.0.1:{port}"], port) == 0
    t.join(10)
