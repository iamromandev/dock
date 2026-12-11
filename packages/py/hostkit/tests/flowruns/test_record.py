"""The run record: round trip, file marks, limits, corrupt records, atomic writes, names."""

import json
import os
import stat
import time

import pytest
from hostkit import flow, flowruns
from hostkit.flow import Flow, Step
from hostkit.flowruns import FileMark, RunError


def test_round_trip_of_every_field(run):
    # bug: a field is dropped or changed between begin/step_done/finish and load
    run.begin(label="a label", kind="do", in_dir="/in", in_source="--in", out_source="--out", keep=True,
              params={"n": 3, "xs": ["a"]})  # fmt: skip
    f = run.out / "a.png"
    f.write_text("png")
    st = f.stat()
    run.runs.step_done(run.name, 1, {"file": str(f), "n": 1})
    run.runs.finish(run.name, "failed", 2, "exit code 1")
    rec = run.runs.load(run.name)
    assert (rec.name, rec.label, rec.kind, rec.in_dir, rec.out_dir) == (
        run.name,
        "a label",
        "do",
        "/in",
        str(run.out),
    )
    assert (rec.in_source, rec.out_source, rec.start_dir, rec.keep) == ("--in", "--out", str(run.out), True)
    assert rec.params == {"n": 3, "xs": ["a"]} and 'plugin = "p.a"' in rec.flow
    assert (rec.status, rec.failed_step, rec.reason) == ("failed", 2, "exit code 1")
    assert rec.created > 0 and rec.ended is not None
    assert len(rec.steps) == 1 and rec.steps[0].outputs == {"file": str(f), "n": 1} and rec.steps[0].reusable
    assert rec.steps[0].files == (FileMark(str(f), st.st_size, st.st_mtime_ns, False),)


def test_record_is_beside_the_work_folder_with_mode_0600(run):
    # bug: the record sits inside the mounted work folder, or is readable by others
    path = run.runs.record_path(run.name)
    assert path == run.runs.root / f"{run.name}.run.json"
    assert run.work not in path.parents
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(run.runs.lock_path(run.name).stat().st_mode) == 0o600
    assert stat.S_IMODE(run.work.stat().st_mode) == 0o700


def test_step_done_marks_files_folders_and_skips_the_rest(run, tmp_path):
    # bug: a mark for text, for a path outside both folders, or none for the kinds of path a step names
    (run.out / "rel.txt").write_text("1")
    (run.work / "w.txt").write_text("22")
    (run.out / "sub").mkdir()
    absolute = run.out / "abs.txt"
    absolute.write_text("333")
    outside = tmp_path / "outside.txt"
    outside.write_text("4")
    (run.out / "escape").symlink_to(outside)
    outputs = {
        "abs": str(absolute), "rel_out": "rel.txt", "rel_work": ["w.txt"], "dir": "sub", "text": "hello",
        "outside": str(outside), "up": "../outside.txt", "link": "escape", "nested": {"a": [{"b": "rel.txt"}]},
        "nul": "rel.txt\0", "number": 5, "inlink": "inlink",
        "self_out": str(run.out), "self_work": ".", "self_work_abs": str(run.work),
    }  # fmt: skip
    (run.out / "inlink").symlink_to(run.out / "rel.txt")  # resolves inside the folders: marked, as a non-dir
    run.runs.step_done(run.name, 1, outputs)
    marks = {m.path: m for m in run.runs.load(run.name).steps[0].files}
    assert set(marks) == {
        str(absolute), str(run.out / "rel.txt"), str(run.work / "w.txt"), str(run.out / "sub"), str(run.out / "inlink"),
    }  # fmt: skip
    assert marks[str(run.out / "sub")].is_dir and not marks[str(absolute)].is_dir
    assert not marks[str(run.out / "inlink")].is_dir
    assert marks[str(absolute)].size == 3 and marks[str(run.work / "w.txt")].size == 2


def test_the_folders_themselves_are_never_marked(run):
    # bug: the work or out folder itself is marked, so any change inside it makes every step stale
    outputs = {"d": str(run.out), "w": ".", "x": str(run.work)}
    run.runs.step_done(run.name, 1, outputs)
    assert run.runs.load(run.name).steps[0].files == ()


@pytest.mark.parametrize("case", ["big", "not_json", "many_files", "deep", "many_candidates"])
def test_unrecordable_outputs_make_the_step_not_reusable(run, monkeypatch, case):
    # bug: oversized or odd outputs are written anyway, or are stored as reusable
    outputs = {"x": "y"}
    if case == "deep":
        outputs = {"x": "y"}
        for _ in range(2000):
            outputs = {"k": [outputs]}
    elif case == "many_candidates":
        monkeypatch.setattr(flowruns, "_MAX_UNIQUE", 5)
        outputs = {"l": [f"missing{i}" for i in range(6)]}
    elif case == "big":
        monkeypatch.setattr(flowruns, "MAX_OUTPUT_BYTES", 10)
        outputs = {"x": "y" * 50}
    elif case == "not_json":
        outputs = {"x": {1, 2}}
    else:
        monkeypatch.setattr(flowruns, "MAX_FILES", 2)
        for i in range(3):
            (run.out / f"f{i}").write_text("x")
        outputs = {"files": [f"f{i}" for i in range(3)]}
    warning = run.runs.step_done(run.name, 1, outputs)
    assert warning == "step 1: its outputs could not be recorded; a resume will run it again"
    assert run.runs.load(run.name).steps == (flowruns.StepRecord({}, (), False),)


@pytest.mark.parametrize(
    ("case", "reusable"),
    [
        ("repeated", True), ("distinct", False), ("unique_20000", True), ("unique_20001", False),
        ("chain", True), ("chain_over_cap", False), ("chain_over_budget", False),
        ("nest_64", True), ("nest_65", False), ("marks_1000", True), ("marks_1001", False),
    ],
)  # fmt: skip
def test_many_candidate_strings_do_not_stall_step_done(run, tmp_path, monkeypatch, case, reusable):
    # bug: candidates cost a lstat and a realpath each (repeated, or a symlink chain), or a limit is off by one
    outputs: dict = {"l": ["x"]}
    if case == "repeated":  # the seen-set: a path outside both folders, 200000 times, costs one look
        outside = tmp_path / "elsewhere.txt"
        outside.write_text("x")
        monkeypatch.setattr(flowruns, "MAX_OUTPUT_BYTES", 1 << 30)
        outputs = {"l": ["."] * 200000 + [str(outside)] * 200000}
    elif case == "distinct":
        outputs = {"l": [f"missing{i}" for i in range(30000)]}
    elif case.startswith("unique_"):
        outputs = {"l": [f"missing{i}" for i in range(int(case[7:]))]}
    elif case.startswith("chain"):
        target = tmp_path / "target"
        target.write_text("x")
        for i in range(1, 1001):
            (run.work / f"a{i}").symlink_to(target if i == 1000 else f"a{i + 1}")
        count = 2001 if case == "chain_over_cap" else 2000
        spellings = ["".join("./" if k >> b & 1 else ".//" for b in range(11)) + "a1" for k in range(count)]
        outputs = {"l": spellings}  # distinct strings, one file: short enough for any PATH_MAX
        if case == "chain_over_budget":
            monkeypatch.setattr(flowruns, "MARKS_SECONDS", 0)
    elif case.startswith("nest_"):
        outputs = {"k": "x"}
        for _ in range(int(case[5:]) - 1):
            outputs = {"k": outputs}
    elif case.startswith("marks_"):
        for i in range(int(case[6:])):
            (run.out / f"f{i}").write_text("x")
        outputs = {"l": [f"f{i}" for i in range(int(case[6:]))]}
    start = time.perf_counter()
    warning = run.runs.step_done(run.name, 1, outputs)
    assert time.perf_counter() - start < 1.0
    assert (warning is None) == reusable
    step = run.runs.load(run.name).steps[0]
    assert step.reusable == reusable
    if case == "chain":
        assert step.files == ()
    if case == "marks_1000":
        assert len(step.files) == 1000


@pytest.mark.parametrize("case", ["limit", "flow_end"])
def test_step_done_refuses_a_step_past_the_flow_limit(run, case):
    # bug: a record grows past MAX_STEPS steps, or past the flow's own steps (then `load` rejects it)
    last = 3
    if case == "limit":
        run.begin(flow_text=flow.to_toml(Flow({}, (Step("p.a", "one"),) * flow.MAX_STEPS)))
        last = flow.MAX_STEPS
    for n in range(1, last + 1):
        run.runs.step_done(run.name, n, {})
    with pytest.raises(RunError):
        run.runs.step_done(run.name, last + 1, {})
    assert len(run.runs.load(run.name).steps) == last


@pytest.mark.parametrize(
    "call",
    [
        lambda r: r.runs.finish(r.name, "weird"),
        lambda r: r.runs.finish(r.name, "running"),
        lambda r: r.runs.finish(r.name, "failed", 99),
        lambda r: r.runs.reopen(r.name, 5, False),
        lambda r: r.runs.reopen(r.name, 0, False),
        lambda r: r.begin(kind="other"),
        lambda r: r.begin(flow_text="not = [toml"),
        lambda r: r.begin(params={"a": _nested(5000)}),
        lambda r: r.runs.finish(r.name, "done"),  # with the encoder failing, see the test
    ],
    ids=[
        "status",
        "running",
        "failed_step",
        "reopen_high",
        "reopen_zero",
        "kind",
        "flow",
        "deep_params",
        "encode",
    ],
)
def test_bad_arguments_raise_run_error(run, monkeypatch, request, call):
    # bug: a bad status, step, kind, flow or unencodable value leaks a raw exception or writes a record load rejects
    def too_deep(_rec):
        raise RecursionError("maximum recursion depth exceeded")

    if request.node.callspec.id == "encode":
        monkeypatch.setattr(flowruns, "_encode", too_deep)
    with pytest.raises(RunError):
        call(run)
    assert run.runs.load(run.name).status == "running"


def _nested(depth):
    value = []
    for _ in range(depth):
        value = [value]
    return value


def test_step_done_out_of_order_raises(run):
    # bug: a skipped or repeated step number corrupts the step list
    with pytest.raises(RunError):
        run.runs.step_done(run.name, 2, {})
    run.runs.step_done(run.name, 1, {})
    with pytest.raises(RunError):
        run.runs.step_done(run.name, 1, {})


def _good(run):
    return json.loads(run.runs.record_path(run.name).read_text())


@pytest.mark.parametrize(
    "damage",
    [
        "truncated", "garbage", "version", "status", "failed_step", "params", "steps_type", "mark", "too_big",
        "other_name", "bad_flow", "more_steps", "nan_created", "inf_ended", "symlink",
        "nul_out_dir", "nul_in_dir", "nul_start_dir", "nul_mark", "bad_in_source", "bad_out_source",
    ],
)  # fmt: skip
def test_a_damaged_record_is_unreadable(run, monkeypatch, damage):
    # bug: a bad record raises a traceback or is trusted
    raw = _good(run)
    path = run.runs.record_path(run.name)
    text = json.dumps(raw)
    if damage == "truncated":
        text = text[: len(text) // 2]
    elif damage == "garbage":
        text = "\x00not json"
    elif damage == "version":
        text = json.dumps({**raw, "v": 2})
    elif damage == "status":
        text = json.dumps({**raw, "status": "weird"})
    elif damage == "failed_step":
        text = json.dumps({**raw, "failed_step": 99})
    elif damage == "params":
        text = json.dumps({**raw, "params": ["x"]})
    elif damage == "steps_type":
        text = json.dumps({**raw, "steps": [{"outputs": [], "files": [], "reusable": True}]})
    elif damage == "mark":
        step = {
            "outputs": {},
            "files": [{"path": "/x", "size": "1", "mtime_ns": 1, "is_dir": False}],
            "reusable": True,
        }
        text = json.dumps({**raw, "steps": [step]})
    elif damage == "other_name":
        text = json.dumps({**raw, "name": "20200101T000000Z-00000000"})
    elif damage == "bad_flow":
        text = json.dumps({**raw, "flow": "not = [toml"})
    elif damage == "more_steps":
        step = {"outputs": {}, "files": [], "reusable": True}
        text = json.dumps({**raw, "steps": [step] * 4})  # the recorded flow has three
    elif damage == "nan_created":
        text = json.dumps({**raw, "created": float("nan")})
    elif damage == "inf_ended":
        text = json.dumps({**raw, "ended": 1e999})
    elif damage in ("nul_out_dir", "nul_in_dir", "nul_start_dir"):
        key = damage.removeprefix("nul_")
        text = json.dumps({**raw, key: "/a\0b"})
    elif damage == "nul_mark":
        mark = {"path": "/x\0y", "size": 1, "mtime_ns": 1, "is_dir": False}
        text = json.dumps({**raw, "steps": [{"outputs": {}, "files": [mark], "reusable": True}]})
    elif damage in ("bad_in_source", "bad_out_source"):
        text = json.dumps({**raw, damage.removeprefix("bad_"): "somewhere else"})
    elif damage == "too_big":
        monkeypatch.setattr(flowruns, "MAX_RECORD_BYTES", 10)
    if damage == "symlink":
        real = path.with_name("elsewhere.json")
        real.write_text(text)
        path.unlink()
        path.symlink_to(real)
    else:
        path.write_text(text)
    with pytest.raises(RunError, match=r"^unreadable record$"):
        run.runs.load(run.name)


def test_missing_record_is_no_record(runs):
    # bug: a missing record is reported as unreadable (the two are told apart to the user)
    with pytest.raises(RunError, match=r"^no record$"):
        runs.load("20200101T000000Z-00000000")


def test_a_crash_before_the_replace_keeps_the_old_record(run, monkeypatch):
    # bug: a record is written in place, so a crash leaves it half written
    before = run.runs.record_path(run.name).read_text()

    def boom(*_a):
        raise OSError("disk gone")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        run.runs.finish(run.name, "done")
    assert run.runs.record_path(run.name).read_text() == before
    assert run.runs.load(run.name).status == "running"
    assert [p.name for p in run.runs.root.iterdir() if p.name.endswith(".tmp")] == []


def test_reopen_cuts_steps_and_clears_the_failure(run):
    # bug: a resumed run keeps the old failure, or the steps it will run again
    for n in (1, 2, 3):
        run.runs.step_done(run.name, n, {"n": n})
    run.runs.finish(run.name, "failed", 4, "exit code 1")
    run.runs.reopen(run.name, 2, True)
    rec = run.runs.load(run.name)
    assert [s.outputs for s in rec.steps] == [{"n": 1}]
    assert (rec.status, rec.failed_step, rec.reason, rec.ended, rec.keep) == (
        "running",
        None,
        None,
        None,
        True,
    )


@pytest.mark.parametrize(
    "name",
    [
        "../x", "/tmp/x", "a", "20200101T000000Z-0000000g", "20200101T000000Z-00000000\n",
        "٢٠٢٠٠١٠١T000000Z-00000000",  # Arabic-Indic digits
    ],
)  # fmt: skip
def test_bad_names_are_refused_by_every_method(runs, name):
    # bug: a crafted name reaches the filesystem (path traversal)
    for call in (
        runs.work,
        runs.record_path,
        runs.lock_path,
        runs.load,
        runs.claim,
        runs.remove,
        runs.forget,
    ):
        with pytest.raises(RunError):
            call(name)
