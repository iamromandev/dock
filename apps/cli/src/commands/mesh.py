"""dock mesh pair|join|peers|forget|serve|stop|use|routes|share|pull: pair machines on the LAN, share model servers and
weights, run servers on a peer."""

from __future__ import annotations

import getpass
import socket
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from hostkit import uimsg
from hostkit.manifest import ManifestError
from hostkit.mesh import discovery, identity, pair, runner, tlsctx, wire
from hostkit.mesh import pull as weight_pull
from hostkit.mesh.jobs import JobStore, jobs_root
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.routes import AutoRoutes, Routes
from hostkit.mesh.share import ShareSettings
from hostkit.mesh.wire import DEFAULT_PORT, MeshError

from src.commands.queue import dock_exe

USAGE = """\
usage: dock mesh pair [--port 7900]
       dock mesh join [--address host[:port]] [--name <name>] [<code>]
         (leave <code> out: it is asked for without echo, or read from stdin; a code on the command
          line stays in the shell history and the process list)
       dock mesh serve <server>... [--background] [--port 7900]
       dock mesh stop
       dock mesh peers
       dock mesh forget <peer>
       dock mesh use <server> <peer>
       dock mesh use <server> --auto
       dock mesh use <server> --local
       dock mesh routes
       dock mesh share weights on|off|status
       dock mesh share jobs on|off|status
       dock mesh pull <plugin>
"""

BIND = "0.0.0.0"  # the pairing window listens on the LAN; it closes at the first success, 5 wrong codes or 2 minutes
PAIR_SECONDS = 120
PROBE_SECONDS = 1.0
SHARING_NOTE = (
    "a paired machine gets full access to everything shared (for llm, the whole Ollama API, pull and delete "
    "included); only private LAN addresses connect (Tailscale's 100.64.0.0/10 is refused); servers started for a "
    "peer keep running after 'dock mesh stop'")


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def parse_address(text: str) -> tuple[str, int | None]:
    """`host`, `host:port`, `[v6]:port` or a bare IPv6 address -> (host, port or None). ValueError on a bad port."""
    if text.startswith("["):
        host, _, rest = text[1:].partition("]")
        if rest and not rest.startswith(":"):
            raise ValueError(text)
        port = rest[1:]
    elif text.count(":") == 1:
        host, _, port = text.partition(":")
    else:
        host, port = text, ""
    if not host:
        raise ValueError(text)
    if port and not (port.isascii() and port.isdigit() and 1 <= int(port) <= 65535):
        raise ValueError(text)
    return host, int(port) if port else None


def _port(text: str) -> int | None:
    return int(text) if text.isascii() and text.isdigit() and 1 <= int(text) <= 65535 else None


def _ask_code() -> str:
    """The pairing code from a hidden prompt on a terminal, or one line of stdin when it is piped."""
    if sys.stdin.isatty():
        return getpass.getpass("pairing code: ").strip()
    return sys.stdin.readline().strip()


def cmd_mesh(store, args: list[str], *, code: str | None = None, bind: str | None = None,
             browse: Callable[[], list] = discovery.browse, announce: Callable = discovery.announce,
             probe: Callable[[Peer], bool] | None = None, ask_code: Callable[[], str] = _ask_code,
             servers: Callable[[Peer], list[str] | None] | None = None, serve: Callable = runner.serve,
             stop: Callable = runner.stop, info: Callable[[Peer], dict | None] | None = None,
             pull: Callable = weight_pull.pull, tty: bool | None = None) -> int:
    """`code`, `bind`, `browse`, `announce`, `probe`, `ask_code`, `servers`, `serve` and `stop` replace the generated
    code, the pairing interface, mDNS, the online check, the code prompt, the `list` op, the gateway and its stop (tests);
    `info` replaces the `info` op (a peer's details, None when it cannot answer); `pull` replaces the weight copy and
    `tty` (default: whether stderr is a terminal) decides whether its progress line is shown."""
    sub, rest = (args[0] if args else ""), args[1:]
    try:
        if sub == "pair":
            if rest == []:
                return _pair(store, DEFAULT_PORT, code, bind or BIND, announce)
            if len(rest) == 2 and rest[0] == "--port" and (port := _port(rest[1])) is not None:
                return _pair(store, port, code, bind or BIND, announce)
        elif sub == "join":
            parsed = _join_args(rest)
            if parsed is not None:
                return _join(store, *parsed, browse, ask_code)
        elif sub == "peers" and rest == []:
            return _peers(store, probe, servers, info)
        elif sub == "serve":
            parsed_serve = _serve_args(rest)
            if parsed_serve is not None and (
                parsed_serve[0] or ShareSettings(store).weights() or ShareSettings(store).jobs()
            ):
                return _serve(store, *parsed_serve, serve)
        elif sub == "stop" and rest == []:
            return _stop(store, stop)
        elif sub == "forget" and len(rest) == 1:
            return _forget(store, rest[0])
        elif sub == "use" and len(rest) == 2 and rest[1] == "--local":
            return _unuse(store, rest[0])
        elif sub == "use" and len(rest) == 2 and rest[1] == "--auto" and not rest[0].startswith("-"):
            return _use_auto(store, rest[0])
        elif sub == "use" and len(rest) == 2 and not rest[0].startswith("-") and not rest[1].startswith("-"):
            return _use(store, rest[0], rest[1])
        elif sub == "routes" and rest == []:
            return _routes(store)
        elif sub == "share" and len(rest) == 2 and rest[0] == "weights" and rest[1] in ("on", "off", "status"):
            return _share_weights(store, rest[1])
        elif sub == "share" and len(rest) == 2 and rest[0] == "jobs" and rest[1] in ("on", "off", "status"):
            return _share_jobs(store, rest[1])
        elif sub == "pull" and len(rest) == 1 and not rest[0].startswith("-"):
            return _pull(store, rest[0], pull, sys.stderr.isatty() if tty is None else tty)
    except (MeshError, OSError) as e:
        _err(f"dock: mesh: {uimsg.sanitize(str(e))}")
        return 1
    _err(USAGE.rstrip())
    return 2


def _pair(store, port: int, code: str | None, bind: str, announce: Callable) -> int:
    me = identity.load_or_create(store)

    def show(shown: str, expires: float) -> None:
        print(f"pairing code: {shown}  (expires at {time.strftime('%H:%M:%S', time.localtime(expires))})")
        print("on the other machine run: dock mesh join   (and type the code)")

    def listening(bound: int) -> None:
        where = discovery.local_addresses() if bind == BIND else [bind]
        print("listening on " + ", ".join(f"{a}:{bound}" for a in where))

    close = lambda: None  # noqa: E731
    try:
        close = announce(me.name, port, discovery.ROLE_PAIRING, me.fingerprint)
    except MeshError as e:
        _err(f"dock: mesh: not announced on the network ({e}); the other machine needs --address")
    try:
        peer = pair.host_pairing(store, me, port=port, timeout=PAIR_SECONDS, code=code, bind=bind, show=show,
                                  on_listen=listening)
    except KeyboardInterrupt:
        _err("dock: mesh: pairing cancelled")
        return 130
    finally:
        close()
    print(f"paired with {uimsg.sanitize(peer.name)} ({peer.fingerprint}) at {peer.address}")
    return 0


def _join_args(rest: list[str]) -> tuple[str | None, str | None, str | None] | None:
    """(code or None, address, name); the code is the one positional argument, before or after the flags."""
    code = None
    if rest and not rest[0].startswith("-"):
        code, rest = rest[0], rest[1:]
    address = name = None
    items = rest
    while items:
        flag, value = items[0], (items[1] if len(items) > 1 else None)
        if value is None or flag not in ("--address", "--name"):
            return None
        if flag == "--address":
            try:
                parse_address(value)
            except ValueError:
                return None
            address = value
        else:
            name = value
        items = items[2:]
    return code, address, name


def _join(store, code: str | None, address: str | None, name: str | None, browse: Callable,
          ask_code: Callable[[], str]) -> int:
    me = identity.load_or_create(store)
    if address is None:
        found = [f for f in browse() if f[4] == discovery.ROLE_PAIRING and f[3] != me.fingerprint]
        if not found:
            _err("dock: mesh: no machine is pairing on the network: run 'dock mesh pair' there, or pass --address")
            return 1
        if len(found) > 1:
            names = ", ".join(f"{uimsg.sanitize(f[0])} ({f[1]}:{f[2]})" for f in found)
            _err(f"dock: mesh: several machines are pairing: {names}; pass --address host[:port]")
            return 1
        host, port = found[0][1], found[0][2]
        print(f"found {uimsg.sanitize(found[0][0])} at {host}:{port}")
    else:
        host, given = parse_address(address)
        port = given or DEFAULT_PORT
    if code is None:
        code = ask_code()
    try:
        peer = pair.join(store, me, code, host, port, name=name)
    except ConnectionRefusedError:
        _err(f"dock: mesh: nothing is listening at {host}:{port}: is 'dock mesh pair' running there?")
        return 1
    print(f"paired with {uimsg.sanitize(peer.name)} ({peer.fingerprint}) at {peer.address}:{peer.port}")
    return 0


def _serve_args(rest: list[str]) -> tuple[list[str], bool, int] | None:
    names: list[str] = []
    background, port = False, DEFAULT_PORT
    items = list(rest)
    while items:
        item = items.pop(0)
        if item == "--background":
            background = True
        elif item == "--port":
            value = _port(items.pop(0)) if items else None
            if value is None:
                return None
            port = value
        elif item.startswith("-"):
            return None
        else:
            names.append(item)
    return names, background, port


def _serve(store, names: list[str], background: bool, port: int, serve: Callable) -> int:
    settings = ShareSettings(store)
    only = ("jobs" if settings.jobs() and not settings.weights()
            else "model weights" + (" and jobs" if settings.jobs() else ""))
    shown = ", ".join(uimsg.sanitize(n) for n in names) or f"{only} only"
    exe = dock_exe()  # the gateway runs the jobs peers send as `dock` subprocesses
    if exe is None and settings.jobs():
        _err("dock: mesh: job sharing is on but the dock executable was not found, so jobs can't run here")
    if not background:
        print(f"sharing {shown} on port {port}; Ctrl-C stops", file=sys.stderr)
        print(f"note: {SHARING_NOTE}", file=sys.stderr)
        serve(store, names, background=False, port=port, exe=exe)
        return 0
    st = serve(store, names, background=True, port=port, exe=exe)
    print(f"sharing {', '.join(st.servers) or f'{only} only'} on port {st.port} in the background (pid {st.pid}); "
          "stop with: dock mesh stop")
    print(f"note: {SHARING_NOTE}")
    return 0


def _stop(store, stop: Callable) -> int:
    if not stop(store):
        _err("dock: mesh: the gateway is not running")
        return 1
    print("stopped the mesh gateway")
    return 0


def _list_servers(me: identity.Identity, p: Peer) -> list[str] | None:
    """The server names a peer shares, or None when it cannot be asked."""
    try:
        with socket.create_connection((p.address, p.port), PROBE_SECONDS) as sock:
            sock.settimeout(PROBE_SECONDS)
            tls, _ = tlsctx.client_handshake(tlsctx.client_ctx(me), sock, p.fingerprint)
            with tls:
                wire.write_header(tls, {"op": "list"})
                reply = wire.read_header(tls)
    except (MeshError, OSError):
        return None
    names = reply.get("servers")
    if reply.get("ok") is not True or not isinstance(names, list):
        return None
    return [n for n in names if isinstance(n, str)]


def _ask_info(me: identity.Identity, p: Peer) -> dict | None:
    """A peer's `info` reply, or None when it cannot be asked or does not know the op (an older dock)."""
    try:
        with socket.create_connection((p.address, p.port), PROBE_SECONDS) as sock:
            sock.settimeout(PROBE_SECONDS)
            tls, _ = tlsctx.client_handshake(tlsctx.client_ctx(me), sock, p.fingerprint)
            with tls:
                wire.write_header(tls, {"op": "info"})
                reply = wire.read_header(tls)
    except (MeshError, OSError):
        return None
    return reply if reply.get("ok") is True else None


def _show(value, unit: str = "") -> str:
    if value is None or isinstance(value, bool) or not isinstance(value, (int, str)):
        return "?"
    return uimsg.sanitize(f"{value}{unit}")


def _detail_line(info: dict) -> str:
    """One line of what a peer reported: GPU, memory, cpus, system, dock version and its servers' state."""
    gpu = info.get("gpu") if isinstance(info.get("gpu"), dict) else {}
    mem = info.get("memory_mb") if isinstance(info.get("memory_mb"), dict) else {}
    kind = gpu.get("kind")
    if kind == "none":
        gpu_text = "no gpu"
    elif kind is None:
        gpu_text = "gpu ?"
    else:
        gpu_text = " ".join([_show(kind), _show(gpu.get("name")), _show(gpu.get("memory_mb"), " MB")])
    parts = [gpu_text, f"mem {_show(mem.get('available'))}/{_show(mem.get('total'), ' MB')}",
             f"{_show(info.get('cpus'))} cpus", f"{_show(info.get('os'))} {_show(info.get('arch'))}",
             f"dock {_show(info.get('dock'))}"]
    states = []
    served = info.get("servers") if isinstance(info.get("servers"), dict) else {}
    for name, st in served.items():
        st = st if isinstance(st, dict) else {}
        n = st.get("sessions")
        if st.get("running") is not True:
            state = "stopped"
        elif isinstance(n, int) and n > 0:
            state = f"{n} session{'s' if n != 1 else ''}"
        else:
            state = "idle"
        states.append(f"{uimsg.sanitize(str(name))} {state}")
    if states:
        parts.append(", ".join(states))
    return " · ".join(parts)


def _peers(store, probe: Callable[[Peer], bool] | None, servers: Callable[[Peer], list[str] | None] | None,
           info: Callable[[Peer], dict | None] | None = None) -> int:
    peers = Peers(store).list()
    if not peers:
        print("no machines paired: run 'dock mesh pair' on one and 'dock mesh join <code>' on the other")
        return 0
    me = identity.load_or_create(store)
    if probe is None:
        def probe(p: Peer) -> bool:
            return tlsctx.probe(me, p.address, p.port, p.fingerprint, PROBE_SECONDS)

    if servers is None:
        def servers(p: Peer) -> list[str] | None:
            return _list_servers(me, p)

    if info is None:
        def info(p: Peer) -> dict | None:
            return _ask_info(me, p)

    def look(p: Peer) -> tuple[bool, list[str] | None, dict | None]:
        if not probe(p):
            return False, None, None
        details = info(p)
        if details is not None and isinstance(details.get("servers"), dict):
            return True, sorted(str(n) for n in details["servers"]), details
        return True, servers(p), None  # an older dock: the list op still works

    with ThreadPoolExecutor(max_workers=min(len(peers), 8)) as pool:
        seen = list(pool.map(look, peers))
    rows = [("NAME", "FINGERPRINT", "ADDRESS", "ONLINE", "SERVERS")]
    details_of: dict[str, str] = {}
    for p, (up, shared, details) in zip(peers, seen, strict=True):
        if up:
            details_of[p.name] = _detail_line(details) if details is not None else "details unknown"
        rows.append((uimsg.sanitize(p.name), uimsg.sanitize(p.fingerprint), uimsg.sanitize(f"{p.address}:{p.port}"),
                     "yes" if up else "no",
                     uimsg.sanitize(",".join(shared)) if shared else "-"))
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    for i, r in enumerate(rows):
        print("  ".join(c.ljust(w) for c, w in zip(r[:4], widths, strict=True)) + "  " + r[4])
        if i and (line := details_of.get(peers[i - 1].name)):
            print("    " + line)
    return 0


def _forget(store, name: str) -> int:
    peer = Peers(store).get(name)
    if peer is None:
        _err(f"dock: mesh: no peer called '{uimsg.sanitize(name)}' (see 'dock mesh peers')")
        return 1
    removed = _forget_routes(store, peer)  # first: a failure here leaves the peer paired, with its routes, to retry
    Peers(store).remove(name)
    print(f"forgot {uimsg.sanitize(peer.name)}; its open sessions end within about 2 seconds")
    if removed:
        print(f"removed routes: {', '.join(uimsg.sanitize(r) for r in removed)} (they run on this machine again)")
    return 0


def _forget_routes(store, peer: Peer) -> list[str]:
    """Drop the routes to this peer and every plugin's consent to use it; the server names that were routed to it."""
    return Routes(store).forget_peer(peer.name)


def _check_known(store, server: str) -> None:
    known = runner.shareable(store)  # the plugin must be installed here too: dock reads its port from it
    if server not in known:
        runner.refuse_local_only(store, [server], known)
        raise MeshError(f"'{uimsg.sanitize(server)}' is not an installed plugin with a server "
                        f"(known: {', '.join(sorted(known))}); the plugin has to be installed on both machines")


def _use_auto(store, server: str) -> int:
    _check_known(store, server)
    if not Peers(store).list():
        raise MeshError("no machines paired (see 'dock mesh peers'): pair one first, then run this again")
    AutoRoutes(store).set(server)
    print(f"{server} now runs on the best online peer, picked on every run (idle first, then GPU, then free "
          "memory); each plugin asks once per peer before it uses it, and a run fails (it never falls back to "
          "this machine) when no peer can run it")
    print(f"back to this machine: dock mesh use {server} --local")
    return 0


def _use(store, server: str, peer: str) -> int:
    _check_known(store, server)
    paired = Peers(store).get(peer)
    if paired is None:
        raise MeshError(f"no peer called '{uimsg.sanitize(peer)}' (see 'dock mesh peers')")
    Routes(store).set(server, peer, paired.fingerprint)
    print(f"{server} now runs on {uimsg.sanitize(peer)}; each plugin that uses it asks once before it does, and a run "
          f"fails (it never falls back to this machine) while {uimsg.sanitize(peer)} is down or not sharing {server}")
    print(f"back to this machine: dock mesh use {server} --local")
    return 0


def _unuse(store, server: str) -> int:
    peer = Routes(store).unset(server)
    was_auto = AutoRoutes(store).unset(server)
    if peer is None and not was_auto:
        print(f"{uimsg.sanitize(server)} had no route; it runs on this machine")
    elif peer is None:
        print(f"{uimsg.sanitize(server)} runs here again (it was routed automatically)")
    else:
        print(f"{uimsg.sanitize(server)} runs here again (it was on {uimsg.sanitize(peer)})")
    return 0


AUTO_IGNORED = " (auto route ignored while a fixed one is set)"


def _routes(store) -> int:
    fixed = Routes(store).all()
    auto = AutoRoutes(store).all()
    # the same priority as routed(): a fixed route wins; an auto entry beside it (an older dock set it) is only noted
    routes = {**dict.fromkeys(auto, "auto"), **{s: p + AUTO_IGNORED if s in auto else p for s, p in fixed.items()}}
    if not routes:
        print("no routes: every server runs on this machine; to use a peer's: dock mesh use <server> <peer>, "
              "or the best one on every run: dock mesh use <server> --auto")
        return 0
    rows = [("SERVER", "PEER"), *((uimsg.sanitize(s), uimsg.sanitize(p)) for s, p in sorted(routes.items()))]
    width = max(len(r[0]) for r in rows)
    for server, peer in rows:
        print(f"{server.ljust(width)}  {peer}")
    return 0


def _share_weights(store, action: str) -> int:
    settings = ShareSettings(store)
    if action == "status":
        print(f"weight sharing: {'on' if settings.weights() else 'off'}")
        return 0
    settings.set_weights(action == "on")
    print(f"weight sharing: {action}")
    if action == "on":
        print("paired machines can copy the model weights of your installed plugins (each file is checked against the "
              "plugin's lock); this only works while the gateway runs: dock mesh serve [<server>...] --background")
    return 0


def _share_jobs(store, action: str) -> int:
    settings = ShareSettings(store)
    if action == "status":
        on = settings.jobs()
        line = f"job sharing: {'on' if on else 'off'}"
        if on:
            root = jobs_root(store, create=False)  # a status question creates nothing
            queued, running = JobStore(root, create=False).counts() if root.is_dir() else (0, 0)
            line += f" ({queued} queued, {running} running)"
        print(line)
        return 0
    settings.set_jobs(action == "on")
    print(f"job sharing: {action}")
    if action == "on":
        print("paired machines can send you jobs that run here, unattended, as dock commands in the usual sandbox "
              "with your installed plugins and permissions (same plugin versions on both machines); this only works "
              "while the gateway runs: dock mesh serve [<server>...] --background")
    return 0


def _megabytes(n: int) -> str:
    return f"{n / 1e6:.1f} MB"


def _pull(store, name: str, pull: Callable, tty: bool) -> int:
    try:
        manifest = store.get(name) if name in store.index() else store.resolve(name)[0]
    except ManifestError as e:
        _err(f"dock: mesh: {uimsg.sanitize(str(e))}")
        return 1
    short = uimsg.sanitize(manifest.id.rsplit(".", 1)[-1])
    if manifest.weights is None:
        print(f"{short}: declares no weights")
        return 1
    shown = [0]  # length of the progress line on the terminal (0: none)

    def progress(done: int, total: int, path: str) -> None:
        if tty:
            line = f"{short}: {done / 1e6:.1f} / {total / 1e6:.1f} MB  {uimsg.sanitize(path)}"
            print("\r" + line.ljust(shown[0]), end="", file=sys.stderr, flush=True)  # cover a longer line before it
            shown[0] = len(line)

    try:
        res = pull(store, manifest.id, progress=progress)
    finally:
        if shown[0]:
            print("\r" + " " * shown[0] + "\r", end="", file=sys.stderr, flush=True)
    if res.already:
        print(f"{short}: already present")
    elif res.copied:
        count = len(res.copied)
        print(f"{short}: {count} file{'s' if count != 1 else ''}, {_megabytes(res.bytes)} from "
              f"{uimsg.sanitize(res.peer or '?')} ({res.seconds:.1f} s)")
    elif res.skipped:  # a peer answered but nothing could be copied: not the same as nobody sharing
        print(f"{short}: nothing could be copied")
    else:
        print(f"{short}: no sharing peer has these weights; they will download from the internet on first use")
    for path, reason in res.skipped:
        print(f"skipped {uimsg.sanitize(path)}: {uimsg.sanitize(reason)}")
    return 0 if res.missing_after == 0 else 1
