"""A fake container runtime: records each call and answers `ps` from the containers it was asked to run."""

import json
from pathlib import Path

import pytest
from hostkit.host.runtime import Result


class Fake:
    def __init__(self):
        self.calls: list[list[str]] = []
        self.rows: dict[str, dict] = {}
        self.build_result = Result(0, "")
        self.run_status = "Up 1 second"
        self.logs_out = ""
        self.dockerfile = self.ignore = None
        self.images: set[str] = set()
        self.ps_extra = ""  # raw lines appended to the `ps` output
        self.expose = "null"  # the image's Config.ExposedPorts, as JSON
        self.image_user = ""  # the image's Config.User
        self.volumes = "null"  # the image's Config.Volumes, as JSON
        self.image_labels: dict[str, dict[str, str]] = {}
        self.run_result = Result(0, "abc123")

    def add(self, name: str, status: str = "Up 5 minutes", port: int = 8123, folder: str = "/srv/x"):
        self.rows[f"dock-host-{name}"] = {
            "Names": f"dock-host-{name}",
            "Status": status,
            "labels": {
                "dev.dock.host": name,
                "dev.dock.host.folder": folder,
                "dev.dock.host.port": str(port),
                "other": "1",
            },
        }

    @staticmethod
    def ps_line(row: dict) -> str:
        """One line of the `ps --format` the code asks for: each label a JSON key of its own."""
        lab = row["labels"]
        return json.dumps(
            {
                "name": row["Names"],
                "status": row["Status"],
                "host": lab.get("dev.dock.host", ""),
                "port": lab.get("dev.dock.host.port", ""),
                "folder": lab.get("dev.dock.host.folder", ""),
            }
        )

    def verbs(self) -> list[str]:
        return [c[0] for c in self.calls]

    def call(self, verb: str) -> list[str]:
        return next(c for c in self.calls if c[0] == verb)

    def run(self, args):
        self.calls.append(list(args))
        verb = args[0]
        if verb == "build":
            if "-f" in args:
                f = Path(args[args.index("-f") + 1])
                self.dockerfile = f.read_text()
                ign = Path(f"{f}.dockerignore")
                self.ignore = ign.read_text() if ign.exists() else None
            if self.build_result.code == 0:
                tag = args[args.index("-t") + 1]
                self.images.add(tag)
                self.image_labels[tag] = dict(
                    a.split("=", 1) for i, a in enumerate(args) if args[i - 1] == "--label"
                )
            return self.build_result
        if verb == "image":
            return self.image(args)
        if verb == "ps":
            return Result(0, "\n".join(self.ps_line(r) for r in self.rows.values()) + self.ps_extra)
        if verb == "run":
            name = args[args.index("--name") + 1]
            labels = [args[i + 1] for i, a in enumerate(args) if a == "--label"]
            if self.run_result.code != 0:
                return self.run_result
            self.rows[name] = {
                "Names": name,
                "Status": self.run_status,
                "labels": dict(x.split("=", 1) for x in labels),
            }
            return self.run_result
        if verb == "rm":
            for n in args[2:]:
                self.rows.pop(n, None)
            return Result(0, "")
        if verb == "logs":
            lines = self.logs_out.splitlines()
            if "--tail" in args:
                lines = lines[-int(args[args.index("--tail") + 1]) :]
            return Result(0, "\n".join(lines))
        return Result(1, f"unexpected {args}")

    def image(self, args):
        if args[1] == "inspect":
            if args[-1] not in self.images:
                return Result(1, "No such image")
            fmt = args[args.index("--format") + 1] if "--format" in args else ""
            if "Labels" in fmt:
                return Result(0, json.dumps(self.image_labels.get(args[-1])))
            return Result(
                0,
                self.expose
                if "ExposedPorts" in fmt
                else self.image_user
                if "Config.User" in fmt
                else self.volumes
                if "Volumes" in fmt
                else "[{}]",
            )
        if args[1] == "ls":
            repo = args[args.index("--filter") + 1].split("=", 1)[1]
            return Result(0, "\n".join(sorted(t for t in self.images if t.rsplit(":", 1)[0] == repo)))
        if args[1] == "rm":
            self.images.discard(args[-1])
            return Result(0, "")
        return Result(1, f"unexpected {args}")

    def builds(self) -> int:
        return self.verbs().count("build")

    def stream(self, args):
        self.calls.append(list(args))
        return 0


@pytest.fixture
def fake():
    return Fake()


@pytest.fixture
def project(tmp_path):
    """A FastAPI folder with a pyproject."""
    d = tmp_path / "My Api"
    d.mkdir()
    (d / "pyproject.toml").write_text('[project]\nname = "x"\ndependencies = ["fastapi"]\n')
    (d / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")
    return d
