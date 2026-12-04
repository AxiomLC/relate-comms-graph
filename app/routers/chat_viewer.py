"""What the Viewer would show for a turn's tool calls — the log's view of `ChatPanel`.

**Why this is a server module and not just the log's business.** `ChatPanel.collectHits`
decides which tool results become rows in the Viewer's `results` state, and `ResultRow`
decides whether a row can be opened. Both live in the browser, where nothing records
them. A turn can therefore return ten hits, push zero rows, and the trace would say the
tool succeeded — the round-trip to the Viewer is the one thing the user watched fail and
the log could not see.

This mirrors that rule. It is a *duplicate* rather than a shared implementation because
the two runtimes cannot share one: the browser rule is in JSX, this is Python. The
duplication is contained — two field names, one tool name — and `tests/test_chat_trace.py`
holds the pair together by asserting the same cases both sides are documented against.

**Mirroring is not identical, and the difference is stated.** `ResultRow` opens a row
with no `thread_key` as a *message* (`row.key`); a `run_cypher` row that carries neither
opens nothing. `openable` below reports the same, so a row counted here but not openable
there is visible rather than hidden.
"""
from __future__ import annotations

from typing import Any

from relate_comms import tools

# Mirrors `collectHits` in `ChatPanel.jsx`: `search_*` return `hits`, `run_cypher` and the
# templates return `rows` and only rows with an identity are shown. Anything else — a
# count, a KB section, a thread arc — is already in the reply text and is not a pane row.
#
# **`run_cypher_template` is here because a template result is a real result.** It was missing, and
# the cost was invisible: `find_entity` returned `Sofia` with `key: place:sofia` and the
# pane stayed empty, so a template turn looked like "the tool found nothing" when the tool
# had found the node. The bench caught it because it reports through this function.
ROW_TOOLS = ("search_vector", "search_fulltext", "run_cypher", "run_cypher_template")


def viewer_rows(tool_calls: list[dict[str, Any]]) -> dict[str, Any]:
    """`{row, count, keys, openable}` for the turn — what the Viewer's results pane got.

    `row` is the boolean the pane branches on: a truthy row means the Viewer was pushed
    into `kind: "results"`. A turn where the tool returned hits but `row` is false is a
    hit the user never saw.
    """
    rows: list[dict[str, Any]] = []
    for call in tool_calls or []:
        name = call.get("name", "")
        result = call.get("result")
        if name not in ROW_TOOLS or not isinstance(result, dict):
            continue
        # **Read the uniform shape, not `hits`/`rows`.** Measured by eye and kept honest by
        # `result_sections`: nodes first, then messages, which is what the Viewer draws. A
        # template row and a search hit are now the same thing here — both arrive in a section.
        # **Openable only.** A section can carry a row that opens nothing (a bare aggregate in
        # a `run_cypher` result), and the Viewer must not draw a row its own `ResultRow` cannot
        # open. `_identity` is the same rule that check uses, so filtering here is what keeps
        # "counted here" and "openable there" the same set.
        sections = tools.result_sections(result)
        rows.extend(
            r for r in sections["nodes"] + sections["messages"]
            if _identity(r)
        )

    keys: list[str] = []
    openable = 0
    for row in rows:
        key = _identity(row)
        if key:
            keys.append(key)
            openable += 1

    return {
        "row": bool(rows),
        "count": len(rows),
        "keys": keys[:5],
        "openable": openable,
    }


def _identity(row: dict[str, Any]) -> str | None:
    """The node `ResultRow` would open from this row, or `None` for a dead row.

    A hit with a `thread_key` opens its Thread even though its own key is a message —
    that is the documented behaviour, and it is why a `search_*` row is always openable.
    """
    if row.get("thread_key"):
        return str(row["thread_key"])
    if row.get("platform") and row.get("chat_id"):
        return f"{row['platform']}:{row['chat_id']}"
    if row.get("key") or row.get("id"):
        return str(row.get("key") or row.get("id"))
    return None
