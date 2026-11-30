"""The chat traffic trace — one line per turn, self-pruning at 200.

The point of these tests is that the trace stays **cheap and honest**: it must never
raise into a chat turn, it must never grow without bound, and it must record the two
Ollama calls separately, because "slow to choose" and "slow to answer" have different
fixes.
"""
from __future__ import annotations

import json

import pytest

from app import chat_trace


@pytest.fixture()
def profile(tmp_path, monkeypatch):
    """Point the trace at a throwaway profile directory."""
    from relate_comms import paths

    monkeypatch.setattr(paths, "profile_dir", lambda: tmp_path)
    return tmp_path


def _record(**overrides):
    payload = {
        "model": "lfm2.5:8b",
        "pinned": None,
        "prompt_chars": 1200,
        "history_turns": 2,
        "tools": ["kb", "search_fulltext"],
        "calls": [{"name": "kb", "args": {}, "ms": 3.0, "ok": True}],
        "decision_ms": 9000.0,
        "answer_ms": 5000.0,
        "total_ms": 14000.0,
        "reply_chars": 80,
    }
    payload.update(overrides)
    chat_trace.record(**payload)


def test_a_turn_is_one_json_line(profile):
    _record()

    lines = chat_trace.trace_path().read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["model"] == "lfm2.5:8b"
    assert row["decision_ms"] == 9000.0
    assert row["answer_ms"] == 5000.0


def test_the_timestamp_is_iso_utc(profile):
    _record()

    row = chat_trace.read()[0]
    assert row["at"].endswith("Z")
    assert row["at"][:4].isdigit()


def test_the_two_ollama_calls_are_recorded_separately(profile):
    """The whole reason this exists: one `ms` cannot say which pass was slow."""
    _record(decision_ms=12000.0, answer_ms=4000.0)

    row = chat_trace.read()[0]
    assert row["decision_ms"] != row["answer_ms"]


def test_a_failed_turn_records_the_error(profile):
    _record(error="timeout", reply_chars=0)

    row = chat_trace.read()[0]
    assert row["error"] == "timeout"


def test_the_file_prunes_at_the_cap(profile):
    """200 lines, self-pruning. A trace that grows forever is a disk leak."""
    for i in range(chat_trace.MAX_LINES + 25):
        _record(reply_chars=i)

    lines = chat_trace.trace_path().read_text(encoding="utf-8").splitlines()
    assert len(lines) == chat_trace.KEEP_LINES
    # The newest survive, not the oldest.
    assert json.loads(lines[-1])["reply_chars"] == chat_trace.MAX_LINES + 24


def test_reading_does_not_consume_the_trace(profile):
    """Unlike the MCP feed, this is a log: asking what happened must not clear it."""
    _record()
    first = chat_trace.read()
    second = chat_trace.read()

    assert len(first) == len(second) == 1


def test_a_malformed_line_is_skipped_not_raised(profile):
    _record()
    with chat_trace.trace_path().open("a", encoding="utf-8") as handle:
        handle.write("{not json\n")
    _record()

    assert len(chat_trace.read()) == 2


def test_a_write_failure_never_raises(profile, monkeypatch):
    """A trace must not break the thing it traces."""
    def explode(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(chat_trace.Path, "open", explode, raising=False)
    _record()  # must not raise


def test_summary_uses_medians_not_means(profile):
    """One 67 s turn must not drag the typical number somewhere useless."""
    _record(total_ms=1000.0, decision_ms=500.0, answer_ms=400.0)
    _record(total_ms=1000.0, decision_ms=500.0, answer_ms=400.0)
    _record(total_ms=67000.0, decision_ms=60000.0, answer_ms=5000.0)

    summary = chat_trace.summary()

    assert summary["turns"] == 3
    assert summary["median_total_ms"] == 1000.0
    assert summary["slowest_ms"] == 67000.0


def test_summary_counts_tools_and_failures(profile):
    _record(calls=[
        {"name": "kb", "args": {}, "ms": 1.0, "ok": True},
        {"name": "kb", "args": {}, "ms": 1.0, "ok": True},
    ])
    _record(error="timeout", calls=[])

    summary = chat_trace.summary()

    assert summary["failed"] == 1
    assert summary["by_tool"] == {"kb": 2}
    assert summary["tool_calls"] == 2


def test_an_empty_trace_summarises_to_zero(profile):
    assert chat_trace.summary() == {"turns": 0}
