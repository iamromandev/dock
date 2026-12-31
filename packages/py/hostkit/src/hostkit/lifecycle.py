"""spawn -> initialize -> invoke* -> shutdown (kill on timeout)

A Session starts the plugin that owns a command and keeps it running, so it can handle many invokes (the shell).
One-shot `dock <command>` is a Session with a single invoke. On close, everything the session started is stopped,
newest first.
"""

from __future__ import annotations

import itertools
import os
import time
from collections.abc import Callable, Sequence

from hostkit import API_VERSION, __version__, approve, hubpins, isolation, server
from hostkit.broker import LLM_ID, LlmBroker
from hostkit.inputs import parse_for
from hostkit.manifest import Manifest, ManifestError
from hostkit.mesh import forward, localonly, pull
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.routes import Routes, routed, server_name
from hostkit.mesh.wire import MeshError
from hostkit.process import CANCELLED, Cancelled, Hub, PluginError, PluginProcess
from hostkit.store import Store
from hostkit.ui import UI
from hostkit.uimsg import sanitize

INIT_TIMEOUT = 10
SESSION_WORK_DIR = object()  # Session.start's default: the session's own work folder
CANCEL_GRACE = float(os.environ.get("DOCK_CANCEL_GRACE", 5))  # seconds a plugin gets to honour `cancel`


class Session:
    def __init__(
        self,
        store: Store,
        ui_factory: Callable[[str], UI],
        *,
        verbose: bool = False,
        work_dir=None,
        approver: approve.Approver | None = None,
        picked: Sequence[isolation.Picked] = (),
        building: Callable[[UI, str], None] | None = None,
    ):
        self.store = store
        # who is asked whether a plugin may use a server on a paired machine (default: nobody, so a first use fails)
        self.approver = approver or approve.Approver(False, False, lambda _question: None, store.notice)
        self.forwards: dict[
            str, forward.Forwarder
        ] = {}  # server name -> its mesh forwarder; stopped when the run ends
        self.ui_factory = ui_factory  # plugin id -> who shows that plugin's messages
        self.work_dir = work_dir  # a flow's work folder: mounted read-write into every plugin
        self.picked = tuple(picked)  # what the plugin of the run gets in place of the in folder (fs:read:in)
        self.building = building  # told the run's UI and a plugin id right before that plugin's image is built
        self._run_ui: UI | None = None  # of the run under way: dev.dock.llm, which a call starts, has none
        self.verbose = verbose
        self.hub = Hub()  # all plugins of the session share one inbox
        self.procs: list[PluginProcess] = []  # start order
        self.commands: dict[str, PluginProcess] = {}  # plugin id -> running command plugin
        self.last_used: dict[PluginProcess, float] = {}  # time.monotonic()
        self._cancels = itertools.count(1)  # next() is atomic: cancel() needs no lock
        self._issued = 0  # the number of the latest cancel()
        # (id, pid, lstart) of the servers this session started (see server.identity): the shell stops them on exit
        self.started_servers: set[tuple[str, int, str]] = set()
        self.broker: LlmBroker | None = None  # llm.chat: made on the first call, closed when the run ends

    def _ui(self, plugin_id: str) -> UI:
        """Who shows this plugin's messages: whatever the factory of the host makes."""
        return self.ui_factory(plugin_id)

    # starting plugins ------------------------------------------------------
    def start(
        self,
        manifest: Manifest,
        ui: UI,
        *,
        work_dir=SESSION_WORK_DIR,
        picked: Sequence[isolation.Picked] = (),
    ) -> PluginProcess:
        """`work_dir` overrides the session's work folder for this plugin (None: no work folder, as for dev.dock.llm).
        `picked`: only for the plugin the files were picked for, never by default."""
        # may build an image; raises before anything starts
        self._refuse_peer_job(manifest)  # here too: llm.chat starts dev.dock.llm without a _run of its own
        work_dir = self.work_dir if work_dir is SESSION_WORK_DIR else work_dir
        extra_env = None
        if (
            manifest.id == LLM_ID and routed(self.store, "llm") is not None
        ):  # a routed llm: its URL is the forwarder's
            self._forward(
                None, "llm", forward.LLM_FORWARD_PORT
            )  # who may use it was settled per caller, before the run
            extra_env = {"DOCK_LLM_URL": forward.LLM_URL}
        building, shown = self.building, self._run_ui or ui
        try:
            launch = isolation.prepare(
                self.store,
                manifest,
                work_dir=work_dir,
                **({"extra_env": extra_env} if extra_env else {}),
                **({"picked": picked} if picked else {}),
                **({"building": lambda: building(shown, manifest.id)} if building else {}),
            )
        except isolation.PickedError as e:  # the run failed, not the host: its text is for the user
            raise PluginError(str(e)) from None
        if self.cancelled:  # cancel() came while the image was prepared: stop before a container exists
            raise Cancelled
        proc = PluginProcess(manifest, self.store.log_path(manifest.id), ui.handlers(), launch, self.hub)
        proc.on_gone = self._gone
        proc.start()
        self.procs.append(proc)
        self.last_used[proc] = time.monotonic()
        was_waiting, self.hub.waiting = (
            self.hub.waiting,
            True,
        )  # the broker starts dev.dock.llm while an invoke waits
        try:
            answer = proc.request(
                "initialize",
                {
                    "api_version": API_VERSION,
                    "host": {"name": "dock", "version": __version__},
                    "data_dir": str(self.store.data_dir(manifest.id)),
                },
                timeout=INIT_TIMEOUT,
            )
            name = answer.get("name") if isinstance(answer, dict) else None
            proc.name = name if isinstance(name, str) else None
        except BaseException as e:
            # A half-started plugin must not stay registered: it would be orphaned
            # (never mapped as a command) and a retry would start another.
            if isinstance(e, KeyboardInterrupt):
                try:
                    proc.notify("cancel")  # let a slow initialize stop early
                except PluginError:
                    pass
            self.stop_proc(proc)
            raise
        finally:
            self.hub.waiting = was_waiting
        return proc

    # local_only servers -------------------------------------------------------------
    def _refuse_peer_job(self, manifest: Manifest) -> None:
        """MeshError when this process runs a paired machine's job and the plugin's server is `local_only`."""
        if localonly.in_peer_job() and localonly.is_local_only(manifest):
            raise MeshError(localonly.not_for_peers(manifest.id))

    def _check_used(self, manifest: Manifest, plugin_id: str, dep: Manifest) -> None:
        """MeshError when `manifest` may not use the server of `dep` because it is `local_only`: for a paired machine's
        job, or with a route, which would send what is meant for this machine to a peer."""
        if not localonly.is_local_only(dep):
            return
        if localonly.in_peer_job():
            raise MeshError(localonly.not_for_peers(plugin_id, used_by=manifest.id))
        short = server_name(plugin_id)
        if short is not None and routed(self.store, short) is not None:
            raise MeshError(
                f"{localonly.stays_here(short)}, but it is routed to a paired machine; "
                f"to remove the route: dock mesh use {short} --local"
            )

    def _check_local_only(self, manifest: Manifest) -> None:
        """The two checks above for everything a run needs, before any of it starts."""
        self._refuse_peer_job(manifest)
        for pid in manifest.uses_servers:
            try:
                dep = self.store.get(pid)
            except ManifestError:  # said, and the run stopped, when its turn comes
                continue
            self._check_used(manifest, pid, dep)

    # mesh routes -------------------------------------------------------------------
    def _forward(self, plugin_id: str | None, name: str, port: int) -> None:
        """Serve the route of server `name` on 127.0.0.1:<port> until the run ends (MeshError: it cannot be).
        `plugin_id` None: the caller was settled already (see _consent_llm)."""
        running = self.forwards.get(name)
        auto = routed(self.store, name) == "auto"
        failed: dict[str, str] = {}  # auto: peers that failed their check after being chosen, and why
        while True:
            peer = self._auto_peer(plugin_id, name, running, failed) if auto else None
            try:
                self.forwards[name] = forward.ensure_forward(
                    self.store,
                    plugin_id,
                    name,
                    port,
                    self.store.notice,
                    lambda: self.cancelled,
                    self.approver,
                    running=running,
                    peer=peer,
                )
                return
            except forward.PeerUnusable as e:
                if peer is None:
                    raise
                failed[peer.name] = str(e)  # try the next best one that needs no question; never this machine
                if running is not None:  # it served the peer that failed
                    running.stop()
                    self.forwards.pop(name, None)
                running = None

    def _auto_peer(
        self, plugin_id: str | None, name: str, running: forward.Forwarder | None, failed: dict[str, str]
    ) -> Peer:
        """The peer of an automatic route for this run: the one its forwarder already serves (checked for `plugin_id`),
        else the best one now (see forward.choose). After a failure (`failed`) nobody is asked again: only a peer that
        is already allowed can take over."""
        if running is not None and running.alive and self._is_paired(running.peer):
            if plugin_id is not None:
                forward.consent(self.store, plugin_id, name, self.approver, peer=running.peer)
            return running.peer
        approver = None if failed else self.approver
        peer, why = forward.choose(self.store, plugin_id, name, approver, exclude=failed)
        self.store.notice(why)
        return peer

    def _is_paired(self, peer: Peer) -> bool:
        now = Peers(self.store).get(peer.name)
        return now is not None and now.fingerprint == peer.fingerprint

    def _prefetch(self, ui: UI) -> Callable[[Manifest], None]:
        """What `server.ensure` runs before it starts a server: copy missing weights from a paired machine."""
        return lambda m: pull.prefetch(
            self.store, m, ui.warn, self.store.weights_timeout, cancelled=lambda: self.cancelled
        )

    def _prune_forwards(self) -> None:
        """Stop the forwarders whose route is gone, points at another peer, or whose peer is not the paired one any more."""
        if not self.forwards:
            return
        routes, peers = Routes(self.store), Peers(self.store)
        for name, fwd in list(self.forwards.items()):
            if (
                routed(self.store, name) == "auto"
            ):  # chosen once for the run: kept while it is still that machine
                if not self._is_paired(fwd.peer):
                    self.forwards.pop(name).stop()
                continue
            peer_name = routes.get(name)
            peer = peers.get(peer_name) if peer_name is not None else None
            if (
                peer is None
                or peer.name != fwd.peer.name
                or peer.fingerprint != fwd.peer.fingerprint
                or routes.fingerprint(name) != peer.fingerprint
            ):
                self.forwards.pop(name).stop()

    def _consent_llm(self, manifest: Manifest) -> None:
        """A plugin that may call llm.chat (or dev.dock.llm itself) while llm is routed must be allowed to use it on that
        peer: asked here, before anything starts, in its own name. MeshError when it may not."""
        if not (manifest.id == LLM_ID or "llm" in manifest.permissions):
            return
        kind = routed(self.store, "llm")
        if kind == "auto":  # the peer is chosen for the caller, and the run's forwarder starts on it now
            self._forward(manifest.id, "llm", forward.LLM_FORWARD_PORT)
        elif kind is not None:
            forward.consent(self.store, manifest.id, "llm", self.approver)

    def _chat(self, proc: PluginProcess, manifest: Manifest, params: dict):
        """llm.chat of a plugin: with a routed llm the caller is checked on every chat (one forwarder serves them all)."""
        try:
            kind = routed(self.store, "llm")
            if kind == "auto":
                chosen = self.forwards.get("llm")
                if chosen is None:
                    raise MeshError("llm is routed automatically but no peer was chosen for this run")
                if not self._is_paired(
                    chosen.peer
                ):  # forgotten or paired again: its consents were for that machine
                    raise MeshError(
                        f"{sanitize(chosen.peer.name)} is not paired any more (or is another machine now): "
                        "llm.chat is refused until the next run"
                    )
                forward.consent(self.store, manifest.id, "llm", peer=chosen.peer)
            elif kind is not None:
                forward.consent(self.store, manifest.id, "llm")
        except MeshError as e:
            raise PluginError(str(e), -32000) from e
        return self._llm().submit(proc, params)

    def _stop_forwards(self) -> None:
        forwards, self.forwards = list(self.forwards.values()), {}
        for fwd in forwards:
            fwd.stop()

    # llm.chat ------------------------------------------------------------------------
    def _llm(self) -> LlmBroker:
        if self.broker is None:
            self.broker = LlmBroker(self)
        return self.broker

    def _handlers(self, proc: PluginProcess, manifest: Manifest, ui: UI) -> dict:
        """What the plugin of an invoke may send: the UI's messages, and llm.chat with the llm permission."""
        handlers = dict(ui.handlers())
        handlers.setdefault("rows", lambda p: None)  # for the list screen of a client: silent in a UI without one
        if "llm" in manifest.permissions:
            handlers["llm.chat"] = lambda p: self._chat(proc, manifest, p)
        return handlers

    def _gone(self, proc: PluginProcess) -> None:
        if self.broker is not None:
            self.broker.gone(proc)

    def _close_broker(self) -> None:
        broker, self.broker = self.broker, None
        if broker is not None:
            broker.close()

    # stopping ------------------------------------------------------------------
    def begin(self) -> None:
        """A new operation (a command, a flow) starts: a cancel() from before it is stale and does not count."""
        self.hub.floor = self._issued

    @property
    def cancelled(self) -> bool:
        """Whether cancel() was called since the operation began (begin()); a flow checks it between its steps."""
        return self._issued > self.hub.floor

    def cancel(self) -> None:
        """Ask the running operation to stop, as Ctrl-C does: same messages, same exit code 130.

        Safe from any thread and from a signal handler (no lock; the inbox is a SimpleQueue). A cancel counts for
        the operation that began last (begin()); one from before it, or with nothing running, is dropped. It lands
        in the invoke that waits, between a flow's steps (see `cancelled`), or before a container starts.

        Limits: the image build (isolation.prepare) is not interrupted; the host stops once it returns. A UI handler
        blocked on user input (prompt_user, form, pick) is not interrupted either: an embedding host's UI must unblock its
        own input when it cancels. A second cancel() during the grace period ends it early.
        """
        self._issued = n = next(self._cancels)
        self.hub.inbox.put((None, "cancel", n))

    def cancel_all(self) -> None:
        if self.broker is not None:
            self.broker.cancel_all()  # the callers hear -32800 at once
        for proc in self.procs:
            try:
                proc.notify("cancel")
            except PluginError:
                pass

    def stop_proc(self, proc: PluginProcess, force: bool = False) -> None:
        """Stop one process (shutdown first), and forget it.

        force: the plugin stopped answering; kill it without asking.
        """
        if not force and proc.forgotten:
            return
        self._stop_one(proc, force)

    def _stop_one(self, proc: PluginProcess, force: bool) -> None:
        try:
            proc.kill() if force else proc.stop()
        finally:
            self._forget(proc)

    def _forget(self, proc: PluginProcess) -> None:
        if proc in self.procs:
            self.procs.remove(proc)
        self.last_used.pop(proc, None)
        for key in [k for k, v in list(self.commands.items()) if v is proc]:
            self.commands.pop(key, None)
        proc.forgotten = True
        proc.gone()
        for key in [k for k in list(self.hub.replies) if k[0] is proc]:
            self.hub.replies.pop(key, None)

    def drain_pending(self, deadline: float) -> bool:
        """Handle the plugins' messages until none owes a reply, or `deadline` (time.monotonic()) passes.

        After `cancel`, a plugin may still owe a reply (an invoke it is winding down, or a request
        the host sent); it gets the rest of the grace period. A plugin that exited can no longer
        answer and does not count. Returns True when nothing is owed.
        """
        was_waiting, self.hub.waiting = (
            self.hub.waiting,
            True,
        )  # a second cancel() ends the grace period early
        try:
            while True:
                if not any(p.pending and p.alive() for p in self.procs):
                    return True
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self.hub.pump(remaining)
        finally:
            self.hub.waiting = was_waiting

    def _stop_unresponsive(self, ui: UI | None = None) -> None:
        """After cancel and its grace period: a plugin still owing a reply is stuck.

        It would answer the next request late (or never) and leak output into it,
        so it is killed and starts afresh on next use. Replies that nobody waits
        for any more are dropped. `ui` is who says so: the one of the run, as it may be drawing.
        """
        for proc in list(self.procs):
            if proc.pending:
                if proc.alive():
                    (ui or self._ui(proc.manifest.id)).warn("did not stop on cancel; stopped it")
                self.stop_proc(proc, force=True)
        self.hub.replies.clear()

    def _interrupted(self, ui: UI) -> None:
        """Ctrl-C during an invoke: cancel, give everyone one shared grace period, kill the stuck.

        A second Ctrl-C ends the wait early. The kill step runs on every path.
        """
        deadline = time.monotonic() + CANCEL_GRACE
        try:
            ui.warn("interrupted, cancelling…")
            self.cancel_all()
            self.drain_pending(deadline)
        except PluginError, KeyboardInterrupt:
            pass
        finally:
            self._stop_unresponsive(ui)  # the UI that draws this run: a second one would draw over it

    def stop_plugin(self, plugin_id: str) -> bool:
        victims = [p for p in self.procs if p.manifest.id == plugin_id]
        for proc in reversed(victims):
            self.stop_proc(proc)
        return bool(victims)

    def reap_idle(self, timeout: float) -> list[str]:
        """Stop processes idle for more than `timeout` seconds (0 = never); returns their ids."""
        if timeout <= 0:
            return []
        now = time.monotonic()
        reaped = []
        for proc in list(self.procs):
            if now - self.last_used.get(proc, now) > timeout:
                self.stop_proc(proc)
                reaped.append(proc.manifest.id)
        return reaped

    def running(self) -> list[tuple[str, float, str]]:
        """(plugin id, idle seconds, container runtime) per running plugin."""
        now = time.monotonic()
        return [(p.manifest.id, now - self.last_used.get(p, now), p.launch.runtime) for p in self.procs]

    def close(self) -> None:
        """Stop everything, newest first, even if one stop fails; then re-raise the first failure."""
        first: BaseException | None = None
        try:
            self._close_broker()
        except BaseException as e:
            first = e
        for proc in reversed(list(self.procs)):
            try:
                self.stop_proc(proc)
            except BaseException as e:  # includes Ctrl-C; the others must still stop
                first = first or e
        try:
            self._stop_forwards()  # after the plugins: their containers may still be using them
        except BaseException as e:
            first = first or e
        if first is not None:
            raise first

    # running a command -----------------------------------------------------------
    def _invoke(
        self, manifest: Manifest, command: str, args: list[str], ui: UI, inputs: dict | None = None
    ) -> dict:
        """`inputs` given (a flow step): sent as they are, `args` are not parsed."""
        # every plugin run records this home's pins (a home installed before records existed gets one now); cheap
        # when nothing changed, and a failure is only a warning
        hubpins.refresh(self.store, warn=ui.warn)
        self._run_ui = ui
        try:
            return self._run(manifest, command, args, ui, inputs)
        finally:
            self._run_ui = None
            self._stop_forwards()  # the run is over: its local ports are not open to the machine's other processes

    def _run(self, manifest: Manifest, command: str, args: list[str], ui: UI, inputs: dict | None) -> dict:
        # Parse first: a usage error (UsageError) must surface before anything starts.
        if inputs is None:
            inputs = parse_for(manifest, command, args)
        proc = self.commands.get(manifest.id)
        try:
            while self.hub.pump(
                0
            ):  # a cancel() that came while nothing ran is not acted on here (waiting is False)
                pass
            if (
                self.cancelled
            ):  # ... but one of this operation (between a flow's steps) stops it before it starts
                raise Cancelled
            if proc is not None and not proc.alive():
                self.stop_proc(proc)
                proc = None

            def on_start(record):
                self.started_servers.add(server.identity(record))

            try:  # on every invoke (a server may have died since): the granted servers it calls, then its own
                self._check_local_only(manifest)
                self._prune_forwards()
                self._consent_llm(manifest)
                for pid in manifest.uses_servers:
                    shown = sanitize(pid)
                    try:
                        dep = self.store.get(pid)
                    except ManifestError as e:
                        if pid not in self.store.index():
                            ui.warn(f"needs {shown}; install it with: dock plugin install {shown}")
                        else:
                            ui.warn(sanitize(str(e)))
                        return {"exit_code": 1}
                    if dep.server is None:
                        ui.warn(f"{shown} has no server")
                        return {"exit_code": 1}
                    self._check_used(manifest, pid, dep)  # again: it may have been reinstalled since
                    short = server_name(pid)  # the name a server is shared and routed by
                    if short is not None and routed(self.store, short) is not None:
                        self._forward(manifest.id, short, dep.server.port)  # not started or granted here
                        continue
                    if not self.store.server_granted(dep):
                        ui.warn(
                            f"{shown}'s server is not approved; reinstall it: dock plugin install {shown}"
                        )
                        return {"exit_code": 1}
                    server.ensure(
                        self.store,
                        dep,
                        ui.warn,
                        lambda: self.cancelled,
                        on_start=on_start,
                        prefetch=self._prefetch(ui),
                    )
                if manifest.server is not None and not self.store.server_granted(manifest):
                    shown = sanitize(
                        manifest.id
                    )  # it may still reach a server elsewhere (an env URL), so go on
                    ui.warn(
                        f"{shown}'s server is not approved, so dock did not start it; "
                        f"to approve it: dock plugin install {shown}"
                    )
                server.ensure(
                    self.store,
                    manifest,
                    ui.warn,
                    lambda: self.cancelled,
                    on_start=on_start,
                    prefetch=self._prefetch(ui),
                )
            except (server.ServerError, MeshError) as e:
                ui.warn(str(e))
                return {"exit_code": 1}
            if proc is None:
                try:
                    proc = self.start(manifest, ui, picked=self.picked)
                except MeshError as e:  # dev.dock.llm itself, with a route that cannot be used, or a refused job
                    ui.warn(str(e))
                    return {"exit_code": 1}
                self.commands[manifest.id] = proc

            self.last_used[proc] = time.monotonic()
            # A process outlives its invokes (the shell reuses it), so what it says goes to the UI of the invoke
            # it is answering. Between invokes it has no UI: whatever it said late (after a cancel) is dropped
            # now, so it can not show up in this run's UI.
            proc.handlers = {}
            while self.hub.pump(0):
                pass
            if self.cancelled:  # a cancel() that came during the drain: stop before the request is sent
                raise Cancelled
            proc.handlers = self._handlers(proc, manifest, ui)
            params = {
                "command": command,
                "args": args,
                "cwd": os.getcwd(),
            }  # what prepare() mounts for fs:write:cwd
            # Checked on every invoke: if the folder is retargeted while a shell runs, the plugin gets a path that
            # is not mounted in its container and fails to read it (nothing leaks).
            if self.picked and "fs:read:in" in manifest.permissions:
                in_dir = isolation.PICKED_DIR
            else:
                in_dir = isolation.in_folder(self.store, manifest, os.getcwd())  # None without fs:read:in
            if in_dir is not None:
                params["in_dir"] = str(in_dir)  # mounted read-only at this path
            if inputs is not None:
                params["inputs"] = inputs
            if self.work_dir is not None:
                params["work"] = str(self.work_dir)  # the flow's work folder, mounted read-write at this path
            invoke_id = proc.send_request("invoke", params)
            self.hub.waiting = True
            try:
                result = proc.wait_for(invoke_id, "invoke", timeout=None)
            except KeyboardInterrupt:
                self._interrupted(ui)
                return {"exit_code": 130}
            finally:
                self.hub.waiting = False
                proc.handlers = {}
                if proc in self.procs:
                    self.last_used[proc] = time.monotonic()
                self._close_broker()  # dev.dock.llm lives as long as the run that called it
            return result if isinstance(result, dict) else {"exit_code": 0}

        except KeyboardInterrupt:  # during startup (initialize)
            ui.warn("interrupted")
            return {"exit_code": 130}
        except PluginError:
            for p in list(self.procs):
                if not p.alive():
                    self.stop_proc(p)
            raise

    def invoke(self, manifest: Manifest, command: str, args: list[str]) -> int:
        ui = self._ui(manifest.id)
        self.begin()
        ui.begin()
        try:
            result = self._invoke(manifest, command, args, ui)
        except PluginError as e:
            if e.code != CANCELLED:
                ui.warn(f"{manifest.id}: {e}")
            return 1
        finally:
            ui.end()  # whatever the plugin left on screen goes to scrollback, on every way out
        return int(result.get("exit_code", 0))

    def invoke_inputs(self, manifest: Manifest, command: str, inputs: dict | None) -> dict:
        """Run a command with ready-made inputs; returns the whole result ({exit_code, outputs?}).

        `inputs` None (a command that declares none): no "inputs" key is sent, as for a one-shot command.
        Raises PluginError when the plugin fails (what the user sees is the caller's to say).
        """
        ui = self._ui(manifest.id)
        ui.begin()
        try:
            return self._invoke(manifest, command, [], ui, inputs)
        finally:
            ui.end()


def run(
    store: Store,
    manifest: Manifest,
    command: str,
    args: list[str],
    ui_factory: Callable[[str], UI],
    verbose: bool = False,
    approver: approve.Approver | None = None,
) -> int:
    session = Session(store, ui_factory, verbose=verbose, approver=approver)
    try:
        return session.invoke(manifest, command, args)
    finally:
        session.close()
