"""Starting, listing, logging and stopping hosted apps, against a fake runtime that records its argv."""

import re
import socket

import pytest
from hostkit.host import apps
from hostkit.host.errors import HostError
from hostkit.host.runtime import Result

NOW = {"probe": lambda port: True, "sleep": lambda s: None}


def start(fake, folder, **kw):
    return apps.start(fake, kw.pop("name", None), folder, **{**NOW, **kw})


def test_start_runs_a_hardened_detached_container_published_on_loopback_only(fake, project):
    # bug: published on 0.0.0.0, a capability or writable fs left in, a restart policy, or host env leaking in
    name, url = start(fake, project, port=18123, env={"A": "1", "B": "x y"})
    assert (name, url) == ("my-api", "http://127.0.0.1:18123")
    run = fake.call("run")
    pairs = list(zip(run, run[1:]))
    for pair in (
        ("-p", "127.0.0.1:18123:8000"),
        ("--user", "10001:10001"),
        ("--cap-drop", "ALL"),
        ("--security-opt", "no-new-privileges"),
        ("--tmpfs", "/tmp"),
        ("--name", "dock-host-my-api"),
        ("--label", "dev.dock.host=my-api"),
        ("--label", "dev.dock.host.port=18123"),
        ("--label", f"dev.dock.host.folder={project.resolve()}"),
    ):
        assert pair in pairs
    assert "--read-only" in run and run[1] == "-d" and re.fullmatch(r"dock-host/my-api:[0-9a-f]{12}", run[-1])
    assert not any("restart" in a for a in run)
    assert [b for a, b in pairs if a == "-e"] == ["A=1", "B=x y"]
    assert [v for v in fake.verbs() if v != "image"] == ["ps", "build", "run", "ps"]
    assert ("--label", f"dev.dock.host.folder={project.resolve()}") in list(
        zip(fake.call("build"), fake.call("build")[1:])
    )


def test_start_without_env_passes_no_env_at_all(fake, project):
    # bug: a default env (HOME, PATH, the host's) is added
    start(fake, project, port=18124)
    assert "-e" not in fake.call("run")


def test_a_running_app_of_that_name_is_refused_unless_replace_removes_it(fake, project):
    # bug: a second start silently replaces (or duplicates) a running app
    fake.add("my-api")
    with pytest.raises(HostError, match="already running"):
        start(fake, project, port=18125)
    assert fake.verbs() == ["ps"]
    start(fake, project, port=18125, replace=True)
    assert fake.verbs().index("build") < fake.verbs().index("rm") < fake.verbs().index("run")
    assert fake.call("rm") == ["rm", "-fv", "dock-host-my-api"]


def test_an_exited_container_of_that_name_is_removed_before_the_new_one_starts(fake, project):
    # bug: docker run fails with "name already in use" after a crash
    fake.add("my-api", status="Exited (1) 2 minutes ago")
    start(fake, project, port=18126)
    assert fake.verbs().index("rm") < fake.verbs().index("run")


def test_a_busy_port_is_refused_by_number_before_anything_is_built(fake, project):
    # bug: the build runs for minutes and then docker fails to publish
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        busy = s.getsockname()[1]
        with pytest.raises(HostError, match=str(busy)):
            start(fake, project, port=busy)
    assert "build" not in fake.verbs()


def test_a_bad_folder_fails_before_the_runtime_is_called(fake, tmp_path):
    # bug: Docker is needed (and asked) just to say a folder does not exist
    with pytest.raises(HostError, match="not a folder"):
        start(fake, tmp_path / "nope")
    assert fake.calls == []


def test_an_app_that_exits_at_startup_fails_with_its_last_20_log_lines_and_is_removed(fake, project):
    # bug: start reports success for an app that crashed; the user sees no reason
    fake.run_status = "Exited (1) 1 second ago"
    fake.logs_out = "\n".join(f"log {i}" for i in range(50))
    with pytest.raises(HostError) as e:
        start(fake, project, port=18127)
    assert "log 49" in str(e.value) and "log 30" in str(e.value) and "log 29" not in str(e.value)
    assert ["logs", "--tail", "20", "dock-host-my-api"] in fake.calls
    assert "dock-host-my-api" not in fake.rows


def test_list_parses_name_port_status_and_folder_even_when_the_folder_looks_like_labels(fake):
    # bug: an exited app shows as running, or a folder holding ",dev.dock.host=x" forges another label
    fake.add("a", port=8001, folder="/srv/a")
    fake.add(
        "b",
        status="Exited (3) 4 minutes ago",
        port=8002,
        folder="/srv/b,dev.dock.host=x,dev.dock.host.port=1",
    )
    got = [(a.name, a.port, a.status, a.folder) for a in apps.list_apps(fake)]
    assert got == [
        ("a", 8001, "running", "/srv/a"),
        ("b", 8002, "exited 3", "/srv/b,dev.dock.host=x,dev.dock.host.port=1"),
    ]
    assert fake.call("ps")[:4] == ["ps", "-a", "--filter", "label=dev.dock.host"]


def test_list_skips_malformed_and_foreign_lines(fake):
    # bug: one garbage line from the runtime (a warning, a truncated row) crashes list, stop and start
    fake.add("a")
    fake.ps_extra = '\n{"name": \n[1, 2]\n{"name": "z", "host": "", "status": "Up"}\nnot json\n"str"'
    assert [a.name for a in apps.list_apps(fake)] == ["a"]


def test_logs_passes_through_and_an_unknown_name_is_an_error(fake):
    # bug: logs of a container that is not a hosted app (or none) are fetched
    fake.add("a")
    assert apps.logs(fake, "a", follow=True, tail=5) == 0
    assert fake.calls[-1] == ["logs", "-f", "--tail", "5", "dock-host-a"]
    with pytest.raises(HostError, match="no app called 'zzz'"):
        apps.logs(fake, "zzz")


def test_stop_removes_one_or_all_and_an_unknown_name_is_an_error(fake):
    # bug: stop of an unknown name looks like success; --all removes other containers
    fake.add("a")
    fake.add("b")
    with pytest.raises(HostError, match="no app called 'zzz'"):
        apps.stop(fake, "zzz")
    assert apps.stop(fake, "a") == ["a"] and set(fake.rows) == {"dock-host-b"}
    assert apps.stop(fake, all_apps=True) == ["b"] and fake.rows == {}
    assert fake.calls[-1] == ["rm", "-fv", "dock-host-b"]


def dockerfile_folder(tmp_path, text="FROM scratch\nEXPOSE 5000\n"):
    d = tmp_path / "df"
    d.mkdir()
    (d / "Dockerfile").write_text(text)
    return d


def test_a_folder_dockerfile_is_built_as_is_and_run_on_its_exposed_port_without_a_user_override(
    fake, tmp_path
):
    # bug: the folder's Dockerfile is replaced by a generated one, USER is overridden, or port 8000 is published
    fake.expose, fake.image_user = '{"5000/tcp":{}}', "nobody"
    said = []
    start(fake, dockerfile_folder(tmp_path), port=18130, say=said.append)
    assert fake.call("build")[0] == "build" and "-f" not in fake.call("build") and fake.dockerfile is None
    run = fake.call("run")
    assert ("-p", "127.0.0.1:18130:5000") in list(zip(run, run[1:]))
    assert (
        "--user" not in run
        and "--cap-drop" in run
        and "--read-only" in run
        and run[-1].startswith("dock-host/df:")
    )
    assert any("5000" in x for x in said) and not any("10001" in x for x in said)


@pytest.mark.parametrize(
    ("expose", "port"), [("null", 8000), ('{"9000/tcp":{},"7000/tcp":{},"53/udp":{}}', 7000)]
)
def test_the_container_port_is_the_lowest_tcp_exposed_port_else_8000_and_a_missing_user_gets_10001_with_a_warning(
    fake, tmp_path, expose, port
):
    # bug: a udp port or the first listed one is published; no EXPOSE crashes; the choice is not said; root is kept
    fake.expose = expose
    said = []
    start(fake, dockerfile_folder(tmp_path), port=18131, say=said.append)
    run = fake.call("run")
    assert ("-p", f"127.0.0.1:18131:{port}") in list(zip(run, run[1:])) and ("--user", "10001:10001") in list(
        zip(run, run[1:])
    )
    assert any(str(port) in x for x in said) and any("10001" in x and "might not" in x for x in said)


def test_with_a_folder_dockerfile_cmd_overrides_the_command_and_app_is_refused(fake, tmp_path):
    # bug: --cmd is dropped, or --app is silently ignored
    folder = dockerfile_folder(tmp_path)
    start(fake, folder, port=18132, cmd="python x.py")
    assert fake.call("run")[-3:] == ["sh", "-c", "python x.py"]
    with pytest.raises(HostError, match="--app"):
        start(fake, folder, port=18132, app="main:app")


def test_a_cached_image_skips_the_build_with_a_note_and_rebuild_forces_it(fake, project):
    # bug: every start rebuilds (slow), or --rebuild does nothing, or a cached start does not warn about stale code
    start(fake, project, port=18133)
    said = []
    start(fake, project, port=18133, replace=True, say=said.append)
    assert fake.builds() == 1 and "using cached image; --rebuild forces a build" in said
    start(fake, project, port=18133, replace=True, rebuild=True)
    assert fake.builds() == 2


def test_older_tags_of_the_app_are_removed_after_a_new_build_but_other_apps_images_stay(fake, project):
    # bug: stale images pile up, or another app's (or the new) image is removed
    fake.images |= {"dock-host/my-api:old1", "dock-host/my-api:old2", "dock-host/other:abc"}
    start(fake, project, port=18134)
    new = next(t for t in fake.images if t.startswith("dock-host/my-api:"))
    assert fake.images == {new, "dock-host/other:abc"}


def test_a_failed_build_keeps_the_older_tags(fake, project):
    # bug: the working image is removed before the new one exists
    fake.images.add("dock-host/my-api:old1")
    fake.build_result = Result(1, "boom")
    with pytest.raises(HostError, match="boom"):
        start(fake, project, port=18135)
    assert fake.images == {"dock-host/my-api:old1"}


def declined(folder):
    raise HostError("declined")


def test_declined_consent_or_a_failed_build_leaves_the_old_app_running_and_a_stopped_one_in_place(
    fake, project
):
    # bug: --replace (or a stopped app of that name) is removed before consent and build, so a refusal kills the app
    fake.add("my-api")
    with pytest.raises(HostError, match="declined"):
        start(fake, project, port=18150, replace=True, confirm=declined)
    fake.build_result = Result(1, "boom")
    with pytest.raises(HostError, match="boom"):
        start(fake, project, port=18150, replace=True)
    assert "dock-host-my-api" in fake.rows and "rm" not in fake.verbs()
    fake.rows.clear()
    fake.add("my-api", status="Exited (1) 2 minutes ago")
    with pytest.raises(HostError, match="boom"):
        start(fake, project, port=18150)
    assert "dock-host-my-api" in fake.rows and "rm" not in fake.verbs()


def test_replace_may_reuse_the_port_of_the_app_it_replaces(fake, project):
    # bug: the replaced app's own port counts as busy, so --replace on the same port can never work
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        mine = s.getsockname()[1]
        fake.add("my-api", port=mine)
        s.listen()
        start(fake, project, port=mine, replace=True)
    assert fake.verbs().index("build") < fake.verbs().index("rm") < fake.verbs().index("run")


def test_two_folders_with_one_name_and_one_set_of_dependencies_do_not_share_an_image_and_each_asks_consent(
    fake, tmp_path
):
    # bug: ~/b/api runs the image built from ~/a/api and its consent is skipped
    asked, tags = [], []
    for d in "ab":
        folder = tmp_path / d / "api"
        folder.mkdir(parents=True)
        (folder / "requirements.txt").write_text("")
        (folder / "main.py").write_text(f"print({d!r})\n")
        start(fake, folder, port=18151, cmd="python main.py", replace=True, confirm=asked.append)
        tags.append(
            next(
                t
                for t in fake.images
                if fake.image_labels[t]["dev.dock.host.folder"] == str(folder.resolve())
            )
        )
    assert fake.builds() == 2 and len(asked) == 2 and tags[0] != tags[1]


def test_a_cached_image_built_for_another_folder_is_rebuilt(fake, project):
    # bug: the folder label of a cached image is not checked
    start(fake, project, port=18152)
    tag = next(iter(fake.images))
    fake.image_labels[tag] = {"dev.dock.host.folder": "/somewhere/else"}
    start(fake, project, port=18152, replace=True)
    assert fake.builds() == 2


def test_a_code_change_rebuilds_without_rebuild(fake, project):
    # bug: edited code runs from the stale cached image
    start(fake, project, port=18153)
    (project / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI(title='v2')\n")
    start(fake, project, port=18153, replace=True)
    assert fake.builds() == 2


@pytest.mark.parametrize(
    ("user", "refused"),
    [
        ("root", True),
        ("0", True),
        ("0:0", True),
        ("root:staff", True),
        ("0:1000", True),
        (":1000", True),
        ("nobody", False),
        ("1000:1000", False),
        ("app", False),
    ],
)
def test_a_folder_dockerfile_that_keeps_root_is_refused_unless_allow_root_and_then_warns(
    fake, tmp_path, user, refused
):
    # bug: USER root / 0 / root:grp / 0:gid is run as root with no refusal and no warning
    fake.image_user = user
    folder = dockerfile_folder(tmp_path)
    if refused:
        with pytest.raises(HostError, match="--allow-root"):
            start(fake, folder, port=18154)
        assert "run" not in fake.verbs() and fake.images == set()
        said = []
        start(fake, folder, port=18154, allow_root=True, say=said.append)
        assert any("root" in x and "warn" in x.lower() for x in said) and "--user" not in fake.call("run")
    else:
        start(fake, folder, port=18154)
        assert "run" in fake.verbs()


def test_a_declared_volume_is_warned_about_and_the_container_is_removed_with_its_volumes(fake, tmp_path):
    # bug: a VOLUME stays writable under --read-only without a word, and rm -f leaves its anonymous volume behind
    fake.volumes = '{"/data":{},"/cache":{}}'
    said = []
    start(fake, dockerfile_folder(tmp_path), port=18155, say=said.append)
    assert any("/data" in x and "/cache" in x and "writable" in x for x in said)
    apps.stop(fake, "df")
    assert fake.calls[-1] == ["rm", "-fv", "dock-host-df"]


def test_a_dockerfile_folder_with_secret_files_not_excluded_is_warned_about_before_consent(fake, tmp_path):
    # bug: .env or a key is sent to the build context and into the image silently
    folder = dockerfile_folder(tmp_path)
    (folder / ".env").write_text("TOKEN=1\n")
    (folder / "keys").mkdir()
    (folder / "keys" / "a.pem").write_text("x")
    (folder / "ok.txt").write_text("x")
    order = []
    start(
        fake,
        folder,
        port=18156,
        say=lambda t: order.append(("say", t)),
        confirm=lambda f: order.append(("ask", f)),
    )
    notes = [t for k, t in order if k == "say" and ".env" in t]
    assert notes and "a.pem" in notes[0] and "ok.txt" not in notes[0] and ".dockerignore" in notes[0]
    assert order.index(("say", notes[0])) < next(i for i, (k, _) in enumerate(order) if k == "ask")
    (folder / ".dockerignore").write_text(".env\n**/*.pem\n")
    said = []
    start(fake, folder, port=18156, replace=True, say=said.append)
    assert not any(".env" in x or "a.pem" in x for x in said)


def test_a_failed_run_removes_the_container_with_its_volumes_and_the_image_built_by_this_call(fake, project):
    # bug: a failed `docker run` leaves a created container and a fresh image nobody can use
    fake.run_result = Result(1, "port is already allocated")
    with pytest.raises(HostError, match="port is already allocated"):
        start(fake, project, port=18157)
    assert ["rm", "-fv", "dock-host-my-api"] in fake.calls and fake.images == set()


def test_an_app_that_exits_at_startup_does_not_leave_the_image_this_call_built_but_keeps_an_older_one(
    fake, project
):
    # bug: every failed start leaves an image behind; or a cached image that worked before is removed
    fake.run_status = "Exited (1) 1 second ago"
    with pytest.raises(HostError):
        start(fake, project, port=18158)
    assert fake.images == set()
    fake.run_status = "Up 1 second"
    start(fake, project, port=18158)
    kept = set(fake.images)
    fake.run_status = "Exited (1) 1 second ago"
    with pytest.raises(HostError):
        start(fake, project, port=18158, replace=True)
    assert fake.images == kept


def test_notes_from_detection_reach_the_user(fake, tmp_path):
    # bug: a skipped candidate (bad package name) is skipped silently
    (tmp_path / "requirements.txt").write_text("")
    (tmp_path / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")
    (tmp_path / "bad-pkg").mkdir()
    (tmp_path / "bad-pkg" / "wsgi.py").write_text("application = 1\n")
    said = []
    start(fake, tmp_path, port=18159, say=said.append)
    assert any("bad-pkg" in x for x in said)


def test_an_unreachable_runtime_gives_a_clear_message(fake, project):
    # bug: the user sees a bare daemon error or a traceback instead of what to do
    fake.run = lambda args: Result(1, "Cannot connect to the Docker daemon at unix:///x.sock")
    with pytest.raises(HostError, match=r"container runtime is not reachable.*start Docker.*Cannot connect"):
        start(fake, project, port=18140)
