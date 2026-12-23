"""The machines of the mesh job tests: a sender and hosts that serve jobs on loopback with real TLS (imported by name)."""

from hostkit.mesh.jobs import JobStore, jobs_root

from jobdata import INSTALLED


class Host:
    """A machine that serves jobs on loopback: its store, job store, runner and the sender's view of it as a Peer."""

    def __init__(self, store, ident_, js, runner, live):
        self.store, self.ident, self.js, self.runner, self.live = store, ident_, js, runner, live

    @property
    def fp(self) -> str:
        return self.ident.fingerprint


class Rig:
    """The sender `me` (store, identity) and any number of hosts it is paired with, each a live gateway."""

    def __init__(self, make_machine):
        self.make_machine = make_machine
        self.store, self.me = make_machine("sender")
        self.other_store, self.other = make_machine("other")  # a second paired sender, known to every host
        self.hosts: list[Host] = []

    def host(self, name: str, *, jobs: bool = True, installed=None, spawn=None, **gateway_options) -> Host:
        import os
        from pathlib import Path

        from hostkit.mesh import gateway
        from hostkit.mesh.jobs import JobRunner
        from hostkit.mesh.peers import Peer, Peers
        from hostkit.mesh.share import ShareSettings
        from meshinfo.test_info_op import Live

        store, ident_ = self.make_machine(name)
        for who, ident_of in (("sender", self.me), ("other", self.other)):
            Peers(store).add(
                Peer(
                    name=who,
                    fingerprint=ident_of.fingerprint,
                    address="127.0.0.1",
                    port=0,
                    proto=1,
                    cert_pem=ident_of.cert_pem.decode(),
                )
            )
        have = dict(INSTALLED if installed is None else installed)
        js = JobStore(jobs_root(store), installed=lambda: dict(have))

        def default_spawn(argv, cwd, log, on_start, **_kw):
            on_start(os.getpid(), None)
            (Path(cwd) / "out.wav").write_bytes(b"wav " + name.encode())
            log.write_text("dubbed\n")
            return 0

        runner = JobRunner(js, "/bin/dock", spawn=spawn or default_spawn, poll=0.05)
        runner.start()
        ShareSettings(store).set_jobs(jobs)
        gw = gateway.Gateway(
            ident_,
            Peers(store),
            {},
            port=0,
            bind="127.0.0.1",
            emit=lambda _l: None,
            store=store,
            jobstore=js,
            job_runner=runner,
            **gateway_options,
        )
        live = Live(gw)
        self.pair(name, live.gw.port, ident_)
        host = Host(store, ident_, js, runner, live)
        self.hosts.append(host)
        return host

    def pair(self, name: str, port: int, ident_) -> None:
        from hostkit.mesh.peers import Peer, Peers

        Peers(self.store).add(
            Peer(
                name=name,
                fingerprint=ident_.fingerprint,
                address="127.0.0.1",
                port=port,
                proto=1,
                cert_pem=ident_.cert_pem.decode(),
            )
        )

    def peer(self, name: str):
        from hostkit.mesh.peers import Peers

        return Peers(self.store).get(name)

    def close(self) -> None:
        for h in self.hosts:
            h.runner.stop()
            h.live.stop()


def writing_spawn(files: dict[str, bytes], log: bytes = b"done\n"):
    """A job that writes `files` (relative names, folders made) below its working folder and the log, then succeeds."""

    def spawn(argv, cwd, log_path, on_start, **_kw):
        import os
        from pathlib import Path

        on_start(os.getpid(), None)
        for rel, data in files.items():
            path = Path(cwd) / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        Path(log_path).write_bytes(log)
        return 0

    return spawn


def blocking_spawn(go, lines=("first\n",)):
    """A job that logs `lines`, waits for the event `go`, then logs "last" and succeeds."""

    def spawn(argv, cwd, log, on_start, **_kw):
        import os

        on_start(os.getpid(), None)
        with open(log, "w") as f:
            f.write("".join(lines))
            f.flush()
            go.wait(10)
            f.write("last\n")
        return 0

    return spawn


def speak(monkeypatch, op: str, header: dict, body: bytes = b"") -> None:
    """Make every host answer `op` with `header` and then `body`, whatever was asked (a hostile or broken peer)."""
    from hostkit.mesh import jobops

    async def answer(gw, js, request, reader, writer, fp, io):
        await jobops._reply(writer, header)
        writer.write(body)
        await writer.drain()
        return ""

    monkeypatch.setitem(jobops._HANDLERS, op, answer)


def finished(rig, tmp_path, host, **kw):
    """A job sent from tmp_path/sent/out that has run to done; (id, number, its out folder here)."""
    from hostkit.mesh import jobclient

    from jobdata import make_job, wait_for

    out = tmp_path / "sent" / "out"
    out.mkdir(parents=True, exist_ok=True)
    job_id = jobclient.send(
        rig.store, make_job(tmp_path / "sent", **kw), rig.peer(host.ident.name), out_dir=out
    )
    n = int(job_id.rsplit("-", 1)[1])
    wait_for(lambda: host.js._load(n)["status"] == "done")
    return job_id, n, out
