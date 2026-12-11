"""The job ops of the gateway: jcheck, jsubmit, jput, jstart, jlist, jlog, jouts, jget, jcancel, jrm, jretry.

Every op runs after the pin check, only while `dock mesh share jobs` is on (read per request), and is scoped to the
calling peer's fingerprint: a job of another peer is answered "no such job", exactly like a number nobody has.

  jcheck  {needs, bytes, files}  -> {"ok": true, "queued": N, "running": bool} or {"ok": false, "error": ...}
  jsubmit {size}  -> {"ok": true}, then `size` bytes of the JSON job description -> {"ok": true, "n": N}
  jput    {n, index}  -> {"ok": true, "size": S}, then exactly S raw bytes -> {"ok": true} (or the reason)
  jstart  {n}  -> {"ok": true} once every file is in place
  jlist   {}   -> {"ok": true, "size": S}, then S bytes of {"jobs": [...]} (the caller's, newest first)
  jlog    {n, offset} -> {"ok": true, "size": S, "status": ...}, then S raw bytes of the log from offset (<= 1 MiB)
  jouts   {n}  -> {"ok": true, "size": S}, then S bytes of {"files": [{rel, size, sha256}]} (a finished job's outputs)
  jget    {n, index} -> {"ok": true, "size": S}, then exactly S raw bytes of that output file
  jcancel {n}  -> {"ok": true, "status": ...};  jrm {n} -> {"ok": true}
  jretry  {n, fresh?}  -> {"ok": true, "status": "queued", "mode": "resume"|"fresh"|"command"}: a failed or cancelled job
          of the caller is queued again as the same job; `fresh` (a bool, default false) starts a flow over. Nothing
          else of the request is used: the flow run it resumes is the one this machine recorded for the job.

A refusal is always {"ok": false, "error": ...} sent before any payload bytes are read or sent. The job description
and the list travel as a counted body, not in the header: a header is at most MAX_HEADER bytes. Uploads and log reads
take a transfer slot from the same pool as weight transfers (they can answer "busy") and are cut when they stall or
drip below the minimum rate.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import threading
import time
from typing import TYPE_CHECKING

from hostkit.mesh.jobs import LOG_CHUNK, JobRefused, JobStore, LazyJobStore
from hostkit.mesh.share import ShareSettings
from hostkit.mesh.wire import MeshError

if TYPE_CHECKING:
    from hostkit.mesh.gateway import Gateway

OPS = frozenset(
    {"jcheck", "jsubmit", "jput", "jstart", "jlist", "jlog", "jouts", "jget", "jcancel", "jrm", "jretry"}
)
MAX_BODY = 1 << 20  # bytes of a job description
RECV = 1 << 18


def _sharing(store) -> bool:
    try:
        return ShareSettings(store).jobs()
    except MeshError:
        return False


def _number(header: dict) -> int:
    n = header.get("n")
    if type(n) is not int or n <= 0:
        raise JobRefused("bad request")
    return n


async def _reply(writer: asyncio.StreamWriter, obj: dict) -> None:
    from hostkit.mesh.gateway import _write_header

    await _write_header(writer, obj)


async def _receive(gw: Gateway, reader: asyncio.StreamReader, size: int, sink, io: list[int]) -> None:
    """Read exactly `size` bytes, each chunk given to `sink` (a coroutine function). Cut with MeshError when the peer
    stalls (idle limit) or averages under the minimum rate; the connection is then closed by the caller."""
    import time

    started, got = time.monotonic(), 0
    while got < size:
        chunk = await asyncio.wait_for(reader.read(min(RECV, size - got)), gw.idle_seconds)
        if not chunk:
            raise MeshError("closed: the upload ended early")
        got += len(chunk)
        io[0] += len(chunk)
        await sink(chunk)
        if gw._too_slow(got, size, started):
            raise MeshError("closed: too slow")


async def _jcheck(gw, js: JobStore, header, reader, writer, fp, io) -> str:
    queued, running = await asyncio.to_thread(
        js.precheck, fp, header.get("needs"), header.get("bytes"), header.get("files")
    )
    await _reply(writer, {"ok": True, "queued": queued, "running": running})
    return ""


async def _jsubmit(gw, js: JobStore, header, reader, writer, fp, io) -> str:
    size = header.get("size")
    if type(size) is not int or not 0 < size <= MAX_BODY:
        raise JobRefused("bad request")
    await _reply(writer, {"ok": True})
    parts: list[bytes] = []

    async def keep(chunk: bytes) -> None:
        parts.append(chunk)

    await _receive(gw, reader, size, keep, io)
    try:
        req = json.loads(b"".join(parts).decode("utf-8"))
    except UnicodeDecodeError, ValueError, RecursionError:
        raise JobRefused("bad request") from None
    n = await asyncio.to_thread(js.create, fp, req)
    await _reply(writer, {"ok": True, "n": n})
    return ""


async def _jput(gw, js: JobStore, header, reader, writer, fp, io) -> str:
    n = _number(header)
    if not gw._take_slot(fp):
        raise JobRefused("busy")
    try:
        pf = await asyncio.to_thread(js.open_put, n, fp, header.get("index"))
        try:
            await _reply(writer, {"ok": True, "size": pf.size})

            async def write(chunk: bytes) -> None:
                await asyncio.to_thread(pf.write, chunk)

            await _receive(gw, reader, pf.size, write, io)
            await asyncio.to_thread(pf.commit)
        finally:
            # abort() closes and unlinks (blocking calls): off the event loop, and finished even if this is cancelled
            await asyncio.shield(asyncio.to_thread(pf.abort))
    finally:
        gw._free_slot(fp)
    await _reply(writer, {"ok": True})
    return ""


async def _jstart(gw, js: JobStore, header, reader, writer, fp, io) -> str:
    await asyncio.to_thread(js.start, _number(header), fp)
    if gw.job_runner is not None:
        gw.job_runner.wake()
    await _reply(writer, {"ok": True})
    return ""


async def _jlist(gw, js: JobStore, header, reader, writer, fp, io) -> str:
    raw = json.dumps({"jobs": await asyncio.to_thread(js.list, fp)}, separators=(",", ":")).encode("utf-8")
    await _reply(writer, {"ok": True, "size": len(raw)})
    writer.write(raw)
    await asyncio.wait_for(writer.drain(), gw.idle_seconds)
    io[1] += len(raw)
    return ""


def _read_log(path, offset: int) -> bytes:
    """Up to LOG_CHUNK bytes of the log from `offset`; nothing when it is not there or is not a regular file (a
    link planted in its place is not followed)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return b""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return b""
        return os.pread(fd, LOG_CHUNK, offset)
    finally:
        os.close(fd)


async def _jlog(gw, js: JobStore, header, reader, writer, fp, io) -> str:
    n, offset = _number(header), header.get("offset")
    if type(offset) is not int or offset < 0:
        raise JobRefused("bad request")
    path = await asyncio.to_thread(js.log_path, n, fp)
    if not gw._take_slot(fp):
        raise JobRefused("busy")
    try:
        data = await asyncio.to_thread(_read_log, path, offset)
        # the status is read after the bytes: "finished" with nothing more to read really is the end of the log
        rec = await asyncio.to_thread(js.get, n, fp)
        if rec is None:
            raise JobRefused("no such job")
        await _reply(writer, {"ok": True, "size": len(data), "status": rec["status"]})
        writer.write(data)
        await asyncio.wait_for(writer.drain(), gw.idle_seconds)
        io[1] += len(data)
    finally:
        gw._free_slot(fp)
    return ""


async def _jouts(gw, js: JobStore, header, reader, writer, fp, io) -> str:
    n = _number(header)
    rec = await asyncio.to_thread(js.get, n, fp)
    if rec is None:
        raise JobRefused("no such job")
    # a list not worked out yet hashes every output in a worker thread, for minutes: it counts as a transfer
    cold = rec["status"] in ("done", "failed") and rec.get("outs") is None
    if cold and not gw._take_slot(fp):
        raise JobRefused("busy")
    try:
        outs = await asyncio.to_thread(js.outputs, n, fp)
    finally:
        if cold:
            gw._free_slot(fp)
    raw = json.dumps({"files": outs}, separators=(",", ":")).encode("utf-8")
    await _reply(writer, {"ok": True, "size": len(raw)})
    writer.write(raw)
    await asyncio.wait_for(writer.drain(), gw.idle_seconds)
    io[1] += len(raw)
    return ""


class _OutFile:
    """An output file being sent: a read in a worker thread finishes before the descriptor is closed."""

    def __init__(self, fd: int):
        self._fd, self._mu = fd, threading.Lock()

    def read(self, n: int) -> bytes:
        with self._mu:
            return os.read(self._fd, n) if self._fd >= 0 else b""

    def close(self) -> None:
        with self._mu:
            if self._fd >= 0:
                os.close(self._fd)
                self._fd = -1


async def _jget(gw, js: JobStore, header, reader, writer, fp, io) -> str:
    n = _number(header)
    if not gw._take_slot(fp):
        raise JobRefused("busy")
    try:
        fd, size = await asyncio.to_thread(js.open_output, n, fp, header.get("index"))
        source = _OutFile(fd)
        try:
            await _reply(writer, {"ok": True, "size": size})
            started, sent = time.monotonic(), 0
            while sent < size:
                chunk = await asyncio.to_thread(source.read, min(RECV, size - sent))
                if not chunk:
                    return "closed: the file ended early"
                writer.write(chunk)
                await asyncio.wait_for(writer.drain(), gw.idle_seconds)
                sent += len(chunk)
                io[1] += len(chunk)
                if gw._too_slow(sent, size, started):
                    return "closed: too slow"
        finally:
            await asyncio.shield(asyncio.to_thread(source.close))
    finally:
        gw._free_slot(fp)
    return ""


async def _jcancel(gw, js: JobStore, header, reader, writer, fp, io) -> str:
    n = _number(header)
    status = await asyncio.to_thread(js.cancel, n, fp)
    if status == "running" and gw.job_runner is not None:
        gw.job_runner.cancel(n)
    await _reply(writer, {"ok": True, "status": status})
    return ""


async def _jrm(gw, js: JobStore, header, reader, writer, fp, io) -> str:
    await asyncio.to_thread(js.remove, _number(header), fp)
    await _reply(writer, {"ok": True})
    return ""


async def _jretry(gw, js: JobStore, header, reader, writer, fp, io) -> str:
    n, fresh = _number(header), header.get("fresh", False)
    if type(fresh) is not bool:
        raise JobRefused("bad request")
    mode = await asyncio.to_thread(js.retry, n, fp, fresh)
    if gw.job_runner is not None:
        gw.job_runner.wake()
    await _reply(writer, {"ok": True, "status": "queued", "mode": mode})
    return ""


_HANDLERS = {
    "jcheck": _jcheck,
    "jsubmit": _jsubmit,
    "jput": _jput,
    "jstart": _jstart,
    "jlist": _jlist,
    "jlog": _jlog,
    "jouts": _jouts,
    "jget": _jget,
    "jcancel": _jcancel,
    "jrm": _jrm,
    "jretry": _jretry,
}


async def handle(
    gw: Gateway,
    op: str,
    header: dict,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    fp: str,
    io: list[int],
) -> str:
    """Answer one job op from the peer with fingerprint `fp`; returns the log note. `io` is [bytes received, bytes
    sent], kept up to date for the log line even when this is cancelled or fails."""
    js = gw.jobstore
    if gw.store is None or js is None or not await asyncio.to_thread(_sharing, gw.store):
        await _reply(writer, {"ok": False, "error": "not shared"})
        return "not shared"
    if isinstance(js, LazyJobStore):
        try:
            js = await asyncio.to_thread(js.opened)
        except (MeshError, OSError) as e:  # the jobs folder cannot be used: the peer is told "not shared"
            await _reply(writer, {"ok": False, "error": "not shared"})
            return f"not shared: {e}"
    try:
        return await _HANDLERS[op](gw, js, header, reader, writer, fp, io)
    except JobRefused as e:
        await _reply(writer, {"ok": False, "error": str(e)})
        return str(e)
