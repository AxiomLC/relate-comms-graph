"""The app's own action log: what the *UI* did, in a file an agent can read.

**Why a second file and not `mcp.activity.jsonl`.** That one belongs to a different
process (the MCP server) and the browser *drains* it — reading it deletes it, which is
right for a viewport that must never show a row twice and wrong for anything durable.
The UI's actions (ingest, truncate, spool delete, embed, flush) had **no record at all**:
`IngestModal.note()` and `UtilitiesModal.setEmbedLog()` are `useState`, so the log died
with the modal or the tab.

This file is the durable half. It is:

  - **append-only** — nothing here drains. A hard refresh loses nothing.
  - **self-pruning** — past `MAX_LINES` the oldest are dropped on the next write, so a
    file that is never rotated is still bounded.
  - **short** — one row is one line the viewport can render. Multi-line detail stays in
    the modal, where a human is already reading it.
  - **best-effort** — every failure is swallowed. A log that breaks an ingest is worse
    than no log.

**The flush-phase rows are the point of this module.** The Delete-embeds button once
left the store truncated, and nothing recorded the state between the rename and the
verify. `append()` is called from inside `tools.flush_embeddings` so a failure leaves
the phase it died in as the last line on disk.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

MAX_LINES = 200
"""Rows kept. Small on purpose: this is a recent-history window, not an audit archive."""

_TEXT_MAX = 300
"""Matches `mcp.activity.jsonl`: the viewport row has a fixed height."""


def activity_path() -> Path:
    """Beside `identity.json`, gitignored, never committed."""
    from . import paths

    return paths.profile_dir() / "ui.activity.jsonl"


def _prune(path: Path) -> None:
    """Drop the oldest rows once the file passes `MAX_LINES`.

    Read-then-rewrite is right here: the file is capped at 200 short lines (~40 KB), so
    the rewrite is microseconds. A tail-then-copy would need a temp file for no gain.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    if len(lines) <= MAX_LINES:
        return
    try:
        path.write_text(
            "\n".join(lines[-MAX_LINES:]) + "\n", encoding="utf-8",
        )
    except OSError:
        pass


def append(
    text: str,
    *,
    status: str = "ok",
    ms: float | None = None,
    **detail: Any,
) -> None:
    """Append one row. Never raises.

    `detail` is folded into a `detail` object rather than front-loaded into `text`:
    the viewport renders `text` alone, and an agent that needs the byte counts per phase
    reads the same line and gets them as fields.
    """
    row: dict[str, Any] = {
        "at": time.time(),
        "source": "ui",
        "text": str(text)[:_TEXT_MAX],
        "status": status,
    }
    if ms is not None:
        row["ms"] = round(ms, 1)
    if detail:
        row["detail"] = {k: v for k, v in detail.items() if v is not None}
    try:
        path = activity_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
        _prune(path)
    except OSError:
        pass


def read(limit: int = 50) -> list[dict[str, Any]]:
    """Newest last. **Never drains** — a hard refresh is not a log rotation.

    A malformed line is skipped, not raised: a half-written row from a killed process
    must not make the feed unreadable.
    """
    path = activity_path()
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


def clear() -> None:
    """Remove the file. Only for a deliberate reset; nothing in the app calls this."""
    try:
        activity_path().unlink()
    except OSError:
        pass
