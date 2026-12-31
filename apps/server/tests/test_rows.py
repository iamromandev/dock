"""A list screen's plugin through a real server and container: listed, its rows with a file, and its button question."""

from types import SimpleNamespace

import pytest
import serverkit
from serverkit import Client

ROWPROBE = "dev.dock.rowprobe"


@pytest.fixture(scope="module")
def store():
    return serverkit.make_store("rowprobe", prebuild=True)


@pytest.fixture
def in_dir(tmp_path):
    folder = tmp_path.resolve() / "in"
    folder.mkdir()
    (folder / "notes.md").write_text("notes")
    return folder


@pytest.fixture
def client(store, in_dir, monkeypatch):
    out = in_dir.parent / "out"
    out.mkdir()
    dirs = SimpleNamespace(in_dir=in_dir, in_source="--in", out_dir=out)
    monkeypatch.setattr(store, "dirs", dirs, raising=False)  # as main.py sets it
    with serverkit.running(store, in_dir=in_dir) as (url, _srv):
        c = Client(url)
        c.hello()
        yield c


def run(c, action: str, run_id: str) -> None:
    c.send(type="run", id=run_id, plugin=ROWPROBE, command="probe", inputs={"action": action})


# AC1, AC5, AC14, AC21. Bug caught: a step between the plugin and the client loses the section, the rows, their files
# or the button, or a cancel during the question does not end the run.
def test_a_list_screen_is_listed_fed_and_asked_through_a_real_run(client, in_dir):
    client.send(type="list", id="L")
    app = client.recv()["plugins"][0]["app"]
    assert (app["command"], app["tables"]) == ("probe", {"files": ["Name", "File"]})

    run(client, "show", "r1")
    frames = client.until_done("r1")
    assert [f["params"] for f in frames if f.get("method") == "rows"] == [
        {
            "id": "files",
            "columns": ["Name", "File"],
            "rows": [["Notes", "notes.md"], ["Hosts", "/etc/hosts"]],
            "files": {"File": [str(in_dir / "notes.md"), None]},
        }
    ]
    assert frames[-1]["code"] == 0

    run(client, "ask", "r2")
    ask = client.recv()
    assert ask["params"] == {"prompt": "Press Enter", "kind": "button", "label": "Stop", "elapsed": 2}
    client.send(type="answer", ask=ask["ask"], result={"text": ""})
    frames = client.until_done("r2")
    assert frames[0]["params"]["text"] == '{"text": ""}' and frames[-1]["code"] == 0

    run(client, "ask", "r3")
    assert client.recv()["type"] == "ask"
    client.send(type="cancel", run="r3")
    assert client.until_done("r3")[-1]["code"] == 130
