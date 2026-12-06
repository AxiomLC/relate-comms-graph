"""Health, store summary, the type list, and the platform filter.

The platform filter is a **surface** setting: the UI sets it here, and every read
endpoint plus the chat inherits it. That is what makes "search only what the graph
is showing" true rather than a promise.

`platform` is the one term for the social network (telegram, messenger, email…).
It is not the export file (`export_path`) and not the user's download.
"""
from __future__ import annotations

import time

from fastapi import APIRouter
from pydantic import BaseModel

from relate_comms import kb as kb_module
from relate_comms import tools

from app.mcp import config as mcp_config

router = APIRouter(prefix="/api", tags=["system"])


class PlatformsRequest(BaseModel):
    platforms: list[str] | None = None


@router.get("/health")
def health() -> dict:
    """Is the server up, and is there a store behind it?

    Deliberately cheap: it does not open the graph. The UI calls this on load to
    decide whether to show the canvas or the "ingest something first" state.
    """
    path = tools.store_path()
    return {
        "ok": True,
        "store": str(path),
        "store_exists": path.exists(),
        "store_bytes": path.stat().st_size if path.exists() else 0,
        # **A heartbeat, not a flag.** The MCP server is a separate stdio process, so the
        # only thing it can share with this one is the filesystem: it stamps
        # `store/profile/mcp.heartbeat` on every tool call, and this reads how old that
        # stamp is. A missing or stale file reads as False — the badge must never claim
        # a client is connected when it cannot prove one is.
        "mcp_active": mcp_config.is_active(),
    }


@router.get("/activity")
def activity(since: float | None = None) -> dict:
    """Two traces, one response.

    **MCP rows drain; UI rows do not.** The MCP server is a separate process appending
    to a file, so its rows are read-and-deleted: the viewport must never show a row
    twice, and the file cannot grow. The UI's own rows (`ui.activity.jsonl`) are the
    durable record of ingest, truncate, spool delete, embed and flush — deleting them
    on read would make a hard refresh lose exactly the history an agent is asked about.

    `since` is a unix timestamp: the browser passes the last row it rendered, so the
    undrained UI file is not re-pushed on every poll. The browser still keeps its rows
    in memory; this only stops duplicates entering them.
    """
    from relate_comms import ui_log

    rows = mcp_config.drain_activity()
    for row in ui_log.read(limit=ui_log.MAX_LINES):
        if since is None or (row.get("at") or 0) > since:
            rows.append(row)
    rows.sort(key=lambda row: row.get("at") or 0)
    return {"rows": rows, "now": time.time()}


@router.get("/stats")
def stats() -> dict:
    """The evidence panel: counts, withheld aliases, non-text kinds, platforms.

    **An absent store is an empty store, not an error.** Truncate is a supported
    action and leaves no `graph.rl` behind, so a 400 here made the modal report a
    successful wipe as "truncate failed: 500" — the refresh ran after the wipe and the
    error was raised by this route, not by the truncate. `health()` already reports
    `store_exists`; this must agree with it.
    """
    try:
        return tools.evidence_counts()
    except tools.ToolError:
        # Same keys as a live answer: the evidence panel reads each one unconditionally.
        return {
            "messages": 0, "threads": 0, "correspondents": 0, "attachments": 0,
            "withheld": {}, "withheld_total": 0,
            "non_text": {}, "non_text_total": 0, "platforms": {},
        }


@router.get("/selfcheck")
def selfcheck() -> dict:
    """The boot self-check, for the page's own boot log.

    **Runs the checks, does not read a file.** The page may load before `start.bat`'s
    run has finished, and a stale file would show yesterday's answer as today's. The
    whole suite is ~3 s, most of it importing the app, which has already happened by
    the time this route answers.

    A crash inside the checker returns a report with one failed check rather than a
    500 — the boot log must always have something to draw.
    """
    try:
        from scripts.selfcheck import run

        report = run()
        return {
            "ok": report.ok,
            "ms": report.ms,
            "started": report.started,
            "checks": [
                {
                    "id": c.id, "title": c.title, "severity": c.severity,
                    "ok": c.ok, "detail": c.detail, "ms": c.ms,
                    "source": c.source, "why": c.why,
                }
                for c in report.checks
            ],
        }
    except Exception as exc:  # noqa: BLE001 - the log must always render
        return {
            "ok": False,
            "ms": 0,
            "started": "",
            "checks": [{
                "id": "selfcheck", "title": "Self-check", "severity": "critical",
                "ok": False, "detail": f"crashed: {type(exc).__name__}: {exc}", "ms": 0,
            }],
        }


@router.get("/kb")
def kb() -> dict:
    """The whole Knowledge Base, for the KB modal.

    **This is not the tool.** `tools.kb(section=…)` returns one document, because a model
    must never be handed the whole spec — it would blow the context and the model would
    answer from a truncated copy. A human reading a modal wants all of them, so this
    returns every section with its `doc` and no `section` argument.

    Same data, different truncation. Do not "simplify" the two into one path.
    """
    payload = tools.kb()
    payload["app_sections"] = [
        {**entry, "doc": entry["doc"]} for entry in kb_module.SECTIONS
    ]
    return payload


@router.get("/types")
def types() -> dict:
    """Node and edge types that actually hold data, with counts."""
    return tools.types_present()


@router.get("/platforms")
def platforms() -> dict:
    """Every platform in the store, with counts, plus the active filter.

    Deliberately **unfiltered**: the Utilities sub-modal (Canvas → Utility) has to list a
    platform the user has hidden, or they could never turn it back on.
    """
    counts = tools.evidence_counts()["platforms"]
    active = tools.active_platforms()

    # Every known platform is listed, including ones with no adapter yet, so the
    # modal can say "not built" instead of the platform appearing to not exist.
    # A platform with zero rows is still listed: it is a fact about the store.
    rows = [
        {
            "platform": platform,
            "count": counts.get(platform, 0),
            "built": platform not in tools.PLANNED_PLATFORMS,
        }
        for platform in tools.KNOWN_PLATFORMS
    ]
    # Anything in the store that is not in the known list (a future adapter) is
    # appended rather than dropped — the modal must be able to show it.
    for platform, count in counts.items():
        if platform not in tools.KNOWN_PLATFORMS:
            rows.append({"platform": platform, "count": count, "built": True})

    return {
        "platforms": rows,
        "active": active,
        "filtered": active is not None,
    }


@router.post("/platforms")
def set_platforms(request: PlatformsRequest) -> dict:
    """Apply the platform filter. `null` clears it; `[]` hides everything."""
    tools.configure_platforms(request.platforms)
    return platforms()
