"""Search: the search bar, and raw Cypher for the transparency panel.

`mode` is explicit because the three are different promises:

- `fulltext` — BM25 over bodies. **The default.** Ranked, indexed, milliseconds.
  Word matching, not substring: `"graf"` does not match `"grafana"`.
- `vector`   — semantic. Needs an embed pass; raises a message the UI turns into
  the yellow "run embeds" warning.
- `cypher`   — whatever the user typed, refused if it would write.

`substring` is kept as an alias for `fulltext` so an old client does not 400.
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from relate_comms import tools

router = APIRouter(prefix="/api", tags=["search"])


class SearchRequest(BaseModel):
    query: str = Field(min_length=1)
    mode: Literal["fulltext", "vector", "cypher", "substring"] = "fulltext"
    limit: int = Field(default=20, ge=1, le=500)
    platform: str | None = None
    thread_key: str | None = None
    params: dict[str, Any] | None = None


class QueryRequest(BaseModel):
    """One template id and its slot values, from the search bar's Cypher picker."""

    template: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)


@router.get("/templates")
def templates() -> dict:
    """The 20 pre-written queries, for the Cypher-mode picker in the search bar.

    **The same list `run_query` gives the chat**, so a user and a model can ask the graph
    the same questions. Exposed over HTTP because the picker needs it on load, and hand-
    writing 20 entries in JSX would be a second copy to drift.

    Each entry carries its `slots`, which is what lets the picker show the form to fill in
    rather than making the user remember argument names.
    """
    from relate_comms import query as query_module

    return query_module.list_templates()


@router.post("/search/query")
def search_query(request: QueryRequest) -> dict:
    """Run one pre-written template with the user's slots — the search bar's Cypher picker.

    **The same path the chat takes.** `run_query` validates the slots and the thread key
    before anything runs, so the picker cannot send a query that returns 0 rows for a
    spelling mistake without saying which spelling was wrong.
    """
    from relate_comms import query as query_module
    from relate_comms.templates import TemplateError

    try:
        return query_module.run_query(request.template, request.params)
    except TemplateError as exc:
        raise tools.ToolError(str(exc)) from exc


@router.post("/search")
def search(request: SearchRequest) -> dict:
    """Run a search and return rows for the Viewer's `results` state.

    The response always carries the query that ran, so the UI can show it. That is
    the transparency panel: the user sees exactly what was asked of the graph.
    """
    if request.mode == "cypher":
        return tools.run_cypher(request.query, request.params, limit=request.limit)
    if request.mode == "vector":
        return tools.search_vector(
            request.query, limit=request.limit, platform=request.platform,
        )
    # `fulltext`, and `substring` as a legacy alias.
    return tools.search_fulltext(
        request.query, limit=request.limit, platform=request.platform,
    )


@router.get("/embed/status")
def embed_status() -> dict:
    """How much of the store has vectors. Drives the warning and the progress bar."""
    return tools.embed_status()


class EmbedRequest(BaseModel):
    limit: int = Field(default=5000, ge=1, le=200_000)
    write_enabled: bool = False


@router.post("/embed/flush")
def flush_embeds(request: EmbedRequest) -> dict:
    """Delete every vector and reclaim the disk. Destructive.

    Rewrites the store rather than nulling a property: measured on this engine,
    `SET m.emb = null` frees nothing and `DROP INDEX` frees nothing. Only a fresh
    write reclaims. Measured 64.7 MB -> 3.6 MB in 1.9 s on the live store.

    **The step-by-step record is written by `tools.flush_embeddings` itself**, not here:
    the failure this button once caused was a truncated store, and the only useful
    evidence is the phase it died in, which this route never sees.
    """
    return tools.flush_embeddings(
        write_enabled=request.write_enabled, confirm=True,
    )


@router.post("/embed")
def embed(request: EmbedRequest) -> dict:
    """Embed one batch of everything that has no vector yet: messages **and nodes**.

    The UI calls this repeatedly until `done` is true, so a long backfill shows
    progress and can be stopped between batches. Deliberately **not** part of
    ingest: measured at ~3-42 msg/s depending on body length, so a large store is
    hours of work that must not block an ingest.

    **Node embeds were never wired here.** `tools.embed_profiles` existed from 2026-12-02 and
    only ever ran from a script, so an owner who pressed Embed got message vectors and no node
    vectors — the entity/Correspondent/Thread vectors were shipped only if someone had run the
    pass by hand. Both are done in one call now, and `done` is true only when *both* are.

    Order matters: messages first, because they are the bulk and the longest job; the UI's
    progress bar should not sit at 0% through 2,000 node embeds. A failure in the node pass does
    not lose the message work — each pass commits before the next starts.
    """
    messages = tools.embed_messages(
        limit=request.limit, write_enabled=request.write_enabled,
    )
    profiles = tools.embed_profiles(
        limit=request.limit, write_enabled=request.write_enabled,
    )
    # One row per batch, not per message: the viewport shows the run's shape, and the
    # modal already prints the per-batch detail. A batch that embeds nothing is not a
    # row — the loop calls this until `done`, and empty tails would drown the feed.
    if messages["embedded"] or profiles["embedded"] or messages["skipped"]:
        from relate_comms import ui_log

        left = messages["remaining"] + profiles["remaining"]
        ui_log.append(
            f"embed · {messages['embedded']} msgs, {profiles['embedded']} nodes"
            + (f" · {left} left" if left else " · complete"),
            embedded=messages["embedded"], nodes=profiles["embedded"],
            remaining=left,
        )
    return {
        # Message keys keep their old names so a stale client still reads them.
        "embedded": messages["embedded"],
        "skipped": messages["skipped"],
        "remaining": messages["remaining"],
        # The node pass, named explicitly rather than folded in — a caller that sees
        # "embedded: 0" deserves to know whether nodes were done too.
        "nodes_embedded": profiles["embedded"],
        "nodes_embedded_correspondents": profiles["embedded_correspondents"],
        "nodes_embedded_threads": profiles["embedded_threads"],
        "nodes_embedded_entities": profiles["embedded_entities"],
        "nodes_remaining": profiles["remaining"],
        "done": messages["done"] and profiles["done"],
    }
