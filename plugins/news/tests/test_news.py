"""The news command over stdio: options are checked before any network call."""

from datetime import UTC, datetime

import pytest
from conftest import story

BAD_TOPICS = ["", "   ", "x" * 201, "bad\x00topic", "line\nbreak", "tab\there", 5]
BAD_SINCE = ["", "24", "h", "0h", "169h", "8d", "0d", "1.5h", "-2h", "24H", "1w", "24h ", "٢h", "24 h", 24]
BAD_MAX = [0, 31, -1, "20", True, 2.5]


def refused(answer, word):
    assert answer.error is not None
    assert answer.error["code"] == -32602
    assert word in answer.error["message"]


@pytest.mark.parametrize("topic", BAD_TOPICS)
def test_bad_topic_is_refused(invoke, topic):
    # catches: a blank, overlong or control-character topic reaching the search
    refused(invoke({"topic": topic, "since": "24h", "max": 20}), "topic")


@pytest.mark.parametrize("since", BAD_SINCE)
def test_bad_since_is_refused(invoke, since):
    # catches: a window that is not <n>h or <n>d, or outside 1h..7d
    refused(invoke({"topic": "ai", "since": since, "max": 20}), "since")


@pytest.mark.parametrize("count", BAD_MAX)
def test_bad_max_is_refused(invoke, count):
    # catches: --max outside 1..30 or not an integer
    refused(invoke({"topic": "ai", "since": "24h", "max": count}), "max")


@pytest.mark.parametrize("since, time_range", [("1h", "day"), ("24h", "day"), ("48h", "week"), ("7d", "week")])
def test_valid_options_reach_the_search(news, since, time_range):
    # catches: a valid window refused, or the wrong SearXNG time_range
    run = news()
    answer = run({"topic": "ai chips", "since": since, "max": 30})
    assert any(f'in the last {since}' in m for m in answer.errors())
    assert f"time_range={time_range}" in run.paths[0]


def test_defaults_are_accepted(news):
    # catches: missing since or max (the host fills the defaults, but a flow may leave them out)
    answer = news()({"topic": "ai"})
    assert any("in the last 24h" in m for m in answer.errors())


def test_no_news_writes_nothing_and_asks_no_model(news):
    # catches: a digest of nothing, or model calls without items
    run = news([story(1, hours=30)], unresponsive=[("brave", "timeout")])
    answer = run({"topic": "ai", "since": "24h", "max": 20})
    assert answer.result["exit_code"] == 1
    assert any('no news for "ai" in the last 24h' in m and "brave" in m for m in answer.errors())
    assert run.files() == [] and run.llm == []


def test_full_run_writes_digest_with_sources_from_the_search(news):
    # catches: sources taken from the model, bad citations kept, one model call only
    run = news([story(1, hours=3), story(2, hours=1)])
    answer = run({"topic": "AI chips", "since": "24h", "max": 20}, ["## T\nOne [2] two [1] three [7]."])
    assert answer.result["exit_code"] == 0
    (name,) = run.files()
    assert name.startswith("news-ai-chips-") and name.endswith(".md")
    text = (run.cwd / name).read_text()
    assert text.startswith("# News: AI chips\n")
    assert "[7]" not in text and "One [2] two [1] three" in text
    assert text.index("1. [Story 2](<https://site2.example/a>)") < text.index("2. [Story 1](<https://site1.example/a>)")
    assert "— site2.example," in text
    assert len(run.llm) == 1
    assert any("removed" in m for level, m in answer.logs if level == "warn")
    assert "time_range=day" in run.paths[0]


def test_existing_name_is_not_overwritten(news):
    # catches: overwriting an earlier digest
    run = news([story(1)])
    run({"topic": "ai"})
    run({"topic": "ai"})
    assert len(run.files()) == 2 and any(f.endswith("-2.md") for f in run.files())


def test_output_option_names_the_file(news):
    # catches: -o ignored
    run = news([story(1)])
    answer = run({"topic": "ai", "output": "mine.md"})
    assert answer.result["exit_code"] == 0 and run.files() == ["mine.md"]


def test_bad_digest_retries_once_then_fails_without_a_file(news):
    # catches: no retry, third call, or a file left after failure
    run = news([story(1)])
    answer = run({"topic": "ai"}, ["no citations"])
    assert answer.result["exit_code"] == 1
    assert len(run.llm) == 2 and run.files() == []


def test_retry_then_success_asks_twice(news):
    # catches: retry not used
    run = news([story(1)])
    answer = run({"topic": "ai"}, ["nothing", "## A\nok [1]"])
    assert answer.result["exit_code"] == 0 and len(run.llm) == 2


def test_existing_output_file_fails_clearly(news):
    # catches: -o overwriting or failing without saying why
    run = news([story(1)])
    (run.cwd / "mine.md").write_text("old")
    answer = run({"topic": "ai", "output": "mine.md"})
    assert answer.result["exit_code"] == 1 and any("mine.md already exists" in m for m in answer.errors())
    assert (run.cwd / "mine.md").read_text() == "old"


def test_default_name_taken_between_choosing_and_publishing_is_retried(tmp_path, monkeypatch):
    # catches: failing when another process takes the chosen free name first
    import threading
    from types import SimpleNamespace

    from commands import run as cmd
    from search.searx import Result

    item = cmd.searx.Item("T", "https://e.com/a", "c", datetime.now(UTC), "e.com")
    monkeypatch.setattr(cmd.searx, "search", lambda *a: Result([item]))
    monkeypatch.setattr(cmd, "digest", lambda *a: ("## A\nx [1]", 0))
    monkeypatch.setattr(cmd.ui, "bar", lambda *a, **k: None)
    monkeypatch.setattr(cmd.ui, "say", lambda *a, **k: None)
    real, taken = cmd.free_name, []

    def racing(cwd, name):
        got = real(cwd, name)
        if not taken:
            taken.append(got)
            (tmp_path / got).write_text("other")
        return got

    monkeypatch.setattr(cmd, "free_name", racing)
    ctx = SimpleNamespace(cwd=str(tmp_path), call=SimpleNamespace(lock=threading.Lock(), cancelled=lambda: False))
    out = cmd.produce("ai", "24h", 24, 20, None, ctx)
    assert out["files"][0].endswith("-2.md") and (tmp_path / taken[0]).read_text() == "other"


def test_no_news_says_how_many_results_had_no_date(news):
    # catches: undated results silently vanishing from the explanation
    run = news([{"title": "T", "url": "https://e.com/a", "content": "c"}])
    answer = run({"topic": "ai"})
    assert answer.result["exit_code"] == 1 and any("(1 results had no date)" in m for m in answer.errors())
