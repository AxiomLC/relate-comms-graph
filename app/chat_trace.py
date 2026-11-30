"""The chat's own traffic trace — what the model was asked, what it called, how long.

**Why a file and not the in-memory activity feed.** `ActivityLog` is a React array that
dies on refresh, so the chat's traffic was invisible to anything that was not watching
the screen at that moment. This is the durable record: one JSON line per turn, readable
by an agent, a human, or `tail`.

**Why it is cheap.** One `open(..., "a")` and one `write` per turn — microseconds against
a turn that takes 8–17 s on a CPU-only box. The prune runs only when the file passes
`MAX_LINES`, and it is a read + rewrite of ~40 KB. Nothing here is on the critical path:
every failure is swallowed, because a trace that breaks a chat turn is worse than no
trace.

**What a line carries.** The whole turn, so a slow answer can be attributed rather than
guessed at:

    at            ISO-8601 UTC, when the turn started
    model         the model that answered
    pinned        the tool the user pinned, or null for `-auto-`
    prompt_chars  the system prompt + history + message, in characters
    history_turns how many turns of history were sent
    tools         names of the tools the model was offered
    calls         [{name, args, ms, ok}] — one per tool actually called
    decision_ms   the first Ollama call: the model choosing and/or writing arguments
    answer_ms     the second call: the model answering from the tool result
    total_ms      the whole turn, including the tool execution
    reply_chars   length of the final answer
    error         present only when the turn failed

**`decision_ms` and `answer_ms` are the point.** The old trace recorded one `ms` for the
whole turn, which cannot tell "the model was slow to choose" from "the tool was slow" from
"the answer pass was slow" — and those have completely different fixes.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from relate_comms import paths

# **200 lines, self-pruning.** At ~1 KB a line that is ~200 KB — enough to see a session's
# shape, small enough to read in one go. The prune keeps the newest `KEEP_LINES` so the
# file never grows without bound and never has to be rotated by hand.
MAX_LINES = 200
KEEP_LINES = 200


def trace_path() -> Path:
    """Beside `identity.json`, gitignored, never committed."""
    return paths.profile_dir() / "chat.activity.jsonl"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def record(
    *,
    model: str,
    pinned: str | None,
    prompt_chars: int,
    history_turns: int,
    tools: list[str],
    calls: list[dict[str, Any]],
    decision_ms: float,
    answer_ms: float,
    total_ms: float,
    reply_chars: int,
    error: str | None = None,
) -> None:
    """Append one turn. Never raises — a trace must not break the thing it traces."""
    row: dict[str, Any] = {
        "at": _now(),
        "model": model,
        "pinned": pinned,
        "prompt_chars": prompt_chars,
        "history_turns": history_turns,
        "tools": tools,
        "calls": calls,
        "decision_ms": round(decision_ms, 1),
        "answer_ms": round(answer_ms, 1),
        "total_ms": round(total_ms, 1),
        "reply_chars": reply_chars,
    }
    if error:
        row["error"] = error[:300]

    path = trace_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        return

    _prune(path)


def _prune(path: Path) -> None:
    """Keep the newest `KEEP_LINES`. Runs only when the file is over `MAX_LINES`.

    Reading 200 lines to count them is cheaper than tracking a counter that a crash
    could desynchronise, and this runs once every 200 turns.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    if len(lines) <= MAX_LINES:
        return
    try:
        path.write_text("\n".join(lines[-KEEP_LINES:]) + "\n", encoding="utf-8")
    except OSError:
        pass


def read(limit: int = 50) -> list[dict[str, Any]]:
    """The newest `limit` turns, oldest first. A malformed line is skipped, not raised."""
    path = trace_path()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []

    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows[-limit:]


def summary(limit: int = 50) -> dict[str, Any]:
    """Aggregates over the newest `limit` turns — the shape a slow-chat question needs.

    Median rather than mean for the timings: one 67 s free-text turn would drag a mean
    somewhere useless, and the question is "what is typical".
    """
    rows = read(limit)
    if not rows:
        return {"turns": 0}

    def _median(values: list[float]) -> float:
        if not values:
            return 0.0
        ordered = sorted(values)
        middle = len(ordered) // 2
        if len(ordered) % 2:
            return ordered[middle]
        return (ordered[middle - 1] + ordered[middle]) / 2

    ok = [r for r in rows if not r.get("error")]
    tool_calls = [c for r in rows for c in r.get("calls") or []]
    by_tool: dict[str, int] = {}
    for call in tool_calls:
        by_tool[call.get("name", "?")] = by_tool.get(call.get("name", "?"), 0) + 1

    return {
        "turns": len(rows),
        "failed": len(rows) - len(ok),
        "median_total_ms": round(_median([r.get("total_ms", 0) for r in ok]), 1),
        "median_decision_ms": round(_median([r.get("decision_ms", 0) for r in ok]), 1),
        "median_answer_ms": round(_median([r.get("answer_ms", 0) for r in ok]), 1),
        "slowest_ms": round(max((r.get("total_ms", 0) for r in rows), default=0), 1),
        "tool_calls": len(tool_calls),
        "by_tool": by_tool,
        "models": sorted({r.get("model", "?") for r in rows}),
        "pinned_turns": sum(1 for r in rows if r.get("pinned")),
    }
