"""Hosted apps in a real container runtime. Skipped unless the runtime is reachable and python:3.15.2-slim is present
(the uv image and the apps' dependencies are pulled while building)."""

import os
import socket
import time
import urllib.request

import dockenv
import pytest
from hostkit.host import apps, build
from hostkit.host.errors import HostError
from hostkit.host.runtime import SubprocessRunner


def _ready() -> bool:
    rt = dockenv.runtime()
    if rt is None or not dockenv._reaches_daemon(rt):
        return False
    return dockenv.run_runtime("image", "inspect", build.BASE, rt=rt).returncode == 0


pytestmark = pytest.mark.skipif(not _ready(), reason=f"needs a reachable container runtime with {build.BASE}")


def _sweep() -> None:
    """Remove every container, image and volume the tests of this file made (their names start with dt-)."""
    r = dockenv.run_runtime("ps", "-a", "--filter", "name=dock-host-dt-", "--format", "{{.Names}}")
    for c in r.stdout.split():
        vols = dockenv.run_runtime(
            "inspect", "--format", "{{range .Mounts}}{{.Name}} {{end}}", c
        ).stdout.split()
        dockenv.run_runtime("rm", "-fv", c)
        for v in vols:
            dockenv.run_runtime("volume", "rm", "-f", v)
    r = dockenv.run_runtime(
        "image", "ls", "--filter", "reference=dock-host/dt-*", "--format", "{{.Repository}}:{{.Tag}}"
    )
    for tag in r.stdout.split():
        dockenv.run_runtime("image", "rm", "-f", tag)


@pytest.fixture(scope="session", autouse=True)
def sweep():
    _sweep()
    yield
    _sweep()


def drop_images(name: str) -> None:
    """Remove every image of the app, whatever its tag."""
    r = dockenv.run_runtime(
        "image",
        "ls",
        "--filter",
        f"reference={build.repository(name)}",
        "--format",
        "{{.Repository}}:{{.Tag}}",
    )
    for tag in r.stdout.split():
        dockenv.run_runtime("image", "rm", "-f", tag)


def get(url: str) -> str:
    with urllib.request.urlopen(url, timeout=10) as r:
        return r.read().decode()


@pytest.fixture(scope="module")
def runner():
    return SubprocessRunner(lambda: dockenv.require_runtime())


def host(runner, tmp_path_factory, name, files):
    folder = tmp_path_factory.mktemp(name)
    for rel, text in files.items():
        (folder / rel).write_text(text)
    return apps.start(runner, name, folder, wait=30)[1]


@pytest.fixture(scope="module")
def fastapi_app(request, runner, tmp_path_factory):
    name = f"dt-fastapi-{os.getpid()}"
    files = {
        "pyproject.toml": '[project]\nname = "t"\nversion = "0"\nrequires-python = ">=3.12"\ndependencies = ["fastapi"]\n',
        "main.py": "from fastapi import FastAPI\napp = FastAPI()\n\n@app.get('/')\ndef root():\n    return {'hello': 'dock'}\n",
    }
    request.addfinalizer(lambda: (dockenv.run_runtime("rm", "-fv", f"dock-host-{name}"), drop_images(name)))
    url = host(runner, tmp_path_factory, name, files)
    return name, url


@pytest.fixture(scope="module")
def flask_app(request, runner, tmp_path_factory):
    name = f"dt-flask-{os.getpid()}"
    files = {
        "requirements.txt": "flask\n",
        "app.py": "from flask import Flask\napp = Flask(__name__)\n\n@app.get('/')\ndef root():\n    return 'hello flask'\n",
    }
    request.addfinalizer(lambda: (dockenv.run_runtime("rm", "-fv", f"dock-host-{name}"), drop_images(name)))
    url = host(runner, tmp_path_factory, name, files)
    return name, url


def test_a_fastapi_app_with_a_pyproject_answers_on_loopback(fastapi_app):
    # bug: wrong uv install, wrong bind address inside the container, or the port not published
    assert "dock" in get(fastapi_app[1] + "/")


def test_a_flask_app_with_requirements_answers(flask_app):
    # bug: gunicorn is not installed or Flask is run by uvicorn
    assert "hello flask" in get(flask_app[1] + "/")


def test_the_sandbox_is_not_root_cannot_write_the_app_and_is_published_on_loopback_only(fastapi_app):
    # bug: the container runs as root, /app is writable, or the port is open to the network
    name, url = fastapi_app
    c = f"dock-host-{name}"
    assert dockenv.run_runtime("exec", c, "id", "-u").stdout.strip() == "10001"
    assert dockenv.run_runtime("exec", c, "sh", "-c", "touch /app/x").returncode != 0
    port = dockenv.run_runtime("port", c, "8000").stdout
    assert port.strip() and all(line.startswith("127.0.0.1:") for line in port.split("\n") if line.strip())


def test_list_logs_and_stop(runner, flask_app, capfd):
    # bug: a running app is not listed, logs are empty, stop leaves the container
    name, url = flask_app
    row = next(a for a in apps.list_apps(runner) if a.name == name)
    assert (row.status, row.port) == ("running", int(url.rsplit(":", 1)[1]))
    assert apps.logs(runner, name, tail=20) == 0
    out = capfd.readouterr()
    assert "Listening at" in out.out + out.err
    assert apps.stop(runner, name) == [name]
    assert not dockenv.container_exists(f"dock-host-{name}")
    with pytest.raises(HostError):
        apps.stop(runner, name)


def test_a_folder_dockerfile_is_built_and_answers_on_its_exposed_port_published_to_the_chosen_one(
    runner, tmp_path
):
    # bug: the folder's Dockerfile is replaced, the port 5000 is not mapped to --port, or USER nobody is overridden
    name = f"dt-df-{os.getpid()}"
    (tmp_path / "Dockerfile").write_text(
        "FROM python:3.15.2-slim\nUSER nobody\nEXPOSE 5000\n"
        'CMD ["python", "-m", "http.server", "5000", "--bind", "0.0.0.0", "--directory", "/tmp"]\n'
    )
    try:
        said = []
        _, url = apps.start(runner, name, tmp_path, port=9001, wait=30, say=said.append)
        assert url == "http://127.0.0.1:9001" and "Directory listing" in get("http://127.0.0.1:9001/")
        assert dockenv.run_runtime("exec", f"dock-host-{name}", "id", "-un").stdout.strip() == "nobody"
        assert any("5000" in x for x in said)
    finally:
        dockenv.run_runtime("rm", "-fv", f"dock-host-{name}")
        drop_images(name)


def test_the_second_start_uses_the_cached_image_and_rebuild_builds_again(runner, tmp_path):
    # bug: every start pays for a build, or --rebuild is ignored
    name = f"dt-cache-{os.getpid()}"
    (tmp_path / "Dockerfile").write_text(
        'FROM python:3.15.2-slim\nCMD ["python", "-m", "http.server", "8000"]\n'
    )
    try:
        first, second, third = [], [], []
        apps.start(runner, name, tmp_path, wait=30, say=first.append)
        t0 = time.monotonic()
        apps.start(runner, name, tmp_path, wait=30, replace=True, say=second.append)
        elapsed = time.monotonic() - t0
        print(f"cached start to running: {elapsed:.2f}s")
        assert elapsed < 30  # only a sanity bound: a cached start skips the build, but a busy machine is slow
        assert "using cached image; --rebuild forces a build" in second
        assert "using cached image; --rebuild forces a build" not in first
        apps.start(runner, name, tmp_path, wait=30, replace=True, rebuild=True, say=third.append)
        assert "using cached image; --rebuild forces a build" not in third
    finally:
        dockenv.run_runtime("rm", "-fv", f"dock-host-{name}")
        drop_images(name)


SERVER = 'FROM python:3.15.2-slim\nCMD ["python", "-m", "http.server", "8000", "--directory", "/tmp"]\n'


def test_the_same_name_twice_fails_replace_works_and_a_busy_port_is_named(runner, tmp_path):
    # bug: a duplicate silently replaces or crashes in docker, --replace leaves the old one, a busy port is not named
    name = f"dt-twice-{os.getpid()}"
    (tmp_path / "Dockerfile").write_text(SERVER)
    try:
        apps.start(runner, name, tmp_path, wait=30)
        with pytest.raises(HostError, match="already running"):
            apps.start(runner, name, tmp_path, wait=30)
        _, url = apps.start(runner, name, tmp_path, wait=30, replace=True)
        assert "Directory listing" in get(url)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            busy = s.getsockname()[1]
            with pytest.raises(HostError, match=str(busy)):
                apps.start(runner, name, tmp_path, port=busy, replace=True, wait=30)
    finally:
        dockenv.run_runtime("rm", "-fv", f"dock-host-{name}")
        drop_images(name)


def test_env_given_reaches_the_app_and_the_host_environment_does_not(runner, tmp_path, monkeypatch):
    # bug: --env is dropped, or the host's environment leaks into the container
    name = f"dt-env-{os.getpid()}"
    monkeypatch.setenv("DOCK_HOST_TEST_SECRET", "hunter2")
    (tmp_path / "Dockerfile").write_text(SERVER)
    try:
        apps.start(runner, name, tmp_path, env={"FOO": "bar"}, wait=30)
        env = dockenv.run_runtime("exec", f"dock-host-{name}", "env").stdout
        assert "FOO=bar" in env.splitlines()
        assert "DOCK_HOST_TEST_SECRET" not in env and "hunter2" not in env
    finally:
        dockenv.run_runtime("rm", "-fv", f"dock-host-{name}")
        drop_images(name)


def test_a_crashed_app_is_listed_as_exited_n_and_is_not_restarted(runner, tmp_path):
    # bug: a crash shows as running, or a restart policy brings it back
    name = f"dt-crash-{os.getpid()}"
    (tmp_path / "Dockerfile").write_text(
        'FROM python:3.15.2-slim\nCMD ["python", "-c", "import time; time.sleep(3); raise SystemExit(3)"]\n'
    )
    try:
        apps.start(runner, name, tmp_path, wait=1)
        deadline = time.monotonic() + 20
        status = ""
        while status != "exited 3" and time.monotonic() < deadline:
            time.sleep(0.5)
            status = next(a.status for a in apps.list_apps(runner) if a.name == name)
        assert status == "exited 3"
        time.sleep(3)
        assert next(a.status for a in apps.list_apps(runner) if a.name == name) == "exited 3"
    finally:
        dockenv.run_runtime("rm", "-fv", f"dock-host-{name}")
        drop_images(name)


def test_a_declined_replace_keeps_the_old_app_and_a_root_dockerfile_is_refused_unless_allowed(
    runner, tmp_path
):
    # bug: --replace kills the running app before consent; USER root runs silently; VOLUME is left behind on stop
    name = f"dt-order-{os.getpid()}"
    (tmp_path / "Dockerfile").write_text(SERVER)
    try:
        _, url = apps.start(runner, name, tmp_path, wait=30)

        def decline(folder):
            raise HostError("declined")

        (tmp_path / "Dockerfile").write_text(SERVER.replace("FROM", "# v2\nFROM"))
        with pytest.raises(HostError, match="declined"):
            apps.start(runner, name, tmp_path, wait=30, replace=True, confirm=decline)
        assert "Directory listing" in get(url)
        (tmp_path / "Dockerfile").write_text(
            SERVER.replace("FROM python:3.15.2-slim", "FROM python:3.15.2-slim\nUSER root\nVOLUME /data")
        )
        with pytest.raises(HostError, match="--allow-root"):
            apps.start(runner, name, tmp_path, wait=30, replace=True)
        assert "Directory listing" in get(url)
        said = []
        apps.start(runner, name, tmp_path, wait=30, replace=True, allow_root=True, say=said.append)
        assert dockenv.run_runtime("exec", f"dock-host-{name}", "id", "-u").stdout.strip() == "0"
        assert any("/data" in x for x in said)
        volumes = dockenv.run_runtime(
            "inspect", "--format", "{{range .Mounts}}{{.Name}} {{end}}", f"dock-host-{name}"
        ).stdout.split()
        apps.stop(runner, name)
        assert all(dockenv.run_runtime("volume", "inspect", v).returncode != 0 for v in volumes) and volumes
    finally:
        dockenv.run_runtime("rm", "-fv", f"dock-host-{name}")
        drop_images(name)
