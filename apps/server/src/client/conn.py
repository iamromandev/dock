"""One client connection: the handshake, then list, run and the changes of the installed plugins."""

from __future__ import annotations

import hmac
import itertools
import json
import logging
import os
import re
import threading
import traceback

from hostkit import manage
from hostkit.inputs import UsageError, check_values
from hostkit.lifecycle import Session
from hostkit.manifest import ManifestError
from hostkit.process import PluginError
from hostkit.ui import UI
from websockets.exceptions import ConnectionClosed

from src.client import changes, listing
from src.client.asks import Asks
from src.client.hide import hide, scrub
from src.client.picked import take
from src.client.remote_ui import RemoteUI
from src.client.results import result_files
from src.client.rowfiles import access
from src.client.uses import Hold, Uses
from src.wire import protocol
from src.wire.protocol import ProtocolError

log = logging.getLogger("dock.server")

HANDSHAKE_TIMEOUT = 10  # seconds a new connection has to send hello
JOIN_TIMEOUT = 10  # seconds a disconnect waits for the run to stop
_LOCAL_ORIGIN = re.compile(r"https?://(127\.0\.0\.1|localhost)(:\d+)?")


def origin_allowed(origin: str | None) -> bool:
    """No Origin header (not a browser), "null", or a page served from this machine; other web pages are refused."""
    return origin is None or origin == "null" or _LOCAL_ORIGIN.fullmatch(origin) is not None


def failure(e: BaseException) -> str:
    """The error's type and stack and those of the errors behind it, without their text: it may name a picked file."""
    error: traceback.TracebackException | None = traceback.TracebackException.from_exception(e)
    parts = []
    while error is not None:
        parts.append(f"{error.exc_type_str}\n{''.join(error.stack.format())}")
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return "caused by ".join(parts).rstrip()


class Connection:
    def __init__(self, ws, cfg, store, slots: threading.BoundedSemaphore, uses: Uses | None = None):
        self.ws = ws
        self.cfg = cfg
        self.store = store
        self.slots = slots
        self.uses = uses or Uses()  # shared by the server's connections
        self.changing = False  # whether a change this client asked for is under way
        self.run_id: str | None = None  # the active run, None when idle
        self.worker: threading.Thread | None = None
        self.session: Session | None = None
        self.asks: Asks | None = None  # the active run's open questions
        self._close_lock = threading.Lock()
        self._closing: dict[Session, threading.Event] = {}  # sessions whose close() has started -> it has ended
        self._ask_ids = itertools.count(1)  # unique per connection, across runs

    def _hide(self, text: str) -> str:
        d = self.cfg.dirs
        folders = [str(p) for p in (self.store.home, d.in_dir, d.out_dir) if p is not None]
        return scrub(text, [*folders, *(os.path.realpath(p) for p in folders)])

    def send(self, msg: dict) -> None:
        try:
            self.ws.send(json.dumps(msg))  # sync send is lock-protected: workers and the reader may both send
        except ConnectionClosed:
            pass

    def handle(self) -> None:
        try:
            if not self._handshake():
                return
            for text in self.ws:
                try:
                    msg = protocol.parse(text)
                    self._dispatch(msg)
                except ProtocolError as e:
                    self.send(protocol.error(e.code, e.message))
                except ConnectionClosed:
                    raise
                except Exception:
                    log.exception("handling a client message failed")
                    self.send(protocol.error("internal", "the server failed to handle this message"))
        except ConnectionClosed:
            pass
        finally:
            self._finish()

    def _finish(self) -> None:
        """The client is gone: cancel the active run, free what it waits on, and stop it, so nothing outlives it."""
        worker, session, asks = self.worker, self.session, self.asks
        if worker is None or session is None:
            return
        if worker.is_alive():
            session.cancel()
        if asks is not None:
            asks.release_all()
        worker.join(JOIN_TIMEOUT)
        if worker.is_alive():
            log.warning("run %s did not stop within %ss of the disconnect; closing its session", self.run_id, JOIN_TIMEOUT)
        self._close_session(session)  # kills the containers of a worker that did not stop in time

    def _close_session(self, session: Session) -> None:
        """Close the session exactly once: the worker (normal end) and the handler (after the join timeout) both
        call this, and a second close() racing a stuck first one must not touch the same containers."""
        with self._close_lock:
            closed = self._closing.get(session)
            if closed is None:
                self._closing[session] = threading.Event()
        if closed is not None:
            closed.wait(JOIN_TIMEOUT)  # the caller may go on to free the plugins: their containers must be gone
            return
        try:
            session.close()
        except Exception as e:
            self._log_failure(session, f"closing the session of run {self.run_id}", e)
        finally:
            self._closing[session].set()

    @staticmethod
    def _log_failure(session: Session, what: str, e: Exception) -> None:
        if session.picked:  # the log never names a picked file
            log.error("%s: %s", what, failure(e))
        else:
            log.exception(what)

    def _reject(self, code: str, message: str) -> bool:
        self.send(protocol.error(code, message))
        self.ws.close()
        return False

    def _handshake(self) -> bool:
        try:
            msg = protocol.parse(self.ws.recv(timeout=HANDSHAKE_TIMEOUT))
        except TimeoutError:
            return self._reject("auth", "no hello within the handshake time")
        except ProtocolError:
            msg = {}
        if msg.get("type") != "hello":
            return self._reject("auth", "the first message must be hello")
        token = msg.get("token")
        if not isinstance(token, str) or not hmac.compare_digest(token.encode(), self.cfg.token.encode()):
            log.info("connection rejected: bad token")
            return self._reject("auth", "wrong or missing token")
        version = msg.get("version")
        if type(version) is not int or version not in protocol.VERSIONS:
            return self._reject("version", f"unsupported version; supported: {protocol.VERSIONS}")
        self.send(protocol.welcome(self.cfg.pick_files, self.cfg.allow_install))
        return True

    def _dispatch(self, msg: dict) -> None:
        kind = msg["type"]
        if kind == "list":
            self._list(msg)
        elif kind == "run":
            self._run(msg)
        elif kind == "answer":
            self._answer(msg)
        elif kind == "cancel":
            self._cancel(msg)
        elif kind in changes.KINDS:
            self._change(msg)
        else:
            raise ProtocolError("bad_message", f"unexpected message type {kind!r}")

    def _answer(self, msg: dict) -> None:
        result = msg.get("result")
        if not isinstance(result, dict):
            raise ProtocolError("bad_message", "answer needs an object result")
        asks = self.asks
        if asks is None or not asks.answer(msg.get("ask"), result):
            log.warning("ignored an answer for unknown or finished ask %r", msg.get("ask"))

    def _cancel(self, msg: dict) -> None:
        run = msg.get("run")
        session, asks = self.session, self.asks
        if run is None or run != self.run_id or session is None:
            return  # idle, or another run: nothing to cancel
        session.cancel()
        if asks is not None:
            asks.release_all()

    def _list(self, msg: dict) -> None:
        try:
            self._send_list(msg)
        except Exception:
            log.exception("making the list of plugins failed")
            req = msg.get("id")  # named, or the client waits for this list for ever
            self.send(protocol.error("internal", "the server failed to list the plugins", id=req if isinstance(req, str) else None))

    def _send_list(self, msg: dict) -> None:
        def left_out(pid: str, e: ManifestError) -> None:
            log.warning("plugin %s is left out of the list: %s", pid, e)

        shelf = None
        if msg.get("catalog") is True:  # only the JSON true: the catalog is read on request
            shelf = manage.shelf(self.store, lambda text: log.warning("%s", text))
        items = listing.installed(self.store, left_out, shelf)
        offered = listing.available(shelf.missing) if shelf else None
        # also those that do not load and so may be missing from `items`
        ids = list(self.store.index()) if shelf else None
        self.send(protocol.plugins(msg.get("id"), items, offered, ids))

    def _change(self, msg: dict) -> None:
        """Install, update, approve or remove on a thread of its own: the run of this connection goes on meanwhile."""
        req = msg.get("id")
        if not self.cfg.allow_install:  # before anything is read or checked: the answer tells nothing else
            self.send(protocol.error("not_allowed", changes.OFF, id=req if isinstance(req, str) else None))
            return
        if not isinstance(req, str):
            raise ProtocolError("bad_message", f"{msg['type']} needs a string id")
        try:
            changes.check(msg)
        except ProtocolError as e:
            self.send(protocol.error(e.code, e.message, id=req))
            return
        if self.changing:
            self.send(protocol.error("busy", "this connection already has a change under way", id=req))
            return
        hold = None
        if msg["type"] != "approve":  # an approval replaces no file, so a run may go on beside it
            hold = self.uses.change(msg["plugin"])
            if isinstance(hold, str):
                text = f"{hold} is used by a run or being changed; try again when that has ended"
                self.send(protocol.error("in_use", text, id=req))
                return
        self.changing = True
        try:
            # not a daemon: neither a disconnect nor the end of the server leaves a change half done
            threading.Thread(target=self._carry_out, args=(msg, hold), name=f"change {req}", daemon=False).start()
        except Exception:
            self._changed(hold)
            log.exception("a change could not be started")
            self.send(protocol.error("internal", changes.FAILED, id=req))

    def _carry_out(self, msg: dict, hold: Hold | None) -> None:
        reply = protocol.error("internal", changes.FAILED, id=msg["id"])
        try:
            reply = changes.carry_out(msg, self.cfg, self.store)
        finally:
            self._changed(hold)  # before the answer, so that the client's next request works
            self.send(reply)

    def _changed(self, hold: Hold | None) -> None:
        if hold is not None:
            hold.release()
        self.changing = False

    def _run(self, msg: dict) -> None:
        req = msg.get("id")
        plugin, command, inputs = msg.get("plugin"), msg.get("command"), msg.get("inputs")
        if not isinstance(plugin, str) or not isinstance(command, str) or not isinstance(req, str):
            raise ProtocolError("bad_message", "run needs string id, plugin and command")
        if inputs is not None and not isinstance(inputs, dict):
            self.send(protocol.error("bad_inputs", "inputs must be an object", id=req))
            return
        if self.run_id is not None:
            self.send(protocol.error("busy", "this connection already has an active run", id=req))
            return
        # before the plugin is read, so that no change can come between that and the run
        hold = self.uses.run([plugin])
        if isinstance(hold, str):
            self.send(protocol.error("in_use", self._being_changed(hold), id=req))
            return
        started = False
        try:
            started = self._start(req, msg, hold)
        finally:
            if not started:
                hold.release()

    @staticmethod
    def _being_changed(plugin: str) -> str:
        return f"{plugin} is being changed; try again when that has ended"

    def _start(self, req: str, msg: dict, hold: Hold) -> bool:
        """Start the run; False when it is refused. From then on its worker releases `hold`."""
        plugin, command, inputs = msg["plugin"], msg["command"], msg.get("inputs")
        try:
            manifest, name = self.store.resolve(f"{plugin}:{command}")
        except ManifestError as e:
            self.send(protocol.error("unknown_plugin", hide(str(e), self.cfg, self.store), id=req))
            return False
        cmd = manifest.command(name)
        if cmd is None:
            self.send(protocol.error("unknown_plugin", f"{plugin} has no command '{command}'", id=req))
            return False
        try:
            names, picked = take(msg.get("picked"), cmd, inputs, self.cfg.pick_files, self.store)
            checked = self._check_inputs(cmd, {**(inputs or {}), **names} if names else inputs)
        except UsageError as e:
            self.send(protocol.error("bad_inputs", str(e), id=req))
            return False
        changing = hold.add(manage.needs(manifest))
        if changing is not None:
            self.send(protocol.error("in_use", self._being_changed(changing), id=req))
            return False
        if not self.slots.acquire(blocking=False):
            self.send(protocol.error("capacity", "the server is already running its maximum number of runs", id=req))
            return False
        try:
            # begin() on this thread, before the worker exists: a cancel from a disconnect can never be dropped as stale
            asks = Asks(self._ask_ids)
            granted = access(manifest, picked, self.cfg.dirs)  # once, before the plugin can change a folder

            def ui(plugin_id: str) -> RemoteUI:
                return RemoteUI(self.send, req, asks, **granted(plugin_id))

            session = Session(self.store, ui, picked=picked, building=self._building)
            session.begin()
            self.session, self.asks = session, asks
            self.run_id = req
            self.worker = threading.Thread(target=self._work, args=(req, session, manifest, name, checked, hold), daemon=True)
            self.worker.start()
            return True
        except BaseException:
            self.run_id = None
            self.slots.release()
            raise

    @staticmethod
    def _building(ui: UI, plugin: str) -> None:
        ui.warn(f"Preparing {plugin}: its image is built once, which can take minutes.")

    @staticmethod
    def _check_inputs(cmd, inputs: dict | None) -> dict | None:
        """The inputs to send: typed with defaults filled when declared; None when the command declares none."""
        if cmd.inputs is None:  # undeclared: the plugin takes what it is given
            return inputs
        checked = check_values(cmd.inputs, inputs or {})
        return checked if cmd.inputs else None

    def _work(self, run_id: str, session: Session, manifest, command: str, inputs: dict | None, hold: Hold) -> None:
        """One run in its own Session. Always ends with exactly one `done`."""
        code, error = 0, None
        files, more = [], False
        try:
            result = session.invoke_inputs(manifest, command, inputs)
            code = int(result.get("exit_code", 0))
            if code == 0:
                files, more = self._results(session, run_id, result.get("outputs"))
        except PluginError as e:
            log.info("run %s failed: %s", run_id, type(e).__name__ if session.picked else e)
            code, error = 1, self._hide(str(e))
        except ManifestError as e:  # a failed build, no container runtime, a folder that is not mounted
            log.info("run %s failed: %s", run_id, type(e).__name__ if session.picked else e)
            code, error = 1, hide(str(e), self.cfg, self.store)
        except Exception as e:  # a host failure must still end the run for the client
            self._log_failure(session, f"run {run_id} failed", e)
            code, error = 1, f"internal error: {type(e).__name__}"
        finally:
            self._close_session(session)
            self.run_id = None
            self.slots.release()
            hold.release()  # its containers are gone; before `done`, so that the client's next request works
        self.send(protocol.done(run_id, code, error, files, more))

    def _results(self, session: Session, run_id: str, outputs: object) -> tuple[list[dict], bool]:
        """The run's result files; a failure to list them must not turn a good run into a failed one."""
        try:
            return result_files(outputs, self.cfg.dirs.out_dir)
        except Exception as e:
            self._log_failure(session, f"listing the result files of run {run_id} failed", e)
            return [], False
