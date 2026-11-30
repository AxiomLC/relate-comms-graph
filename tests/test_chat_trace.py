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


# ---------------------------------------------- seeing the turn, not its duration


def _hits(n: int, top: float = 0.7237) -> dict:
    """A `search_vector` result. Scores descend, as the tool returns them."""
    return {
        "query": "Boberry Strategic",
        "mode": "vector",
        "hits": [
            {
                "key": f"email:m{i}",
                "thread_key": f"email:m{i}",
                "platform": "email",
                "snippet": "…",
                "score": round(top - i * 0.002, 4),
            }
            for i in range(n)
        ],
        "count": n,
        "truncated": False,
    }


def test_a_call_records_how_many_rows_came_back(profile):
    """**The bug this was added for.** A turn reported "nothing found" while
    `search_vector` had returned ten hits, and the log could not say which. It stored
    name/args/ms/ok and nothing about the result, so the turn had to be re-run by hand.
    """
    summary = chat_trace.call_summary(_hits(10))

    assert summary["n"] == 10
    assert summary["field"] == "hits"
    assert summary["top_score"] == 0.7237
    # The band is flat, which is the actual finding: rank order carried no signal.
    assert summary["low_score"] < 0.71


def test_an_empty_result_is_recorded_as_zero_not_omitted(profile):
    """`n: 0` is the evidence. An absent field reads the same as "old build"."""
    empty = {"query": "x", "mode": "vector", "hits": [], "count": 0}

    assert chat_trace.call_summary(empty)["n"] == 0


def test_a_tool_error_is_recorded_as_a_zero_with_the_reason(profile):
    summary = chat_trace.call_summary({"error": "tool 'search_vector' is not available"})

    assert summary["n"] == 0
    assert "not available" in summary["result_error"]


def test_cypher_rows_are_counted_like_hits(profile):
    summary = chat_trace.call_summary(
        {"query": "MATCH (n) RETURN n", "rows": [{"n": 1}, {"n": 2}], "count": 2}
    )

    assert summary["n"] == 2
    assert summary["field"] == "rows"


def test_the_keys_that_could_open_a_thread_are_kept(profile):
    """A key is what `/api/thread/{key}` accepts — the only proof a hit was openable."""
    keys = chat_trace.key_summary(_hits(10))["keys"]

    assert keys[0] == "email:m0"
    assert len(keys) == 5  # an identification, not a copy of the result


def test_the_reply_is_stored_whole_so_a_denial_can_be_read(profile):
    """`reply_chars: 281` cannot show that the answer contradicted ten hits."""
    denial = "I could not find anything about that in your messages."
    _record(reply=denial, reply_chars=len(denial))

    assert chat_trace.read()[0]["reply"] == denial


def test_a_runaway_reply_is_clipped_with_the_loss_stated(profile):
    long = "x" * (chat_trace.MAX_REPLY_CHARS + 500)
    _record(reply=long, reply_chars=len(long))

    stored = chat_trace.read()[0]["reply"]
    assert len(stored) < len(long)
    # Truncation stated, never silent — the same rule the tools follow.
    assert stored.endswith("[+500 chars]")


def test_the_answer_pass_prompt_size_is_recorded(profile):
    _record(answer_chars=9100)

    assert chat_trace.read()[0]["answer_chars"] == 9100


def test_the_viewer_row_is_recorded_even_when_it_is_false(profile):
    """The round-trip is the thing the user watches fail. `false` is the evidence."""
    from app.routers import chat_viewer

    viewer = chat_viewer.viewer_rows(
        [{"name": "kb", "result": {"stats": {"messages": 3}}}]
    )
    _record(viewer=viewer)

    assert chat_trace.read()[0]["viewer"] == {
        "row": False, "count": 0, "keys": [], "openable": 0,
    }


def test_the_summary_counts_turns_where_hits_were_ignored(profile):
    """The headline number: hits returned *and* pushed to the Viewer."""
    _record(calls=[{"name": "search_vector", "n": 10, "ok": True}],
            viewer={"row": True, "count": 10, "keys": [], "openable": 10})
    _record(calls=[{"name": "search_vector", "n": 10, "ok": True}],
            viewer={"row": False, "count": 0, "keys": [], "openable": 0})
    _record(calls=[{"name": "kb", "n": 0, "ok": True}],
            viewer={"row": False, "count": 0, "keys": [], "openable": 0})

    summary = chat_trace.summary()

    assert summary["turns_with_hits"] == 2
    assert summary["turns_with_viewer_rows"] == 1


# ------------------------------------------------- the mirror of `collectHits`


def test_hits_become_viewer_rows():
    """Mirrors `ChatPanel.collectHits`: `hits` is a row list, `rows` only for cypher."""
    from app.routers import chat_viewer

    viewer = chat_viewer.viewer_rows([
        {"name": "search_vector", "result": _hits(3)},
        {"name": "kb", "result": {"stats": {"messages": 3}}},
    ])

    assert viewer["row"] is True
    assert viewer["count"] == 3
    assert viewer["openable"] == 3


def test_a_cypher_row_with_no_identity_is_not_a_viewer_row():
    """`ResultRow` cannot open a row with neither `key` nor `id`, so neither can this."""
    from app.routers import chat_viewer

    viewer = chat_viewer.viewer_rows([
        {"name": "run_cypher", "result": {"rows": [{"count": 3}, {"key": "person:1"}]}},
    ])

    assert viewer["count"] == 1
    assert viewer["keys"] == ["person:1"]


def test_a_hit_with_only_a_thread_key_is_openable():
    """A body hit is a *message* but opens its thread — the documented behaviour."""
    from app.routers import chat_viewer

    viewer = chat_viewer.viewer_rows([
        {"name": "search_fulltext", "result": {"hits": [
            {"key": "telegram:1:99", "thread_key": "telegram:1", "platform": "telegram"},
        ]}},
    ])

    assert viewer["keys"] == ["telegram:1"]
    assert viewer["openable"] == 1
