"""What `dock host` makes of a folder: kind, entry point and server, read from the source without running it."""

import pytest
from hostkit.host import detect
from hostkit.host.errors import HostError

FASTAPI = "from fastapi import FastAPI\n{n} = FastAPI()\n"
ATTR = "import fastapi\n{n} = fastapi.FastAPI(title='x')\n"
STARLETTE = "from starlette.applications import Starlette\n{n} = Starlette()\n"
FLASK = "from flask import Flask\n{n} = Flask(__name__)\n"


def make(tmp_path, files):
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return tmp_path


@pytest.mark.parametrize(
    ("files", "kind", "lock"),
    [
        ({"pyproject.toml": "", "main.py": FASTAPI.format(n="app")}, "uv", False),
        (
            {"pyproject.toml": "", "uv.lock": "", "requirements.txt": "", "main.py": FASTAPI.format(n="app")},
            "uv",
            True,
        ),
        ({"requirements.txt": "flask\n", "app.py": FLASK.format(n="app")}, "pip", False),
    ],
)
def test_pyproject_means_uv_else_requirements_means_pip(tmp_path, files, kind, lock):
    # bug: requirements.txt wins over pyproject, or the lock is not noticed
    p = detect.plan(make(tmp_path, files))
    assert (p.kind, p.lock) == (kind, lock)
    assert p.container_port == 8000


def test_a_folder_with_neither_file_is_an_error(tmp_path):
    # bug: the build starts and fails later with a confusing message
    with pytest.raises(HostError, match=r"no pyproject\.toml or requirements\.txt"):
        detect.plan(make(tmp_path, {"main.py": FASTAPI.format(n="app")}))


@pytest.mark.parametrize(
    ("path", "source", "entry", "server"),
    [
        ("main.py", FASTAPI.format(n="app"), "main:app", "uvicorn"),
        ("app.py", ATTR.format(n="api"), "app:api", "uvicorn"),
        ("app/main.py", STARLETTE.format(n="web"), "app.main:web", "uvicorn"),
        ("main.py", FLASK.format(n="application"), "main:application", "gunicorn"),
        ("src/pkg/main.py", FASTAPI.format(n="app"), "pkg.main:app", "uvicorn"),
    ],
)
def test_the_entry_is_the_module_level_app_object_and_the_framework_picks_the_server(
    tmp_path, path, source, entry, server
):
    # bug: Flask run under uvicorn (or the reverse), or the object name / dotted module is wrong
    p = detect.plan(make(tmp_path, {"requirements.txt": "", path: source}))
    assert (p.entry, p.server) == (entry, server)
    assert ("PYTHONPATH" in p.env) == path.startswith("src/")


def test_django_uses_gunicorn_with_the_wsgi_application_and_its_settings(tmp_path):
    # bug: Django has no FastAPI-style object, so it would be reported as "no app found"
    p = detect.plan(
        make(
            tmp_path,
            {"requirements.txt": "django", "mysite/wsgi.py": "application = get_wsgi_application()\n"},
        )
    )
    assert (p.entry, p.server) == ("mysite.wsgi:application", "gunicorn")
    assert p.env["DJANGO_SETTINGS_MODULE"] == "mysite.settings"


def test_the_users_code_is_never_executed(tmp_path):
    # bug: detection imports main.py, running whatever it does at import time
    marker = tmp_path / "ran"
    src = f"open({str(marker)!r}, 'w').write('x')\n" + FASTAPI.format(n="app")
    assert detect.plan(make(tmp_path, {"requirements.txt": "", "main.py": src})).entry == "main:app"
    assert not marker.exists()


@pytest.mark.parametrize(
    ("files", "listed"),
    [
        ({"main.py": "x = 1\n", "app.py": "def f(): ...\n"}, []),
        ({"main.py": FASTAPI.format(n="a"), "app.py": FLASK.format(n="b")}, ["main:a", "app:b"]),
        ({"main.py": "def broken(:\n"}, []),
    ],
)
def test_no_candidate_or_several_list_what_was_found_and_suggest_app(tmp_path, files, listed):
    # bug: a guess is made when there are several, or the error does not say how to fix it
    with pytest.raises(HostError, match="--app") as e:
        detect.plan(make(tmp_path, {"requirements.txt": "", **files}))
    assert all(x in str(e.value) for x in listed)


@pytest.mark.parametrize(
    ("app", "files", "server"),
    [
        ("srv:thing", {}, "uvicorn"),
        ("srv:thing", {"srv.py": FLASK.format(n="thing")}, "gunicorn"),
        ("pkg.srv:thing", {"pkg/srv.py": STARLETTE.format(n="thing")}, "uvicorn"),
    ],
)
def test_app_skips_detection_and_picks_the_server_from_the_constructor(tmp_path, app, files, server):
    # bug: --app is ignored, or a Flask object is served by uvicorn
    p = detect.plan(
        make(
            tmp_path,
            {
                "requirements.txt": "",
                "main.py": FASTAPI.format(n="x"),
                "other.py": FASTAPI.format(n="y"),
                **files,
            },
        ),
        app=app,
    )
    assert (p.entry, p.server) == (app, server)


def test_app_must_be_module_colon_object(tmp_path):
    # bug: a malformed value reaches the Dockerfile CMD
    with pytest.raises(HostError, match="mod:obj"):
        detect.plan(make(tmp_path, {"requirements.txt": ""}), app="nocolon")


def test_cmd_skips_detection_and_leaves_entry_and_server_empty(tmp_path):
    # bug: --cmd still runs detection and fails on a folder with no known framework
    p = detect.plan(make(tmp_path, {"requirements.txt": ""}), cmd="python -m http.server 8000")
    assert (p.entry, p.server, p.cmd) == (None, None, "python -m http.server 8000")


@pytest.mark.parametrize("missing", ["nope", "file"])
def test_a_missing_folder_or_a_file_is_an_error(tmp_path, missing):
    # bug: a traceback instead of a message
    (tmp_path / "file").write_text("")
    with pytest.raises(HostError, match="not a folder"):
        detect.plan(tmp_path / missing)


def test_a_folder_dockerfile_wins_over_detection_and_conflicts_with_app(tmp_path):
    # bug: a Dockerfile is ignored in favour of pyproject, or --app is silently dropped
    make(tmp_path, {"Dockerfile": "FROM x\n", "pyproject.toml": "", "main.py": FASTAPI.format(n="app")})
    assert detect.plan(tmp_path).kind == "dockerfile"
    assert detect.plan(tmp_path, cmd="run it").cmd == "run it"
    with pytest.raises(HostError, match="--app"):
        detect.plan(tmp_path, app="main:app")


def test_a_package_name_that_is_not_an_identifier_is_skipped_with_a_note(tmp_path):
    # bug: "x\nRUN evil" or "a-b" becomes DJANGO_SETTINGS_MODULE in the generated Dockerfile
    files = {
        "requirements.txt": "",
        "good/wsgi.py": "application = 1\n",
        "bad-name/wsgi.py": "application = 1\n",
        "src/ev il/main.py": FASTAPI.format(n="app"),
    }
    p = detect.plan(make(tmp_path, files))
    assert p.entry == "good.wsgi:application" and len(p.notes) == 2
    assert any("bad-name" in n for n in p.notes) and any("ev il" in n for n in p.notes)


def test_a_source_file_that_blows_the_parser_is_ignored(tmp_path):
    # bug: a deeply nested expression crashes dock with RecursionError or MemoryError
    files = {
        "requirements.txt": "",
        "main.py": "x = " + "1+" * 100000 + "1\n",
        "app.py": FASTAPI.format(n="app"),
    }
    assert detect.plan(make(tmp_path, files)).entry == "app:app"
