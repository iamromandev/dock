"""`dock mac` from the user's side: the real command over stdio with the real helper, which only knows a temporary home
folder and fake system programs."""

import os
import threading
import time
from pathlib import Path

import pytest

import places
import serve
from commands import run
from driver import EOF, LOST, Host, StandIn
from rig import Clock, Tools, disk, fill, script, tree
from text import units

KB = 1000


class Mac:
    """A Mac with its helper. The items it has, largest first, are Go, uv and npm."""

    def __init__(self, folder, platform):
        self.home, self.data, self.clock = folder / "home", folder / "data", Clock()
        self.home.mkdir()
        self.tools = Tools(folder / "tools")
        self.server = serve.make_server(0, self.data, self.home,
                                        serve.Programs(self.tools.trash, self.tools.lsof, self.tools.ps,
                                                       self.tools.mount),
                                        self.clock, platform)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.runs: list[Host] = []

    def start(self, *targets, action="clean", permanent=False, answers=(), cwd=None, old_host=False,
              **inputs) -> Host:
        self.runs.append(Host(f"http://127.0.0.1:{self.server.server_port}", self.data,
                              {"action": action, "permanent": permanent, "targets": list(targets), **inputs}, answers,
                              cwd, old_host))
        return self.runs[-1]

    def run(self, *targets, **options) -> Host:
        return self.start(*targets, **options).wait()

    def close(self):
        for r in self.runs:
            r.p.kill()
            r.p.wait(10)
        self.server.shutdown()
        self.server.server_close()

    def left(self) -> set[str]:
        """The names of the three items that are still in the home folder."""
        return {n for n, p in (("Go", "go/pkg/mod"), ("uv", ".cache/uv"), ("npm", ".npm/_cacache"))
                if (self.home / p).exists()}

    def trashed(self) -> set[str]:
        return {p.name for p in self.tools.trashed.iterdir()}


@pytest.fixture
def make(tmp_path):
    made = []

    def make(platform=("darwin", "15.0")):
        made.append(Mac(tmp_path.resolve(), platform))
        return made[-1]

    yield make
    for m in made:
        m.close()


@pytest.fixture
def mac(make):
    m = make()
    fill(m.home / "go/pkg/mod", 900 * KB)
    fill(m.home / ".cache/uv", 500 * KB)
    fill(m.home / ".npm/_cacache", 100 * KB)
    return m


# ---- scan

def test_a_scan_lists_everything_largest_first_and_changes_and_asks_nothing(mac):
    maven = fill(mac.home / ".m2/repository", 2000 * KB)
    brew = fill(mac.home / "Library/Caches/Homebrew", 300 * KB)
    before = tree(mac.home)
    r = mac.run(action="scan")
    rows = [line.split() for line in r.text.splitlines()]
    assert [(row[1], row[2]) for row in rows[1:6]] == [
        ("dev", "Maven"), ("dev", "Go"), ("dev", "uv"), ("brew", "Homebrew"), ("dev", "npm")]
    assert "not selected" in r.text.splitlines()[1] and str(maven) in r.text.splitlines()[1]
    size = disk(*(p for top in (maven, brew, mac.home / "go/pkg/mod", mac.home / ".cache/uv",
                                mac.home / ".npm/_cacache") for p in [top, *top.rglob("*")]))
    assert (r.exit_code, r.outputs, r.asked) == (0, {"items": 5, "bytes": size}, [])
    assert "brew: " in r.text and "total: " in r.text and tree(mac.home) == before


def test_a_scan_of_one_category_leaves_the_others_out(mac):
    fill(mac.home / "Library/Caches/Homebrew", 10)
    r = mac.run("brew", action="scan")
    assert "Homebrew" in r.text and "uv" not in r.text and r.outputs["items"] == 1


@pytest.mark.parametrize("action", ["scan", "clean"])
def test_with_nothing_to_clean_it_says_so_and_asks_nothing(make, action):
    r = make().run(action=action)
    assert (r.exit_code, r.asked, r.outputs["items"]) == (0, [], 0) and "Nothing to clean" in r.text


@pytest.mark.parametrize("platform", [("linux", ""), ("darwin", "14.7")])
def test_another_system_is_refused(make, platform):
    r = make(platform).run()
    assert r.exit_code == 1 and "macOS 15" in r.text


SENSELESS = [
    ([], {"action": "wipe"}, ["'wipe'", "scan", "clean"]),
    (["dev", "docs"], {}, ["'docs'", "dev, brew, xcode, apps, logs"]),
    ([], {"action": "scan", "permanent": True}, ["--permanent", "clean"]),
    ([], {"action": "scan", "min_mb": 5}, ["--min-mb", "large"]),
    ([], {"action": "clean", "days": 5}, ["--days", "large"]),
    ([], {"action": "clean", "list": True}, ["--list", "large"]),
    ([], {"action": "large"}, ["folder"]),
    (["~/Movies"], {"action": "large"}, ["'~/Movies'", "full path", "dock's own shell"]),
    ([""], {"action": "large"}, ["empty"]),
    (["x"], {"action": "large", "permanent": True}, ["--permanent", "Trash"]),
    (["x"], {"action": "large", "min_mb": 0}, ["--min-mb", "1 to 1000000"]),
    (["x"], {"action": "large", "days": 1_000_001}, ["--days", "1 to 1000000"]),
]


def test_arguments_that_make_no_sense_are_refused_before_any_scan(mac):
    mac.server.token = "changed"  # a request would fail with another message
    for targets, options, words in SENSELESS:
        r = mac.run(*targets, **options)
        assert r.answer["error"]["code"] == -32602, options
        assert [w for w in words if w not in r.answer["error"]["message"]] == [], options


def test_the_command_offers_every_category_of_the_helper():
    assert run.CATEGORIES == places.CATEGORIES


# ---- clean

def test_the_chosen_items_go_to_the_trash_and_the_others_stay(mac):
    size = disk(*(p for top in (mac.home / "go/pkg/mod", mac.home / ".npm/_cacache") for p in [top, *top.rglob("*")]))
    r = mac.run("dev", answers=["1,3", "y"])
    assert (r.exit_code, mac.left(), mac.trashed()) == (0, {"uv"}, {"mod", "_cacache"})
    assert [(row["key"], row["cells"][0], row["ticked"]) for row in r.questions[0]["rows"]] == [
        ("1", "Go", True), ("2", "uv", True), ("3", "npm", True)]
    assert r.questions[1]["kind"] == "confirm"
    assert r.asked[1] == f"Move 2 items ({units.size(size)}) to the Trash? [y/N] "
    result = r.text[r.text.index("moved to the Trash: "):]
    assert "Go" in result and "npm" in result and "uv" not in result and "once you empty the Trash" in result
    counts = {k: r.outputs[k] for k in ("items", "moved", "deleted", "skipped", "failed")}
    assert counts == {"items": 3, "moved": 2, "deleted": 0, "skipped": 0, "failed": 0}
    assert r.outputs["bytes_removed"] == size


def test_enter_keeps_the_default_selection(mac):
    fill(mac.home / ".m2/repository", 10)
    mac.tools.open(mac.home / ".cache/uv/.lock")
    r = mac.run(answers=["", "yes"])
    assert (r.exit_code, mac.left()) == (0, {"uv"}) and (mac.home / ".m2/repository").exists()


def test_without_a_yes_nothing_is_removed(mac):
    before = tree(mac.home)
    for answers, permanent in ((["none"], False), (["1", ""], False), (["1", "n"], False), (["1", "yep"], False),
                               (["1", "n"], True)):
        r = mac.run(answers=answers, permanent=permanent)
        assert (r.exit_code, tree(mac.home), mac.trashed()) == (0, before, set()), answers
        assert "Nothing was removed" in r.text and r.outputs["moved"] == r.outputs["deleted"] == 0, answers


def test_permanent_deletes_after_the_yes_and_the_typed_word(mac):
    r = mac.run(permanent=True, answers=["1,3", "y", "delete"])
    assert (r.exit_code, mac.left(), mac.trashed()) == (0, {"uv"}, set())
    listed = r.read[2].removeprefix(r.read[1])  # what came between the yes and the question for the word
    assert str(mac.home / "go/pkg/mod") in listed and str(mac.home / ".npm/_cacache") in listed and "uv" not in listed
    assert "for good" in r.asked[1] and "delete" in r.asked[2]
    assert "kind" not in r.questions[2]  # the word is typed, so no host may offer a button for it
    assert "deleted: Go" in r.text and "Trash" not in r.text and r.outputs["deleted"] == 2


def test_permanent_removes_nothing_without_the_word_delete(mac):
    for word in ("", "y", "yes", "Delete", "delete it"):
        r = mac.run(permanent=True, answers=["all", "y", word])
        assert (r.exit_code, mac.left(), mac.trashed()) == (0, {"Go", "uv", "npm"}, set()), word
        assert "Nothing was removed" in r.text, word


ENDED = {"result": {"eof": True, "keys": ["1"], "text": "y"}}  # the end of input counts, whatever else is there


@pytest.mark.parametrize("answers", [[EOF], ["1", EOF], ["1", "y", EOF], [ENDED], ["1", ENDED]])
def test_when_the_input_ends_nothing_is_removed_and_the_run_fails(mac, answers):
    r = mac.run(permanent=True, answers=answers)
    assert (r.exit_code, mac.left(), mac.trashed()) == (1, {"Go", "uv", "npm"}, set())
    assert "needs an answer" in r.text and "nothing was removed" in r.text


@pytest.mark.parametrize("answer", [
    "9", "2", "1,1", "1,9", {"result": {}}, {"result": {"keys": "1"}}, {"result": {"keys": [1]}},
    {"result": {"keys": [["1"]]}}, {"result": {"keys": None}},
    {"error": {"code": -32602, "message": "no usable answer after 3 tries"}},
], ids=["unknown", "in use", "twice", "one unknown", "no keys", "a text", "a number", "a list", "null", "error"])
def test_a_wrong_answer_to_the_list_removes_nothing_and_ends_the_run(mac, answer):
    mac.tools.open(mac.home / ".cache/uv/.lock")
    r = mac.run(answers=[answer])
    assert (r.exit_code, len(r.asked), mac.left(), mac.trashed()) == (1, 1, {"Go", "uv", "npm"}, set())
    assert "nothing was removed" in r.text and ("error" not in answer or "after 3 tries: nothing" in r.text)


def test_a_dock_that_does_not_know_the_list_removes_nothing_and_can_still_scan(mac):
    sized(mac.home / "Movies/big", 150)
    before = tree(mac.home)
    for action, targets, options, code in (("clean", [], {}, 1), ("clean", [], {"permanent": True}, 1),
                                           ("large", ["Movies"], {}, 1), ("scan", [], {}, 0),
                                           ("large", ["Movies"], {"list": True}, 0)):
        r = mac.run(*targets, action=action, cwd=mac.home, old_host=True, **options)
        assert (r.exit_code, r.asked, tree(mac.home), mac.trashed()) == (code, [], before, set()), (action, options)
        assert ("update dock" in r.text and "Nothing was removed" in r.text) == (code == 1), (action, options)


def test_app_caches_and_logs_are_removed_only_when_named(mac):
    caches, logs = mac.home / "Library/Caches", mac.home / "Library/Logs"
    for n, name in enumerate(("com.example.app", "com.apple.Safari", "CloudKit", "Homebrew")):
        fill(caches / name, (n + 1) * 10 * KB)
    fill(logs / "Example", 300 * KB)
    r = mac.run("apps", "logs", action="scan")
    assert [line.split()[1:3] for line in r.text.splitlines()[1:3]] == [["logs", "Example"], ["apps", "com.example.app"]]
    assert r.outputs["items"] == 2 and "0 B of it selected" in r.text
    r = mac.run("apps", "logs", answers=[""])
    assert not any(row["ticked"] for row in r.questions[0]["rows"]) and (r.exit_code, mac.trashed()) == (0, set())
    mac.run("apps", "logs", answers=["2", "y"])
    assert mac.trashed() == {"com.example.app"} and (logs / "Example").exists() and (caches / "CloudKit").exists()


def test_when_everything_is_in_use_it_asks_nothing(mac):
    for place in ("go/pkg/mod", ".cache/uv", ".npm/_cacache"):
        mac.tools.open(mac.home / place / "f0")
    r = mac.run("dev")
    assert (r.exit_code, r.asked) == (0, []) and "in use" in r.text and "Nothing was removed" in r.text


def test_an_item_that_cannot_be_removed_does_not_stop_the_others(mac):
    script(Path(mac.tools.trash), f'case "$2" in */uv) echo "no permission" >&2; exit 1;; esac; mv "$2" \'{mac.tools.trashed}\'')
    r = mac.run(answers=["all", "y"])
    assert (r.exit_code, mac.left(), mac.trashed()) == (1, {"uv"}, {"mod", "_cacache"})
    assert "failed: uv: no permission" in r.text and "Moved 2 of 3 items" in r.text


def test_an_item_that_came_into_use_after_the_list_is_skipped(mac):
    def start_uv():
        mac.tools.open(mac.home / ".cache/uv/f0")
        return "y"

    r = mac.run(answers=["1,2", start_uv])
    assert (r.exit_code, mac.left(), r.outputs["skipped"]) == (0, {"uv", "npm"}, 1)
    assert "skipped: uv: in use by uv" in r.text


def test_a_list_that_waited_too_long_for_the_yes_removes_nothing(mac):
    def wait_ten_minutes():
        mac.clock.now += 601
        return "y"

    r = mac.run(answers=["all", wait_ten_minutes])
    assert (r.exit_code, mac.left(), mac.trashed()) == (1, {"Go", "uv", "npm"}, set())
    assert "out of date" in r.text and "run the command again" in r.text


def _removal(name):
    return {"id": name, "category": "dev", "name": name, "path": f"/x/{name}", "size": 5, "state": "selected",
            "reason": None}


SCAN = (200, {"scan": "s"})
FOUND = {"done": True, "items": [_removal("one"), _removal("two")], "skipped": [], "more": 0}
MOVED = (200, {"result": "moved", "reason": None, "bytes": 5})
AGAIN = "run the command again"


@pytest.mark.parametrize("answers, asked, words", [
    ([SCAN, (200, FOUND), (LOST, {}), MOVED], ["one", "two"], ["failed: one: ", "still there", "Moved 1 of 2 items"]),
    ([SCAN, (200, FOUND), (500, {"error": "it broke"}), MOVED], ["one", "two"],
     ["failed: one: it broke", "Moved 1 of 2 items"]),
    ([SCAN, (200, FOUND, "last")], [], ["skipped: one: ", "skipped: two: ", AGAIN, "Only if that fails"]),
    ([SCAN, (200, FOUND), (*MOVED, "last")], ["one"],
     ["moved to the Trash: one", "skipped: two: ", AGAIN, "Only if that fails"]),
    ([SCAN, (200, FOUND), (410, {"error": "no such item"})], ["one"],
     ["skipped: one: ", "skipped: two: ", AGAIN, "until the helper restarts"]),
    ([(*SCAN, "last")], [], [AGAIN, "Only if that fails"]),
], ids=["answer lost", "error 500", "gone before", "gone during", "restarted", "gone in the scan"])
def test_trouble_with_the_helper_is_told_and_no_item_is_asked_for_twice(tmp_path, answers, asked, words):
    (tmp_path / "token").write_text("abc")
    helper = StandIn()
    helper.answers = list(answers)
    try:
        r = Host(helper.url, tmp_path, {"action": "clean", "targets": ["dev"]},
                 ["all", "y"] if len(answers) > 1 else []).wait()
    finally:
        helper.close()
    assert r.exit_code == 1 and [w for w in words if w not in r.text] == []
    assert [body["item"] for path, _, body in helper.asked if path == "/remove"] == asked


def test_a_list_that_is_too_long_offers_the_largest_and_the_notes_come_first(tmp_path):
    (tmp_path / "token").write_text("abc")
    helper = StandIn()
    helper.answers = [SCAN, (200, {**FOUND, "items": [_removal(f"i{n}") for n in range(1, 1003)],
                                   "skipped": [{"path": "/x/secret", "reason": "permission denied"}]}), MOVED]
    try:
        r = Host(helper.url, tmp_path, {"action": "clean"}, ["1000", "y"]).wait()
    finally:
        helper.close()
    assert [row["key"] for row in r.questions[0]["rows"]] == [str(n) for n in range(1, 1001)]
    assert "/x/secret: permission denied" in r.read[0]
    assert "2 more items were found and are not in this list" in r.read[0] and "category" in r.read[0]
    assert r.read[0].count("/x/i1000\n") == 1  # the host shows the list, so the plugin does not print it too
    assert helper.asked[-1][2]["item"] == "i1000" and r.outputs["items"] == 1002


@pytest.mark.parametrize("held, stopped, trashed, left", [
    ("One", "{folder}/Big\\nOne", {"Big\nOne"}, {"Go", "uv", "npm"}),
    ("mod", "Go", {"Big\nOne", "mod"}, {"uv", "npm"}),
])
def test_after_a_cancel_no_other_item_is_started_and_the_total_comes_last(mac, tmp_path, held, stopped, trashed, left):
    first = fill(mac.home / "Library/Caches/Big\nOne", 2000 * KB)
    gate = tmp_path / "gate"
    os.mkfifo(gate)
    script(Path(mac.tools.trash), f'case "$2" in *{held}) cat \'{gate}\';; esac; mv "$2" \'{mac.tools.trashed}\'')
    r = mac.start(answers=["all", "y"])
    opened = []  # the gate opens once the first item is being moved, which then waits until the gate is closed
    moving = threading.Thread(target=lambda: opened.append(gate.open("w")), daemon=True)
    moving.start()
    moving.join(30)
    assert opened, "nothing was moved"
    with opened[0]:
        r.send(method="cancel", params={})
        r.wait()
    assert mac.server.removing.acquire(timeout=30)  # the helper has finished the item it was moving
    assert (r.answer["error"]["code"], mac.left(), mac.trashed()) == (-32800, left, trashed)
    before, after = r.text.split("Stopped. ")
    item, *result = after.splitlines()
    assert item == f"{stopped.format(folder=first.parent)} may still go to the Trash; nothing after it was touched."
    assert "moved to the Trash: " not in before
    if held == "One":  # nothing was done before it
        assert result == []
    else:
        assert "/Big\\nOne" in result[0] and result[-1].startswith("Moved 1 of 1 item (")


# ---- large

def sized(path, mb, days=0):
    """A file of `mb` MB that takes no space, last used `days` ago."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as f:
        f.truncate(mb * KB * KB)
    when = time.time() - days * 86400
    os.utime(path, (when, when))
    return path


def test_large_lists_large_and_old_files_and_with_list_asks_nothing(mac):
    folder = mac.home / "My Movies/Été 日本"
    for name, mb, days in (("new-large", 150, 0), ("small-old", 1, 730), ("small-new", 1, 0), ("less-old", 1, 300)):
        sized(folder / name, mb, days)
    before = tree(mac.home)
    for target, cwd in (("My Movies/Été 日本", mac.home), (".", folder), (str(folder), None)):
        r = mac.run(target, action="large", list=True, cwd=cwd)
        assert "/new-large" in r.text and "/small-old" in r.text and "small-new" not in r.text and "less-old" not in r.text
        assert (r.exit_code, r.asked, r.outputs["items"]) == (0, [], 2) and tree(mac.home) == before


def test_large_takes_its_limits_from_the_options_and_counts_what_is_not_shown(mac):
    for n in range(201):
        sized(mac.home / f"Movies/{n}", 2)
    sized(mac.home / "Movies/old", 1, 20)
    r = mac.run("Movies", action="large", list=True, cwd=mac.home, min_mb=2)
    assert r.outputs["items"] == 200 and "1 more file matched" in r.text
    r = mac.run("Movies", action="large", list=True, cwd=mac.home, days=10)
    assert r.outputs["items"] == 1 and "/old" in r.text and "more" not in r.text


@pytest.mark.parametrize("answers, moved", [(["1", "y"], {"big"}), ([""], set()), (["1", "n"], set())])
def test_only_the_chosen_large_file_goes_to_the_trash(mac, answers, moved):
    big = fill(mac.home / "Movies", 3000 * KB) / "f0"
    big.rename(big.with_name("big"))
    fill(mac.home / "Movies", 2000 * KB)
    r = mac.run("Movies", action="large", min_mb=1, cwd=mac.home, answers=answers)
    assert not any(row["ticked"] for row in r.questions[0]["rows"])
    assert (r.exit_code, mac.trashed(), r.outputs["moved"]) == (0, moved, len(moved))
    assert (mac.home / "Movies/f0").exists() and (mac.home / "Movies/big").exists() == (not moved)
    path = mac.home / "Movies/big"  # not only its name, which another file may have too
    assert (f"removing 1 of 1: {path}" in r.bars, f"moved to the Trash: {path} (" in r.text) == (bool(moved),) * 2


def test_a_folder_that_is_not_searched_is_refused_with_the_reason(mac):
    fill(mac.home / "Movies")
    r = mac.run("Movies/..", action="large", cwd=mac.home)
    assert (r.exit_code, r.asked) == (1, []) and "Movies/.. is your home folder" in r.text


def test_the_reason_the_helper_gives_for_a_hard_link_is_recognised(mac):
    big = fill(mac.home / "Movies", 3000 * KB) / "f0"
    os.link(big, mac.home / "other")
    r = mac.run("Movies", action="large", min_mb=1, cwd=mac.home, answers=["1", "y"])
    assert mac.trashed() == {"f0"} and r.outputs["bytes_removed"] == 0
    assert "it frees no space while its other names exist" in r.text
