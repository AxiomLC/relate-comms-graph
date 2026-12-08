"""Bench output — the JSONL `tools/*_bench.py` and `tools/mcp_eval.py` append.

**A third copy of the prune was the trigger.** `ui_log._prune` and
`chat_trace._prune` were written separately and do the same thing; adding one more
inside every bench would have made four. This is the shared rule, in one place,
so a bounded file stays bounded the same way everywhere.

  - **in `store/bench/`, not `store/profile/`** — `profile/` is runtime state the app
    reads at rest (`identity.json`, `ingested.json`, `mcp.json`, the heartbeat). Bench
    output is evidence from a developer action: nothing in the app ever reads it, and
    `search_bench.jsonl` had grown to 1.1 MB inside the folder that also holds the
    owner's identity and the MCP keys.
  - **self-pruning** — past `MAX_LINES` the oldest are dropped on the next write, so a
    file that is never rotated is still bounded. A run that appends 120 trials to a
    capped file keeps the newest 200, which is the newest ~1.7 runs: enough to read a
    failure after the fact, which is the whole point of the file.
  - **best-effort** — every failure is swallowed. A bench that cannot log still prints.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

MAX_LINES = 200
"""Rows kept per bench file. Same cap as the activity traces — a recent window, not an
archive. Each line carries full hits or a full trial, so 200 is a few hundred KB at worst."""


def bench_path(name: str) -> Path:
    """`store/bench/<name>.jsonl`. `name` is the bench's own filename, no extension."""
    from . import paths

    return paths.bench_dir() / f"{name}.jsonl"


def _prune(path: Path, *, keep: int = MAX_LINES) -> None:
    """Keep the newest `keep` rows. Runs only when the file is over the cap.

    Reading the file to count lines is cheaper than a counter that a crashed run could
    desynchronise, and it only happens once per cap.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    if len(lines) <= keep:
        return
    try:
        path.write_text("\n".join(lines[-keep:]) + "\n", encoding="utf-8")
    except OSError:
        pass


def append(name: str, rows: list[dict[str, Any]], *, keep: int = MAX_LINES) -> None:
    """Append `rows` as one JSON line each, then prune to `keep`. Never raises.

    `keep` is explicit because a bench that writes 300 trials in one run would otherwise
    prune its own output out of existence. It must be at least the run's own size for the
    run to be readable afterwards; callers pass `max(MAX_LINES, len(rows))`.
    """
    path = bench_path(name)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    except OSError:
        return  # a bench that cannot log still reports to the terminal
    _prune(path, keep=keep)


def read(name: str, limit: int = 50) -> list[dict[str, Any]]:
    """The newest `limit` rows, oldest first. A malformed line is skipped, not raised."""
    try:
        text = bench_path(name).read_text(encoding="utf-8")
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
