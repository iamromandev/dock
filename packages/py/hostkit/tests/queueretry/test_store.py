"""Queue jobs carry a retry setting: saved, validated, and absent from files written by older docks."""

import json
import tempfile
from pathlib import Path

import pytest
from hostkit import queue


@pytest.fixture
def q():
    return queue.Queue(Path(tempfile.mkdtemp(prefix="dock-qretry-")))


def _edit(q, job_id, **fields):
    path = q._path(job_id)
    data = json.loads(path.read_text())
    for k, v in fields.items():
        if v is KeyError:
            data.pop(k, None)
        else:
            data[k] = v
    path.write_text(json.dumps(data))


def test_a_job_file_without_the_retry_keys_loads_with_the_defaults(q):
    # bug: a queue written by an older dock fails to load, or loads with retries on
    job = q.add(["a"], "/", None, None)
    _edit(q, job.id, retries=KeyError, attempt=KeyError, retry_of=KeyError, ahead=KeyError)
    (loaded,) = q.jobs()
    assert (loaded.retries, loaded.attempt, loaded.retry_of, loaded.ahead) == (0, 0, None, False)


def test_add_saves_retries_and_refuses_a_count_outside_0_to_5(q):
    # bug: retries is not stored, or 6 / -1 is accepted and saved (unbounded retries)
    assert q.add(["a"], "/", None, None, retries=2).retries == 2
    assert q.jobs()[0].retries == 2
    for bad in (6, -1):
        with pytest.raises(ValueError):
            q.add(["b"], "/", None, None, retries=bad)
    assert len(q.jobs()) == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"retries": 6},
        {"retries": True},
        {"retries": 1, "attempt": 2},
        {"retries": 2, "attempt": 1, "retry_of": 0},
        {"retries": 2, "attempt": 1, "retry_of": True},
        {"ahead": 1},
    ],
)
def test_a_job_file_with_odd_retry_values_is_skipped_not_run(q, fields):
    # bug: a tampered file runs with unbounded retries instead of being rejected like any bad field
    job = q.add(["a"], "/", None, None)
    _edit(q, job.id, **fields)
    assert q.jobs() == []
