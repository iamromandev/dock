"""The generated Dockerfile and the build call."""

import json
import os
import re

import pytest
from hostkit.host import build
from hostkit.host.detect import Plan
from hostkit.host.errors import HostError
from hostkit.host.runtime import Result


def uv(**kw):
    return Plan(
        **{"kind": "uv", "entry": "main:app", "server": "uvicorn", "deps_files": ("pyproject.toml",), **kw}
    )


def pip(**kw):
    return Plan(
        **{
            "kind": "pip",
            "entry": "main:app",
            "server": "gunicorn",
            "deps_files": ("requirements.txt",),
            **kw,
        }
    )


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "pyproject.toml").write_text('dependencies = ["fastapi"]\n')
    (tmp_path / "requirements.txt").write_text("flask\n")
    return tmp_path


def lines(text):
    return text.splitlines()


def test_uv_dockerfile_with_a_lock_syncs_frozen_and_runs_uvicorn_as_10001(folder):
    # bug: the lock is ignored, the app runs as root, or the server is bound to loopback inside the container
    d = lines(build.dockerfile(uv(lock=True), folder))
    for want in (
        "FROM python:3.15.2-slim",
        f"COPY --from=ghcr.io/astral-sh/uv:{build.UV_VERSION} /uv /usr/local/bin/uv",
        "WORKDIR /app",
        "EXPOSE 8000",
        "USER 10001",
        'CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]',
    ):
        assert want in d
    text = "\n".join(d)
    assert "useradd" in text and "10001" in text
    assert "UV_PROJECT_ENVIRONMENT=/venv" in text and "/venv/bin" in text
    assert "uv sync --frozen --no-dev" in text
    assert d.index("USER 10001") > max(i for i, x in enumerate(d) if x.startswith("RUN"))


def test_the_uv_image_is_pinned_and_its_version_is_part_of_the_generator_version():
    # bug: :latest changes the build under the same tag; a bumped uv keeps the cached image
    assert re.fullmatch(r"\d+\.\d+\.\d+", build.UV_VERSION) and build.UV_IMAGE.endswith(
        f":{build.UV_VERSION}"
    )
    assert build.UV_VERSION in build.GENERATOR_VERSION


def test_uv_without_a_lock_syncs_unfrozen(folder):
    # bug: --frozen without a lock fails the build
    text = build.dockerfile(uv(lock=False), folder)
    assert "uv sync --no-dev" in text and "--frozen" not in text


def test_pip_dockerfile_installs_requirements_system_wide_and_runs_gunicorn(folder):
    # bug: pip kind uses the wrong install command or CMD
    text = build.dockerfile(pip(), folder)
    assert "uv pip install --system -r requirements.txt" in text
    assert 'CMD ["gunicorn", "-b", "0.0.0.0:8000", "main:app"]' in lines(text)


@pytest.mark.parametrize(
    ("deps", "added"), [("fastapi\n", True), ("fastapi\nUvicorn[standard]>=0.3\n", False)]
)
def test_the_server_is_added_only_when_the_deps_do_not_name_it(folder, deps, added):
    # bug: uvicorn is missing from the image, or installed twice and pinned over the user's version
    (folder / "requirements.txt").write_text(deps)
    text = build.dockerfile(pip(server="uvicorn"), folder)
    assert ("install --system uvicorn" in text) is added


def test_uv_kind_adds_a_missing_server_into_the_venv(folder):
    # bug: the server is installed outside /venv, where PATH does not look first
    assert "--python /venv/bin/python uvicorn" in build.dockerfile(uv(), folder)


def test_cmd_becomes_sh_c_and_django_settings_become_env_and_no_server_is_installed(folder):
    # bug: --cmd is split on spaces, or the Django settings module is lost
    text = build.dockerfile(
        pip(
            entry=None, server=None, cmd="python -m x --a 'b c'", env={"DJANGO_SETTINGS_MODULE": "s.settings"}
        ),
        folder,
    )
    assert f"CMD {json.dumps(['sh', '-c', "python -m x --a 'b c'"])}" in lines(text)
    assert 'ENV DJANGO_SETTINGS_MODULE="s.settings"' in text
    assert "uvicorn" not in text and "gunicorn" not in text


def test_build_image_calls_the_runtime_with_a_generated_dockerfile_and_ignore_file(fake, folder):
    # bug: .venv or .git is sent in the build context; the folder's own .dockerignore is dropped; wrong tag
    (folder / ".dockerignore").write_text("secrets.txt\n")
    tag = build.image_tag("api", uv(), folder)
    build.build_image(fake, folder, uv(), tag)
    call = fake.call("build")
    assert (
        call[:3] == ["build", "-t", tag]
        and ["--label", f"dev.dock.host.folder={folder.resolve()}"] == call[3:5]
    )
    assert call[-1] == str(folder) and "FROM python:3.15.2-slim" in fake.dockerfile
    assert not call[call.index("-f") + 1].startswith(str(folder))
    assert all(x in fake.ignore.splitlines() for x in (".venv", "__pycache__", ".git", "secrets.txt"))
    assert all(
        x in fake.ignore.splitlines()
        for x in ("**/.env", "**/.env.*", "**/*.pem", "**/*.key", "**/.netrc", "**/.git*")
    )


def test_a_failed_build_reports_the_last_40_lines(fake, folder):
    # bug: the user gets "build failed" with no reason, or a screen of pip output
    fake.build_result = Result(1, "\n".join(f"line {i}" for i in range(100)))
    with pytest.raises(HostError) as e:
        build.build_image(fake, folder, uv(), "dock-host/api:abc")
    msg = str(e.value)
    assert "line 99" in msg and "line 60" in msg and "line 59" not in msg


@pytest.mark.parametrize("change", ["pyproject.toml", "uv.lock", "requirements.txt", "version", "generated"])
def test_the_image_tag_changes_with_each_input_and_only_with_them(folder, monkeypatch, change):
    # bug: a changed dependency file, Dockerfile text or generator keeps the stale cached image
    plan = uv()
    base = build.image_tag("api", plan, folder)
    assert build.image_tag("api", plan, folder) == base and re.fullmatch(r"dock-host/api:[0-9a-f]{12}", base)
    if change == "version":
        monkeypatch.setattr(build, "GENERATOR_VERSION", "other")
    elif change == "generated":
        plan = uv(env={"X": "1"})
    else:
        (folder / change).write_text("changed\n")
    assert build.image_tag("api", plan, folder) != base


def test_the_tag_follows_the_folder_and_every_file_of_the_context_but_not_the_ignored_ones(folder):
    # bug: edits to code or the Dockerfile are not noticed, or two folders share a tag, or an ignored file busts the cache
    plan = Plan(kind="dockerfile", entry=None, server=None)
    (folder / "Dockerfile").write_text("FROM a\n")
    (folder / ".dockerignore").write_text("*.log\nlogs/\n!keep.log\n")
    base = build.image_tag("api", plan, folder)
    (folder / "x.log").write_text("noise")
    (folder / "logs").mkdir()
    (folder / "logs" / "a").write_text("noise")
    assert build.image_tag("api", plan, folder) == base
    (folder / "keep.log").write_text("kept")
    changed = build.image_tag("api", plan, folder)
    assert changed != base
    (folder / "main.py").write_text("x = 1\n")
    assert build.image_tag("api", plan, folder) != changed
    (folder / "Dockerfile").write_text("FROM b\n")
    assert build.image_tag("api", plan, folder) not in (base, changed)


def test_the_same_files_in_two_folders_give_two_tags(tmp_path):
    # bug: ~/a/api and ~/b/api with the same deps share an image
    tags = []
    for d in "ab":
        f = tmp_path / d / "api"
        f.mkdir(parents=True)
        (f / "requirements.txt").write_text("flask\n")
        os.utime(f / "requirements.txt", ns=(10**18, 10**18))
        tags.append(build.image_tag("api", pip(), f))
    assert tags[0] != tags[1]


def test_the_image_label_records_the_folder_it_was_built_from(fake, folder):
    # bug: a cached image cannot be checked against the folder asking for it
    tag = build.image_tag("api", uv(), folder)
    build.build_image(fake, folder, uv(), tag)
    assert build.image_folder(fake, tag) == str(folder.resolve())
    assert build.image_folder(fake, "dock-host/api:none") is None


@pytest.mark.parametrize("value", ["a b", 'q"uote', "dollar $HOME", "back\\slash", "ünï", "x\nRUN evil"])
def test_env_values_are_quoted_so_they_stay_one_value(folder, value):
    # bug: a value with a space, quote, $ or newline breaks the ENV line or injects an instruction
    text = build.dockerfile(pip(env={"K": value}), folder)
    env = [x for x in text.splitlines() if x.startswith("ENV K=")]
    assert len(env) == 1 and env[0].startswith('ENV K="') and env[0].endswith('"')
    assert "\n" not in env[0] and not any(x.startswith("RUN evil") for x in text.splitlines())
    assert "$" not in env[0].replace("\\$", "")


def test_volumes_are_read_from_the_image(fake):
    # bug: VOLUME paths are never looked up
    fake.images.add("t")
    fake.volumes = '{"/b":{},"/a":{}}'
    assert build.volumes(fake, "t") == ["/a", "/b"]
    fake.volumes = "null"
    assert build.volumes(fake, "t") == []


def test_secret_files_a_dockerignore_does_not_exclude_are_found(tmp_path):
    # bug: .env, keys and .git travel into the image; or an excluded one is reported anyway
    for rel in (
        ".env",
        ".env.local",
        "a/b/id.key",
        "c.pem",
        ".netrc",
        ".git/config",
        ".venv/lib/cacert.pem",
        "ok.py",
    ):
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x")
    assert sorted(build.secret_files(tmp_path)) == [
        ".env",
        ".env.local",
        ".git",
        ".netrc",
        "a/b/id.key",
        "c.pem",
    ]
    (tmp_path / ".dockerignore").write_text(".env*\n**/*.key\n/c.pem\n.git\n")
    assert build.secret_files(tmp_path) == [".netrc"]


def test_a_folder_dockerfile_is_built_with_the_folder_as_context_and_no_generated_files(fake, folder):
    # bug: the folder's own Dockerfile or .dockerignore is replaced by the generated ones
    (folder / "Dockerfile").write_text("FROM a\n")
    build.build_image(fake, folder, Plan(kind="dockerfile", entry=None, server=None), "dock-host/api:abc")
    tag = "dock-host/api:abc"
    assert fake.call("build") == [
        "build",
        "-t",
        tag,
        "--label",
        f"dev.dock.host.folder={folder.resolve()}",
        str(folder),
    ]
