"""The tool layer — one definition, three surfaces.

Every capability the app can perform is a plain function here. Nothing in this
package imports FastAPI, MCP, or an LLM SDK. That is deliberate:

    app/mcp/     binds these -> MCP tools
    app/chat/    binds these -> local LLM function calls
    app/routers/ binds these -> HTTP for the UI

so the UI, the local model and MCP cannot drift apart. If a tool works from the
chat box it works over MCP, because it is the same function.

WRITE SAFETY (user toggle, not an architectural restriction)
------------------------------------------------------------
Read tools are always available. Mutating tools are tagged `WRITE` and are
refused unless the caller has been granted write access. The UI exposes that as
a toggle; MCP has its own separate toggle. `prune` is `DESTRUCTIVE` and also
requires write access, so a user who enabled write for ingest still cannot have
a model delete spool files accidentally.

TOOL CONTRACT
-------------
Each tool: plain callable, JSON-serialisable args and return value, docstring
that doubles as the LLM tool description. No exceptions escaping as anything
other than ToolError, so a model gets a readable failure instead of a traceback.

`write_enabled` is a keyword-only argument on every mutating tool and is
**excluded from the derived schema** — it is the surface's toggle, not something
a model may set for itself. `confirm` is *not* excluded: a model is expected to
pass it deliberately for `prune_spool`, and the docstring says so.

WHAT IS IMPLEMENTED (2026-12-07)
--------------------------------
READ   graph_slice, viewer_node, search_fulltext, search_vector,
       embed_query, embed_status, kb, run_cypher, run_cypher_template
WRITE  ingest, verify_ingest, embed_messages, embed_profiles
DESTR. prune_spool, delete_spool, truncate_store, flush_embeddings

INTERNAL (functions, NOT tools): thread_arc, message_view (the UI routes call these;
agents use viewer_node), screen_body (the embed gate), types_present, evidence_counts
(UI panels + the KB).

NOT IMPLEMENTED, AND DELIBERATELY NOT REGISTERED
------------------------------------------------
    semantic_search, hybrid_search   no vector index exists in the store and no
                                     embeddings are written; registering a tool
                                     that always fails burns a model turn
    person_profile, who_did_i_talk_to  `Person` and `SENT` have zero rows
                                     (TECHREADME.md §4) — the queries would return
                                     nothing and look like a bug in the tool

TOGGLE MODEL — views filter, queries do not
---------------------------------------------------
The store is always whole. UI node/edge toggles are a VIEW concern: they decide
what a drawing shows, never what a query can reach.

  UI graph canvas   toggles hide nodes/edges from this drawing  (client-side)
  UI search         optional filter on the one query being run  (query-time WHERE)
  UI chat agent     may ask for the whole graph or any subset   (its choice)
  MCP agent         same                                        (its choice)

Therefore NO tool may take the current toggles as an implicit input. Slicing is
always an explicit argument, defaulting to everything:

  graph_slice(node_types=None, edge_types=None, limit=2000)
    node_types=None means "every type the canvas draws" - not "none" and not
    "whatever the UI has on". A hidden UI toggle silently narrowing an agent's
    view is the failure mode nobody catches in a demo.

TRUNCATION IS NEVER SILENT. A slice that hits `limit` must return the count it
returned plus `truncated: true`, or an agent will report "you have 2000 messages"
when the store holds 1215 or 25000.
"""
from __future__ import annotations

import inspect
import os
import re
import time
import types
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Literal, Union, get_args, get_origin, get_type_hints

from . import canon, extract, paths
from .writer import _ENTITY_WRITE_KINDS as _WRITER_KINDS

# The store labels that can actually reach the store: written by `write_entities` AND
# producible by the extractor. `product` is in the writer's table but nothing claims a
# product span while `extract.PRODUCT_ENABLED` is off, so advertising `MENTIONS_PRODUCT`
# would offer an edge that can never hold a row — the same lie as a toggle that draws
# nothing.
_WRITTEN_ENTITY_LABELS: tuple[str, ...] = tuple(
    _WRITER_KINDS[kind]
    for kind in canon.KINDS
    if kind in _WRITER_KINDS
    and (kind != "product" or extract.PRODUCT_ENABLED)
)


class Access(str, Enum):
    READ = "read"              # always allowed
    WRITE = "write"            # needs the surface's write toggle
    DESTRUCTIVE = "destructive"  # needs write AND an explicit confirm argument


class ToolError(Exception):
    """A tool failed in a way the caller should see and can act on."""


@dataclass(frozen=True)
class Tool:
    name: str
    fn: Callable[..., Any]
    access: Access
    description: str

    @property
    def schema(self) -> dict[str, Any]:
        """Derived from the signature, in the shape Ollama and MCP both accept."""
        return _schema_from_signature(self.fn)


REGISTRY: dict[str, Tool] = {}


def register(tool: Tool) -> None:
    if tool.name in REGISTRY:
        raise ValueError(f"tool already registered: {tool.name}")
    REGISTRY[tool.name] = tool


def require(access: Access, *, write_enabled: bool, confirmed: bool = False) -> None:
    """Gate a call. Raises ToolError with a message a model can act on."""
    if access is Access.READ:
        return
    if not write_enabled:
        raise ToolError(
            f"write access is disabled for this surface; enable it to use {access.value} tools"
        )
    if access is Access.DESTRUCTIVE and not confirmed:
        raise ToolError(
            "destructive tool requires confirm=true; it will not run on a model's initiative alone"
        )


# ------------------------------------------------------------------ the store

_STORE: Path | None = None


def configure(*, store: str | Path | None = None) -> None:
    """Point the tool layer at a store. `None` restores `paths.store_path()`.

    A module-level override rather than a `store` argument on every tool: a store
    path in the schema is one more thing a model can get wrong, and there is only
    ever one store.
    """
    global _STORE
    _STORE = Path(store) if store else None


def store_path() -> Path:
    return _STORE or paths.store_path()


# ------------------------------------------------------------- source filter

# The platforms the UI can toggle. A platform is not a node type: hiding `telegram`
# must remove Telegram threads, their correspondents AND their messages, which a
# node-type filter cannot express.
#
# This is the declared set, not the observed set. A platform with no adapter yet
# stays listed so the UI can show it as "not built" rather than silently omitting
# it — and so adding the adapter needs no change here.
KNOWN_PLATFORMS: tuple[str, ...] = (
    "messenger", "telegram", "linkedin", "email", "outlook", "whatsapp", "sms",
)

# Platforms with no adapter yet. Listed in the UI as "not built", never offered as
# something to ingest. Adding the adapter means deleting the entry here — and the
# mirrored `PLANNED_PLATFORMS` set in `app/ui/src/components/GraphCanvas.jsx`.
PLANNED_PLATFORMS: tuple[str, ...] = ()

# `None` means "no filter" — every platform. An empty list means "nothing", which
# is a legitimate state (the user unticked everything) and must not silently become
# "everything".
_PLATFORMS: list[str] | None = None


def configure_platforms(platforms: Sequence[str] | None) -> None:
    """Restrict every read tool to these platforms. `None` clears the filter.

    This is a **surface** setting, like `write_enabled`: the UI sets it from the
    Utilities sub-modal (Canvas → Utility) and the chat inherits it, so "search only what
    is on the graph"
    is true rather than aspirational. It is deliberately not a tool argument — a
    model must not be able to widen or narrow what the user is looking at.

    Note this contradicts `TECHREADME.md` §5 ("UI state must never narrow an
    agent's query"). The author overrode that for the platform filter on
    2026-11-16: the graph and the search must agree, or a hit appears for a node
    that is not drawn.
    """
    global _PLATFORMS
    if platforms is None:
        _PLATFORMS = None
        return
    cleaned = [str(p).strip().lower() for p in platforms if str(p).strip()]
    _PLATFORMS = cleaned


def active_platforms() -> list[str] | None:
    """The current filter, or `None` for unfiltered."""
    return list(_PLATFORMS) if _PLATFORMS is not None else None


def _platform_clause(alias: str, params: dict[str, Any]) -> str:
    """A Cypher predicate for the active platform filter, or `""`.

    `alias` is the variable the platform property lives on. The parameter is always
    named `$platforms`, so a caller can add the clause to any MATCH without
    inventing a name.

    **A Correspondent is tested against `platforms`, not `platform`.** A merged node
    keeps one `platform` (the first by date) and lists the rest in `platforms`;
    testing the single string would hide it whenever the user filtered by any
    platform but the first. Every other node type has only `platform`, so the
    predicate falls back to it — `coalesce` makes one clause serve both.
    """
    if _PLATFORMS is None:
        return ""
    params["platforms"] = list(_PLATFORMS)
    return (f"ANY(p IN $platforms "
            f"    WHERE p IN coalesce({alias}.platforms, [{alias}.platform]))")


# Relate is **single-writer**, and a reader still takes a lock. Two surfaces touching
# the store at once therefore collide: the app holds a connection while an MCP ingest
# tries to open it, and the loser gets `storage locked`. That is not a bug to fix in the
# engine — it is a fact about the engine — so the tool layer waits it out.
#
# Measured: the app's own reads hold the lock for a few milliseconds, so a short retry
# clears almost every collision. A long ingest is the case that does not, and that is
# what the message below is for.
_LOCK_RETRY_SECONDS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.2)


def _is_lock_error(exc: BaseException) -> bool:
    return "storage locked" in str(exc).lower()


def _connect(*, read_only: bool = True) -> Any:
    path = store_path()
    if not path.exists():
        raise ToolError(
            f"no store at {path}; run `python -m relate_comms ingest` first"
        )

    import relate

    last: Exception | None = None
    for delay in (0.0, *_LOCK_RETRY_SECONDS):
        if delay:
            time.sleep(delay)
        try:
            return relate.connect(str(path), read_only=read_only)
        except Exception as exc:  # noqa: BLE001 - inspected below
            if not _is_lock_error(exc):
                raise ToolError(
                    f"cannot open store {path}: {type(exc).__name__}: {exc}"
                ) from exc
            last = exc

    # Still locked after ~2.75 s. Say what is happening and what to do, because the raw
    # engine message (`storage locked: \\?\C:\...`) tells a user nothing.
    raise ToolError(
        "the store is busy: another surface is writing to it. Relate allows one writer, "
        "so an ingest and the app cannot both hold it. Wait for the other operation to "
        "finish and try again — the graph is unchanged."
    ) from last


@contextmanager
def _session(*, read_only: bool = True) -> Iterator[Any]:
    """One connection per tool call.

    Opening the 19 MB store costs ~120 ms, so a connection per *query* made
    `graph_slice` take 1.2 s. A connection per *call* is the right unit: the
    cursor never outlives the tool, so no surface can read another's stale result
    set, and a multi-query tool pays the open once.
    """
    conn = _connect(read_only=read_only)
    try:
        yield conn
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001 - closing must never mask the real error
            pass


# ----------------------------------------------------------- timing (UI only)
#
# Every read tool may return a `timings` dict, and ONLY the Activity feed renders it.
# The keys name the **boundary** the time was spent crossing, because those are the only
# splits that are measured rather than invented:
#
#   embed   Ollama, a different process on loopback
#   vector  a Relate vector index search
#   bm25    a Relate full-text index search
#   cypher  the rest of the statement, on Relate
#   graph   node + edge reads (`graph_slice`)
#   open    opening the store file (~120 ms, and often 90% of a fast call)
#
# **Never split further than these.** "the vector leg took 4 ms, the RRF 1 ms" is not
# something a cursor can report; a number invented there would be a lie in the one place
# the demo points at. Times inside one `_fetch` stay in one key.
#
# Stripped at the MCP and chat boundaries (`_strip_timings`): a model reading its own
# latency pays tokens for it and can do nothing with the fact.
TIMINGS_KEY = "timings"

_clock = time.perf_counter


def _ms(started: float) -> float:
    """Elapsed milliseconds since a `_clock()` mark, to 0.1 ms."""
    return round((_clock() - started) * 1000, 1)


def _embed_keep_alive() -> str:
    """How long Ollama keeps the embedder resident, from `models.EMBED_KEEP_ALIVE`.

    Read through a function rather than imported at module scope so a test can set the
    constant without reloading the module, and so the fallback is explicit: a models
    module from a checkout that predates this key still embeds, just with `5m`.
    """
    from . import models

    return getattr(models, "EMBED_KEEP_ALIVE", models.KEEP_ALIVE)


@contextmanager
def _timed_session(
    timings: dict[str, float] | None, *, read_only: bool = True,
) -> Iterator[Any]:
    """`_session`, recording how long the store open took into `timings["open"]`.

    **`open` is the one number a tool cannot measure around itself.** Opening the store is
    ~120 ms and happens inside `_session` before the tool body runs, so a tool that timed
    only its own `_fetch` calls would report 9 ms while the user waited 130 — the exact
    reading this feed exists to prevent. Measured 2026-12-08: on `run_cypher` the open was
    93% of the wall time.

    `timings=None` behaves exactly like `_session`, for the callers that do not report.
    """
    if timings is None:
        with _session(read_only=read_only) as conn:
            yield conn
        return
    opened = _clock()
    with _session(read_only=read_only) as conn:
        timings["open"] = _ms(opened)
        yield conn


def _strip_timings(result: Any) -> Any:
    """Drop `timings` from a tool result — the MCP and chat surfaces call this.

    A shallow copy, not an in-place `pop`: the result may be a dict the tool already
    handed back to a caller that wanted the numbers (the UI path), and mutating it here
    would remove them from a row already being rendered.
    """
    if isinstance(result, dict) and TIMINGS_KEY in result:
        return {k: v for k, v in result.items() if k != TIMINGS_KEY}
    return result


def _fetch(conn: Any, cypher: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Run one statement on an open connection and return plain dicts."""
    try:
        cur = conn.cursor()
        cur.execute(cypher, params or {})
        return [dict(row) for row in cur.fetchall()]
    except ToolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ToolError(f"query failed: {type(exc).__name__}: {exc}") from exc


def _scalar(conn: Any, cypher: str, params: dict[str, Any] | None = None) -> Any:
    rows = _fetch(conn, cypher, params)
    return next(iter(rows[0].values())) if rows else None


# ------------------------------------------------------------------- schema

# Never shown to a model: the surface's own toggles, not model-settable arguments.
# `sources` is here for the same reason as `write_enabled` — it is the UI's state,
# and a model that could set it would be able to answer from data the user hid.
# `extra_results` is a caller-supplied list of already-fetched `IngestResult` objects.
# A model must never be able to inject rows, so it is hidden like the surface toggles.
_HIDDEN_PARAMS = frozenset({"write_enabled", "platforms", "extra_results"})


def _json_type(annotation: Any) -> dict[str, Any]:
    """Python annotation -> JSON Schema fragment. Unknown types become `{}`."""
    if annotation is inspect.Parameter.empty or annotation is Any:
        return {}

    origin = get_origin(annotation)
    if origin is Union or origin is types.UnionType:
        args = [a for a in get_args(annotation) if a is not type(None)]
        if len(args) == 1:
            return _json_type(args[0])
        return {"anyOf": [_json_type(a) for a in args]}

    if origin is Literal:
        return {"enum": list(get_args(annotation))}

    if origin in (list, tuple, set, frozenset) or origin is Sequence:
        args = get_args(annotation)
        item = _json_type(args[0]) if args else {}
        return {"type": "array", "items": item} if item else {"type": "array"}

    if origin is dict or annotation is dict:
        return {"type": "object"}
    # `bool` before `int`: they are distinct types, but the order documents intent.
    if annotation is bool:
        return {"type": "boolean"}
    if annotation is int:
        return {"type": "integer"}
    if annotation is float:
        return {"type": "number"}
    if annotation is str:
        return {"type": "string"}
    return {}


def _schema_from_signature(fn: Callable[..., Any]) -> dict[str, Any]:
    hints = get_type_hints(fn)
    signature = inspect.signature(fn)
    properties: dict[str, Any] = {}
    required: list[str] = []

    for name, param in signature.parameters.items():
        if name in _HIDDEN_PARAMS:
            continue
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        prop = _json_type(hints.get(name, param.annotation))
        if param.default is inspect.Parameter.empty:
            required.append(name)
        elif param.default is not None:
            prop = {**prop, "default": param.default}
        properties[name] = prop

    # **A wrapper may describe a parameter the signature cannot.** `run_cypher_template` takes
    # `params: dict[str, Any]`, which produces `"params": {}` — no keys, no types, no hint. A
    # model handed that picks the right template and sends `{}`. The wrapper carries
    # `__schema_override__` naming the slots, and it is merged over the derived properties.
    overrides = getattr(fn, "__schema_override__", None) or {}
    for key, prop in overrides.items():
        if key in properties:
            properties[key] = {**properties[key], **prop}

    # **A value list that cannot be resolved at import time.** `kb`'s section ids live in
    # `kb.py`, which imports this module, so naming them here would be circular. The
    # callable is invoked on first schema read, which is always after imports finish.
    enum_source = getattr(fn, "__schema_enum__", None)
    if callable(enum_source):
        try:
            for key, prop in enum_source().items():
                if key in properties:
                    properties[key] = {**properties[key], **prop}
        except Exception:  # noqa: BLE001 - a missing enum is a worse prompt, not an error
            pass

    return {
        "name": fn.__name__,
        "description": (fn.__doc__ or "").strip(),
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": required,
        },
    }


# ------------------------------------------------------------------ helpers

def _clamp(value: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = low
    return max(low, min(number, high))


def _iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ToolError(f"not an ISO-8601 date: {value!r}") from exc
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _snippet(body: str, needle: str, width: int = 160) -> str:
    """A window around the first match, with ellipses. Never the whole body."""
    if not body:
        return ""
    index = body.lower().find(needle.lower())
    if index < 0:
        text = body[:width]
        return text + ("…" if len(body) > width else "")
    start = max(0, index - width // 3)
    end = min(len(body), start + width)
    text = body[start:end].replace("\n", " ")
    return ("…" if start else "") + text + ("…" if end < len(body) else "")


# --------------------------------------------------------------- read tools

# The canvas draws these and nothing else (UI-Cytoscape.md §3): 955 threads is
# drawable, 12,499 messages is not. Asking for `Message` is explicit, never default.
#
# **`Place` is the first extracted kind to be drawn.** The other three (Person,
# Organization, Product) are still queryable-but-not-drawn: they have zero rows until
# their extractors land, and a kind with no rows in the default set would only cost a
# query per load. `Place` has 21 rows in the live store, so it earns its slot.
#
# Adding a kind here also makes its `MENTIONS_<KIND>` edges returnable — `graph_slice`
# only keeps an edge whose BOTH endpoints are drawn, so a caller asking for
# `node_types=["Place"]` alone still gets 0 edges. Threads must be requested too.
#
# They are in `_NODE_QUERIES` so a caller can ask for them explicitly and so the
# queries exist before the writer that fills them.
DRAWABLE_NODE_TYPES: tuple[str, ...] = (
    "Thread", "Correspondent", *_WRITTEN_ENTITY_LABELS,
)

# The four kinds a body-entity extractor will produce. One shape, one query, one
# alias — the only thing that differs is the label. `Correspondent` is deliberately
# not in this set: it is written by ingest, not extracted, and it has its own query
# because `thread_count` is counted through `WITH`.
#
# Derived from `canon.KINDS` so the node type and the canonicalisation kind cannot
# drift apart: `canon` says `product`, the store label says `Product`, and there is
# exactly one place that mapping is written.
ENTITY_KINDS: tuple[str, ...] = tuple(kind.capitalize() for kind in canon.KINDS)

# Which variable each node query binds. A dict rather than an `if` chain: the chain
# grew a branch per type and would have needed a fourth for the entity kinds.
_NODE_ALIAS: dict[str, str] = {
    "Thread": "t",
    "Correspondent": "c",
    "Message": "m",
    "Attachment": "a",
    **{kind: "e" for kind in ENTITY_KINDS},
}

# Node queries are templates: `{where}` is the source-filter predicate (or empty),
# `{order}` is the sort chosen by the caller. Every one of them filters on the node's
# own `platform`, so hiding a source removes the node itself rather than leaving an
# orphan with no edges.
#
# **The sort is not cosmetic.** `limit` truncates, so whichever ordering is in force
# decides which nodes the user can never see. `messages` (the default) keeps the
# biggest threads; `recent` keeps the live ones; `quiet` keeps the ones that went
# silent, which is the question this app exists to answer and the one a
# biggest-first sort hides completely.
_NODE_QUERIES: dict[str, str] = {
    "Thread": (
        "MATCH (t:Thread) "
        "{where}"
        "OPTIONAL MATCH (t)<-[:IN]-(m:Message) "
        "RETURN t.key AS id, t.title AS label, t.platform AS platform, "
        "       t.is_group AS is_group, count(m) AS message_count, "
        "       max(m.ts_utc) AS last_ts, min(m.ts_utc) AS first_ts, "
        # `is_silent` is a fact the canvas needs to offer "hide threads I never
        # spoke in" as a view toggle. Counted here because the messages are already
        # being walked; a second query per thread would be absurd.
        "       sum(CASE WHEN m.is_self THEN 1 ELSE 0 END) = 0 AS is_silent, "
        # `is_broadcast` is the mirror image: every message in the thread is the
        # Owner's. A cold-email campaign with no subject and no replies collapses into
        # one thread key, so 31 unrelated recipients look like one conversation. The
        # canvas offers hiding these; nothing is deleted and no count moves.
        #
        # `count(m) > 1` guards the single-message thread: one message the Owner sent
        # is an ordinary sent note, not a broadcast, and hiding it would empty a
        # perfectly good thread.
        "       count(m) > 1 AND sum(CASE WHEN m.is_self THEN 1 ELSE 0 END) = count(m) "
        "       AS is_broadcast "
        "ORDER BY {order} "
        "LIMIT $n"
    ),
    "Correspondent": (
        # `thread_count` is what tiers a correspondent: it is the only quantity the
        # store has for one. Counted through `WITH`, so a person in ten threads is
        # ten, not the number of messages they sent.
        #
        # `platforms` and `platform_label` are returned because a merged node spans
        # more than one source: the canvas filters on the list, and the Viewer shows
        # the label. `platform` stays the single first-by-date string the filter used
        # to read, so an older client still draws something sensible.
        #
        # `merged` is the `:Merged` label as a boolean. The canvas uses it as the
        # bag-membership test, inverted: a merged node stays outside every platform
        # bag and is pulled by its real edges instead. It is returned as a flag rather
        # than left to `platforms.length > 1` because the label is the merge
        # *decision* and the array is only a report of what that decision saw.
        #
        # `per_platform` is the raw material for `primaryPlatform` / `dominance`,
        # which are derived in Python (`_with_dominance`). It has to be a two-stage
        # aggregation: messages are counted per thread, then summed per platform.
        # A single `count(m)` would count a message once per `WITH` edge it reaches.
        "MATCH (c:Correspondent) "
        "{where}"
        "OPTIONAL MATCH (t:Thread)-[:WITH]->(c) "
        "OPTIONAL MATCH (t)<-[:IN]-(m:Message) "
        "WITH c, t.platform AS p, count(m) AS n, count(DISTINCT t) AS tc "
        # The `WHERE` drops the null row an `OPTIONAL MATCH` emits for a correspondent
        # with no threads at all — otherwise `per_platform` holds one empty entry.
        #
        # The braces are doubled because this template goes through `str.format`,
        # which would otherwise read `{platform: p, ...}` as a placeholder.
        "WITH c, [x IN collect({{platform: p, messages: n, threads: tc}}) "
        "         WHERE x.platform IS NOT NULL] AS per "
        "RETURN c.key AS id, c.display_name AS label, c.platform AS platform, "
        "       coalesce(c.platforms, [c.platform]) AS platforms, "
        "       c.platform_label AS platform_label, per AS per_platform, "
        "       c:Merged AS merged, "
        "       reduce(s = 0, x IN per | s + x.threads) AS thread_count "
        "ORDER BY {order} "
        "LIMIT $n"
    ),
    "Message": (
        "MATCH (m:Message) "
        "{where}"
        "RETURN m.key AS id, m.sender_name AS label, m.platform AS platform, "
        "       m.ts_utc AS ts_utc, m.is_self AS is_self, m.raw_kind AS raw_kind "
        "ORDER BY {order} "
        "LIMIT $n"
    ),
    "Attachment": (
        "MATCH (a:Attachment) "
        "{where}"
        "RETURN a.key AS id, a.filename_scrubbed AS label, a.mime AS mime "
        "ORDER BY {order} "
        "LIMIT $n"
    ),
    # The four extracted kinds share one query. `mention_count` is the only quantity
    # the store will have for them, counted through `MENTIONS` the way a
    # correspondent's `thread_count` is counted through `WITH`.
    #
    # `merged` is the `:Merged` label as a boolean, exactly as the Correspondent query
    # returns it. Without it the canvas cannot put a multi-platform Place in the
    # merged bag, cannot draw its halo, and cannot pick the neutral glyph — every
    # entity would have looked single-platform no matter what the store said.
    **{
        kind: (
            f"MATCH (e:{kind}) "
            "{where}"
            "OPTIONAL MATCH (t:Thread)-[:MENTIONS]->(e) "
            # Aggregated so the node appears ONCE however many threads mention it, and
            # grouped on the stable fields so `e:Merged`/`mention_count` read through.
            "WITH e, count(DISTINCT t) AS threads "
            "RETURN e.key AS id, e.display_name AS label, e.platform AS platform, "
            "       coalesce(e.platforms, [e.platform]) AS platforms, "
            "       e.platform_label AS platform_label, "
            "       e:Merged AS merged, "
            "       coalesce(e.mention_count, 0) AS mention_count, "
            "       threads AS thread_count "
            "ORDER BY {order} "
            "LIMIT $n"
        )
        for kind in ENTITY_KINDS
    },
}

# Sort key -> the ORDER BY fragment for each node type. Every fragment ends in a
# unique tiebreaker, or two nodes with equal counts would swap places between loads
# and the canvas would look like it was shuffling itself.
_SORTS: dict[str, dict[str, str]] = {
    "messages": {
        "Thread": "message_count DESC, id",
        "Correspondent": "thread_count DESC, label, id",
        "Message": "ts_utc DESC, id",
        "Attachment": "id",
        **{kind: "mention_count DESC, label, id" for kind in ENTITY_KINDS},
    },
    "recent": {
        "Thread": "last_ts DESC, id",
        "Correspondent": "thread_count DESC, label, id",
        "Message": "ts_utc DESC, id",
        "Attachment": "id",
        **{kind: "mention_count DESC, label, id" for kind in ENTITY_KINDS},
    },
    "quiet": {
        # Least recently active first. `last_ts` is null for a thread with no
        # messages, and those sort first — a thread with nothing in it is the
        # quietest thing there is.
        "Thread": "last_ts ASC, id",
        "Correspondent": "thread_count ASC, label, id",
        "Message": "ts_utc ASC, id",
        "Attachment": "id",
        **{kind: "mention_count ASC, label, id" for kind in ENTITY_KINDS},
    },
}

SORT_KEYS: tuple[str, ...] = tuple(_SORTS)

# One count per node type, so `graph_slice` can report what the limit hid. Same
# `{where}` predicate as the node query, so the two can never disagree.
_COUNT_QUERIES: dict[str, str] = {
    "Thread": "MATCH (t:Thread) {where}RETURN count(t) AS n",
    "Correspondent": "MATCH (c:Correspondent) {where}RETURN count(c) AS n",
    "Message": "MATCH (m:Message) {where}RETURN count(m) AS n",
    "Attachment": "MATCH (a:Attachment) {where}RETURN count(a) AS n",
    **{kind: f"MATCH (e:{kind}) {{where}}RETURN count(e) AS n" for kind in ENTITY_KINDS},
}

# `Attachment` has no platform of its own; it inherits the message's. The filter is
# applied through the owning message, which is the only honest way to attribute it.
_ATTACHMENT_SOURCE_WHERE = (
    "MATCH (m:Message)-[:HAS_ATTACHMENT]->(a) WHERE {pred} "
)

_EDGE_QUERIES: dict[str, str] = {
    "WITH": "MATCH (t:Thread)-[:WITH]->(c:Correspondent) "
            "{where}"
            "RETURN t.key AS source, c.key AS target",
    "IN": "MATCH (m:Message)-[:IN]->(t:Thread) "
          "{where}"
          "RETURN m.key AS source, t.key AS target",
    "REPLY_TO": "MATCH (m:Message)-[:REPLY_TO]->(r:Message) "
                "{where}"
                "RETURN m.key AS source, r.key AS target",
    "HAS_ATTACHMENT": "MATCH (m:Message)-[:HAS_ATTACHMENT]->(a:Attachment) "
                      "{where}"
                      "RETURN m.key AS source, a.key AS target",
    # An extracted entity mentioned in a thread. One entry per kind: the target label
    # differs, and each entry is a fixed string a reader can check at a glance.
    #
    # (Relate *can* parameterise a label — `MATCH (n:$($lbl))` works, verified on
    # 1.0.1 — so this is a readability choice, not an engine limit.)
    #
    # **Two hops, because the store keeps the fact, not the summary.** `MENTIONS` hangs
    # off the `Message` (the fact: this message named Grafana). "This conversation is
    # about Grafana" is a projection, and this is where it is computed — so the canvas
    # payload stays flat (thread -> entity) without the store holding a denormalised
    # edge that no other graph engine would want.
    **{
        f"MENTIONS_{kind.upper()}": (
            f"MATCH (t:Thread)<-[:IN]-(m:Message)-[:MENTIONS]->(e:{kind}) "
            "{where}"
            "RETURN DISTINCT t.key AS source, e.key AS target"
        )
        for kind in ENTITY_KINDS
    },
}

# Which variable each query's platform predicate applies to.
#
# `MENTIONS_*` binds `m`, not `t`: the edge starts at a Message now, so a source filter
# has to be tested against the message's own platform. `_platform_clause("t", …)` would
# filter on a thread whose platform is never written.
_EDGE_PLATFORM_ALIAS: dict[str, str] = {
    "WITH": "t",
    "IN": "m",
    "REPLY_TO": "m",
    "HAS_ATTACHMENT": "m",
    **{f"MENTIONS_{kind.upper()}": "m" for kind in ENTITY_KINDS},
}

# Edges whose endpoints are both in the default node set. `IN`, `REPLY_TO` and
# `HAS_ATTACHMENT` all start at a Message, so with the default nodes they can only
# ever be dropped — 12,611 of them. They are available on request, never by default.
#
# **Derived from the writer's own table, not from `canon.KINDS` or `link.ENTITY_LABELS`.**
# All three disagree today: `canon.KINDS` lists every kind it can canonicalise (including
# `person` and `product`), and `link.ENTITY_LABELS` follows it, so `link` currently tries
# to fold `Product` nodes that nothing writes. `writer._ENTITY_WRITE_KINDS` is the only
# table that says what actually reaches the store, so it is the one an advertised edge
# must follow — otherwise the canvas offers a `MENTIONS_PRODUCT` edge that can never hold
# a row, which is the same lie as a toggle that draws nothing.
DRAWABLE_EDGE_TYPES: tuple[str, ...] = (
    "WITH",
    *[f"MENTIONS_{label.upper()}" for label in _WRITTEN_ENTITY_LABELS],
)


def _node_where(node_type: str, params: dict[str, Any]) -> str:
    """The `WHERE` line for a node query, honouring the source filter.

    Attachments have no platform, so they are filtered through the message that
    owns them — the only attribution the store can honestly support.
    """
    if node_type == "Attachment":
        clause = _platform_clause("m", params)
        return f"WHERE {clause} " if clause else ""
    alias = _NODE_ALIAS[node_type]
    clause = _platform_clause(alias, params)
    return f"WHERE {clause} " if clause else ""


def _with_dominance(node: dict[str, Any]) -> dict[str, Any]:
    """Add `primaryPlatform` and `dominance` to a Correspondent row.

    **`primaryPlatform` is not `platform`.** `platform` is the first by *date*, so the
    filter and the label do not drift between ingests. `primaryPlatform` is the one
    with the most *messages*, which is a different question and can legitimately
    disagree. Redefining `platform` as dominant would reintroduce exactly the
    instability the date rule exists to prevent.

    `dominance` is the largest platform's share of the node's messages, 0.0-1.0.
    1.0 means every message is on one platform. The canvas uses it as leash length:
    a high-dominance bridge hugs its platform, a 50/50 bridge drifts between them.

    A node with no messages at all (a correspondent in a thread that holds none)
    gets `primaryPlatform = platform` and `dominance = 1.0` — it has one platform and
    nothing to contradict it.
    """
    per = [entry for entry in (node.pop("per_platform", None) or [])
           if entry.get("platform")]
    if not per:
        node["primaryPlatform"] = node.get("platform")
        node["dominance"] = 1.0
        return node

    total = sum(int(entry.get("messages") or 0) for entry in per)
    # Tie-break on the platform name, not on list order: the query's `collect` order
    # is not guaranteed, and a bridge that flips its primary platform between two
    # identical loads would visibly jump on the canvas.
    best = max(per, key=lambda e: (int(e.get("messages") or 0), e["platform"]))
    node["primaryPlatform"] = best["platform"]
    node["dominance"] = round(int(best.get("messages") or 0) / total, 4) if total else 1.0
    return node


def _resolve_types(
    requested: Sequence[str] | None, known: dict[str, str], default: Sequence[str],
) -> list[str]:
    if requested is None:
        return list(default)
    if isinstance(requested, str):
        requested = [requested]
    resolved: list[str] = []
    for name in requested:
        clean = str(name).strip()
        if clean not in known:
            raise ToolError(
                f"unknown type {clean!r}; known types are {sorted(known)}"
            )
        if clean not in resolved:
            resolved.append(clean)
    return resolved


def graph_slice(
    node_types: Sequence[str] | None = None,
    edge_types: Sequence[str] | None = None,
    limit: int = 2000,
    sort: str = "messages",
) -> dict[str, Any]:
    """The canvas payload: nodes and edges, ready to hand to graphology.

    `node_types=None` draws every type the canvas draws — Thread and
    Correspondent. Messages are excluded by default because 12,499 nodes is not
    drawable; ask for `["Message"]` explicitly if you want them.

    `edge_types=None` draws every edge whose two endpoints are both drawn.
    An edge with a missing endpoint is counted in `edges_skipped`, never invented.

    `sort` decides **which** nodes survive `limit`: `messages` (biggest first),
    `recent` (most recently active) or `quiet` (least recently active). It is not a
    display preference — the cutoff is real, so the ordering is what makes a hidden
    node hidden.

    Returns `truncated: true` when `limit` cut the node list short, plus `total` —
    the number of nodes that *would* have been drawn. Never assume the returned
    count is the store's count.
    """
    limit = _clamp(limit, 1, 20000)
    wanted_nodes = _resolve_types(node_types, _NODE_QUERIES, DRAWABLE_NODE_TYPES)
    wanted_edges = _resolve_types(edge_types, _EDGE_QUERIES, DRAWABLE_EDGE_TYPES)

    key = str(sort or "messages").strip().lower()
    if key not in _SORTS:
        raise ToolError(f"unknown sort {sort!r}; known sorts are {list(SORT_KEYS)}")
    orders = _SORTS[key]

    nodes: list[dict[str, Any]] = []
    truncated = False
    edges: list[dict[str, Any]] = []
    skipped = 0
    total = 0
    timings: dict[str, float] = {}

    with _timed_session(timings) as conn:
        graph_started = _clock()
        for node_type in wanted_nodes:
            # Count first, so the UI can say "showing 2,000 of 12,499" instead of
            # leaving the user to guess what the cutoff hid.
            count_params: dict[str, Any] = {}
            count_where = _node_where(node_type, count_params)
            counted = _fetch(
                conn,
                _COUNT_QUERIES[node_type].format(where=count_where),
                count_params,
            )
            total += int(counted[0]["n"]) if counted else 0

            remaining = limit - len(nodes)
            if remaining <= 0:
                truncated = True
                continue
            params: dict[str, Any] = {"n": remaining + 1}
            where = _node_where(node_type, params)
            # Ask for one extra row: that is how we know the limit was hit.
            rows = _fetch(
                conn,
                _NODE_QUERIES[node_type].format(where=where, order=orders[node_type]),
                params,
            )
            if len(rows) > remaining:
                rows = rows[:remaining]
                truncated = True
            for row in rows:
                row["type"] = node_type
                if node_type == "Correspondent":
                    _with_dominance(row)
                nodes.append(row)

        drawn = {node["id"] for node in nodes}
        for edge_type in wanted_edges:
            params = {}
            clause = _platform_clause(_EDGE_PLATFORM_ALIAS[edge_type], params)
            where = f"WHERE {clause} " if clause else ""
            for row in _fetch(
                conn, _EDGE_QUERIES[edge_type].format(where=where), params,
            ):
                if row["source"] in drawn and row["target"] in drawn:
                    row["type"] = edge_type
                    edges.append(row)
                else:
                    skipped += 1
        # `graph` is every node and edge read on the connection — the number that answers
        # "how fast is the canvas", which is what makes it worth its own key.
        timings["graph"] = _ms(graph_started)

    return {
        "nodes": nodes,
        "edges": edges,
        "counts": {"nodes": len(nodes), "edges": len(edges)},
        "total": total,
        "node_types": wanted_nodes,
        "edge_types": wanted_edges,
        "limit": limit,
        "sort": key,
        "truncated": truncated,
        "edges_skipped": skipped,
        TIMINGS_KEY: timings,
    }


def thread_arc(
    thread_key: str,
    *,
    skip: int = 0,
    limit: int = 50,
    query: str | None = None,
) -> dict[str, Any]:
    """One thread's messages, newest first — what the Viewer renders.

    `skip`/`limit` page the thread; the 707-message thread must never be rendered
    in one go. `query` filters **inside this thread only**, never the store.

    `total` is the count matching the filter, so the caller can page correctly
    without guessing. `has_more` is `skip + len(messages) < total`.
    """
    if not thread_key or not str(thread_key).strip():
        raise ToolError("thread_key is required")
    key = str(thread_key).strip()
    skip = _clamp(skip, 0, 1_000_000)
    limit = _clamp(limit, 1, 200)

    params: dict[str, Any] = {"k": key}
    clauses: list[str] = []
    if query and str(query).strip():
        clauses.append("toLower(m.body) CONTAINS toLower($q)")
        params["q"] = str(query).strip()
    # A thread on a hidden platform is not readable: the Viewer must not show
    # messages the canvas has removed.
    platform_clause = _platform_clause("m", params)
    if platform_clause:
        clauses.append(platform_clause)
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""

    with _session() as conn:
        meta = _fetch(
            conn,
            "MATCH (t:Thread {key: $k}) "
            "OPTIONAL MATCH (t)-[:WITH]->(c:Correspondent) "
            "RETURN t.key AS key, t.title AS title, t.platform AS platform, "
            "       t.is_group AS is_group, collect(c.display_name) AS correspondents",
            {"k": key},
        )
        if not meta:
            raise ToolError(
                f"wrong node key: no thread {key!r}. The chat may have named a node "
                "that does not exist; pick a row from the results instead."
            )
        if _PLATFORMS is not None and meta[0].get("platform") not in _PLATFORMS:
            raise ToolError(
                f"thread {key!r} is from {meta[0].get('platform')!r}, "
                "which is hidden by the source filter"
            )

        total = _scalar(
            conn,
            f"MATCH (t:Thread {{key: $k}})<-[:IN]-(m:Message) {where}RETURN count(m) AS n",
            params,
        ) or 0

        # The thread's own span, unfiltered. The Viewer's arc ("first … · quiet 2y")
        # is three facts, and two of them are these. Kept as a separate query so the
        # correspondents OPTIONAL MATCH above cannot multiply the message rows.
        span = _fetch(
            conn,
            "MATCH (t:Thread {key: $k})<-[:IN]-(m:Message) "
            "RETURN min(m.ts_utc) AS first_ts, max(m.ts_utc) AS last_ts",
            {"k": key},
        )

        params.update({"s": skip, "n": limit})
        rows = _fetch(
            conn,
            "MATCH (t:Thread {key: $k})<-[:IN]-(m:Message) "
            f"{where}"
            "RETURN m.key AS key, m.ts_utc AS ts_utc, m.is_self AS is_self, "
            "       m.sender_name AS sender_name, m.body AS body, "
            "       m.raw_kind AS raw_kind, m.has_attachments AS has_attachments "
            "ORDER BY m.ts_utc DESC "
            "SKIP $s LIMIT $n",
            params,
        )
        attachments = _attachments_for(conn, [row["key"] for row in rows])

    thread = meta[0]
    thread["correspondents"] = [n for n in thread.get("correspondents") or [] if n]
    if span:
        thread["first_ts"] = span[0].get("first_ts")
        thread["last_ts"] = span[0].get("last_ts")
    for row in rows:
        row["attachments"] = attachments.get(row["key"], [])

    thread["message_count"] = total
    return {
        "thread": thread,
        "messages": rows,
        "skip": skip,
        "limit": limit,
        "total": total,
        "has_more": skip + len(rows) < total,
        "query": params.get("q"),
    }


def _attachments_for(
    conn: Any, message_keys: Sequence[str],
) -> dict[str, list[dict[str, Any]]]:
    if not message_keys:
        return {}
    rows = _fetch(
        conn,
        "MATCH (m:Message)-[:HAS_ATTACHMENT]->(a:Attachment) "
        "WHERE m.key IN $keys "
        "RETURN m.key AS msg_key, a.key AS key, a.filename_scrubbed AS path, "
        "       a.mime AS mime, a.size AS size",
        {"keys": list(message_keys)},
    )
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        msg_key = row.pop("msg_key")
        grouped.setdefault(msg_key, []).append(row)
    return grouped


# --------------------------------------------------------------- fulltext (BM25)

# The index name is a constant, not a parameter: `SEARCH` takes an index *name*, and
# a name a model can choose is a name a model can get wrong.
FULLTEXT_INDEX = "msg_body"


def ensure_fulltext_index(conn: Any) -> None:
    """Create the BM25 index if it is absent. Idempotent, cheap, safe to call often.

    Called at the top of `search_fulltext` as well as from `_SCHEMA`, because a store
    written before this existed must still answer a search. `IF NOT EXISTS` makes the
    call free after the first one.

    **The connection must be writable.** A read-only connection refuses the DDL with
    `WriteOnReadOnlyAccessDatabase`, which is why the caller opens one for this and
    then reuses it for the query.
    """
    try:
        conn.cursor().execute(
            f"CREATE FULLTEXT INDEX {FULLTEXT_INDEX} IF NOT EXISTS "
            "FOR (m:Message) ON EACH [m.body]"
        )
        conn.commit()
    except Exception:  # noqa: BLE001 - already exists, or a read-only connection
        pass


def _node_matches(conn: Any, needle: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Thread, Correspondent and entity rows whose **name** contains the query text.

    **Why this exists next to a vector search.** Measured 2026-12-01: `vector` for "garmin"
    returned five real Garmin Fenix messages followed by `have a good one` at 0.751, and
    nothing saying *Garmin Fenix is a Product you talk about*. Only `Message` carries an
    embedding, so a node can never be ranked by semantic similarity — but it can be found
    by its name, which is what a user typing a word actually means.

    The three kinds are deliberately equal: a Thread, a Correspondent and an entity are all
    top-level nodes, and none outranks another here.

    **Two precision steps, both here and not in the query** (`SCRATCH-template-scheme` §2):

    1. **Word boundary.** The Cypher still matches on `CONTAINS` — it is the only thing
       1.5.0 offers — but a row is kept only if the needle also matches as *whole words*.
       Measured 2026-12-02: `search_vector("car")` put `Caroline Savage`, `North Carolina`
       and `Cartier Santos` at the top of every result list, because "car" is a substring of
       all three. `Almeida` still matches `Larry Almeida RN`, because there it *is* a whole
       word. A name stays findable by a fragment only when that fragment is a real token.
    2. **Exact-first ordering.** A node whose whole name equals the needle sorts above a
       node that merely contains one of the words, so a node actually called `Car` wins over
       `Caroline Savage` instead of tying with it.

    Both are Python-side over the fetched rows: at this store's sizes the extra fetch is
    nothing, and keeping the boundary rule out of Cypher is what stops a `\b` that Relate
    does not have from becoming a silent 0 rows.

    `type` is set on every row because `ResultRow` opens a row without a `thread_key` as a
    *Message* — a Correspondent row would open the wrong pane without it.
    """
    rows = _fetch(
        conn,
        "MATCH (t:Thread) WHERE toLower(t.title) CONTAINS toLower($q) "
        "RETURN t.key AS key, t.title AS label, t.platform AS platform, "
        "       'Thread' AS kind, 0 AS mentions "
        "UNION ALL "
        "MATCH (c:Correspondent) WHERE toLower(c.display_name) CONTAINS toLower($q) "
        "RETURN c.key AS key, c.display_name AS label, c.platform AS platform, "
        "       'Correspondent' AS kind, 0 AS mentions "
        "UNION ALL "
        "MATCH (e) WHERE (e:Place OR e:Organization OR e:Product) "
        "AND toLower(e.display_name) CONTAINS toLower($q) "
        "RETURN e.key AS key, e.display_name AS label, e.platform AS platform, "
        "       labels(e)[0] AS kind, coalesce(e.mention_count, 0) AS mentions "
        "LIMIT 20",
        params,
    )
    kept = [row for row in rows if _name_match_rank(row.get("label"), needle) is not None]
    if not kept and rows:
        # **Fallback: fragments only when the strict pass found nothing.** A whole-word miss
        # is the common case (`Iversn`, a half-typed surname), and returning nothing there is
        # worse than returning the fragments the store does hold. It cannot resurface the junk
        # this rule exists to remove, because it only runs when the strict pass is empty —
        # `car` still returns `Caroline Savage` only if no real `car` node exists. Unranked
        # (there is no rank to compare), so it keeps the query's own order.
        kept = list(rows)
    else:
        # Exact (rank 0) before whole-word-contains (rank 1); stable within a rank keeps the
        # query's own order, which is what the caller already relied on.
        kept.sort(key=lambda row: _name_match_rank(row.get("label"), needle) or 0)
    return [
        {
            "key": row["key"],
            # A Thread is openable by its key; the other kinds carry their own.
            "thread_key": row["key"] if row["kind"] == "Thread" else None,
            "type": row["kind"],
            "title": row["label"],
            "label": row["label"],
            "platform": row["platform"],
            "message_count": row.get("mentions") if row["kind"] != "Thread" else None,
            "snippet": (
                f"{row['kind']} · mentioned {row['mentions']}×"
                if row["kind"] not in ("Thread", "Correspondent")
                else f"{row['kind']} · {row['platform']}"
            ),
            "match": "node",
            "score": None,
        }
        for row in kept
    ]


def _name_match_rank(label: Any, needle: str) -> int | None:
    """`0` exact, `1` whole-word contains, `None` fragment — the node-precision rule.

    `car` scores 1 against `Car Repair` and `None` against `Caroline Savage`, which is the
    whole point. `almeida` scores 1 against `Larry Almeida RN` and 0 against `Almeida`.

    A short needle is matched as a token, never as inside a token: an empty or whitespace
    needle returns `None` rather than matching every node with two spaces in its name.
    """
    if label is None or not needle:
        return None
    text = str(label).strip().lower()
    q = str(needle).strip().lower()
    if not q:
        return None
    if text == q:
        return 0
    # Split on anything that is not a letter/digit, so `Larry Almeida RN`, `Coke Ltd.` and
    # `car-service` all tokenise the way a person reads them.
    tokens = re.split(r"[^\w]+", text)
    if q in tokens:
        return 1
    # A needle spanning words (`north carolina`) still counts when the whole phrase is present
    # at word boundaries — otherwise a place name with a space would become unfindable.
    if " " in q and re.search(rf"(?:^|\W){re.escape(q)}(?:\W|$)", text):
        return 1
    return None


def _name_matches(conn: Any, needle: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Correspondents whose name matches, as thread-shaped rows.

    **This is the hole that made "Moreno" return nothing.** `search_fulltext` scans
    message *bodies*; a person's name lives on `Correspondent.display_name` and in
    `Message.sender_name`, and neither is in the fulltext index. Measured on the live
    store: `Alicia Moreno` exists as a Correspondent with 4 messages sent, and zero
    bodies contain the word "moreno".

    Returned as **thread** rows, not message rows, because "find this person" means
    "show me the conversations", and the Viewer already opens a Thread from a row
    with a `thread_key`.

    **Same word-boundary rule as `_node_matches`.** This feeds the same `sections.nodes`, so
    the reason a node is rejected must be the same in both places: `meg` must not match
    `Megan Owen` (HANDOVER pick-up note 4 — substring alone once resolved `Margaret` to the
    wrong person), while `almeida` must still match `Larry Almeida RN`.
    """
    clauses = ["toLower(c.display_name) CONTAINS toLower($q)"]
    platform_clause = _platform_clause("c", params)
    if platform_clause:
        clauses.append(platform_clause)

    rows = _fetch(
        conn,
        "MATCH (t:Thread)-[:WITH]->(c:Correspondent) "
        f"WHERE {' AND '.join(clauses)} "
        "OPTIONAL MATCH (t)<-[:IN]-(m:Message) "
        "RETURN t.key AS key, t.title AS title, t.platform AS platform, "
        "       c.display_name AS sender_name, count(m) AS message_count, "
        "       max(m.ts_utc) AS ts_utc "
        "ORDER BY ts_utc DESC",
        params,
    )
    original = rows
    rows = [
        row for row in rows
        if _name_match_rank(row.get("sender_name"), needle) is not None
    ]
    if not rows and original:
        # Same fallback as `_node_matches`: fragments only when the whole-word pass is empty.
        rows = list(original)
    rows.sort(key=lambda row: _name_match_rank(row.get("sender_name"), needle) or 0)
    return [
        {
            "key": row["key"],
            "thread_key": row["key"],
            "type": "Thread",
            "title": row["title"],
            "label": row["title"],
            "platform": row["platform"],
            "sender_name": row["sender_name"],
            "message_count": row["message_count"],
            "ts_utc": row["ts_utc"],
            "snippet": f"{row['sender_name']} · {row['message_count']} messages",
            "match": "name",
            # Name hits are not ranked by the index, so they carry no score. A
            # placeholder keeps every row the same shape for the Viewer.
            "score": None,
        }
        for row in rows
    ]


def _message_context(conn: Any, keys: Sequence[str]) -> dict[str, dict[str, Any]]:
    """`{message_key: {chat_id, message_id, replied_to, mentions, thread_corr}}` for a batch of hits.

    **Why this is one extra query and not more columns on the search.** The two search modes
    already agree on row shape, and adding a `MATCH … :MENTIONS` inside a `SEARCH` would turn
    the fusion statement into a join it does not need. One `UNWIND` over the keys keeps the
    searches exactly as they were measured and adds the context afterwards.

    **The UI does not need this and the model does.** A person clicks a thread and reads the
    conversation; the Viewer's `_identity()` opens `thread_key` deliberately (`MSG_CAP`), so
    `in_thread` changes nothing for them. A model has no click: it was handed a row that *looks*
    like a thread (`thread_key` first, a snippet, a score) and nothing said "this is one Message".
    Without `message_id`, `replied_to` and `mentions` it can only answer "you discussed X with
    Mark" — never *which* message or *what else* was in it. Message is the load-bearing node in
    this graph; this is how the model finds out.

    **`thread_corr` is the who, for both surfaces.** The user's ask (2026-12-04): the
    result-row meta must name the correspondent the thread is with — including when the
    owner sent the message, where `sender_name` is a placeholder and the row read
    "you · you". Edge direction matters: `(Thread)-[:WITH]->(Correspondent)`, the writer's
    direction; the reverse returns zero rows and raises nothing.

    Best-effort: a key the graph cannot resolve silently gets `{}`, so a stale hit never turns a
    search into a failure.
    """
    if not keys:
        return {}
    rows = _fetch(
        conn,
        "UNWIND $keys AS k MATCH (m:Message {key: k}) "
        "OPTIONAL MATCH (m)-[:IN]->(t:Thread) "
        "OPTIONAL MATCH (m)-[:MENTIONS]->(e) "
        "RETURN k AS key, m.chat_id AS chat_id, m.message_id AS message_id, "
        "       m.reply_to AS replied_to, t.title AS thread_title, "
        "       collect(DISTINCT e.display_name) AS mentions",
        {"keys": list(keys)},
    )
    # **Who the conversation is with, for the result-row meta.** A message hit carries
    # `sender_name`, but when the owner sent it that name is a placeholder (account name,
    # a bare phone number, empty) and the row read "you · you"; and even for a real
    # sender, the person a user recognises is the thread's *other party*. Resolved here
    # in the same batched pass — `(Thread)-[:WITH]->(Correspondent)` is the writer's edge.
    corr_rows = _fetch(
        conn,
        "UNWIND $keys AS k MATCH (m:Message {key: k})-[:IN]->(t:Thread) "
        "OPTIONAL MATCH (t)-[:WITH]->(c:Correspondent) "
        "RETURN k AS key, collect(DISTINCT c.display_name) AS corr",
        {"keys": list(keys)},
    )
    corr_by_key = {row["key"]: row["corr"] for row in corr_rows}
    return {
        row["key"]: {
            # `in_thread` is what makes a row identifiable as a *message in* a conversation, and
            # it is the same string as `thread_key` — named twice on purpose, because a model
            # reading `thread_key` inferred the row WAS the thread.
            "in_thread": row.get("thread_title"),
            "chat_id": row.get("chat_id"),
            "message_id": row.get("message_id"),
            "replied_to": row.get("replied_to"),
            "mentions": [m for m in (row.get("mentions") or []) if m],
            "thread_corr": [c for c in (corr_by_key.get(row["key"]) or []) if c],
        }
        for row in rows
        if row.get("key")
    }


def _sections(hits: Sequence[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Split a search's flat, already-ordered hits into `{nodes, messages}`.

    **The uniform shape** (`SCRATCH-template-scheme` §1): every producer returns the same two
    sections, and the Viewer / chat / MCP all read them. The split is on `match` — `"body"`
    is a message, anything else (`"node"`, `"name"`, a template row) is a node.

    Order is preserved *within* each section, and the two sections hold exactly the input's
    rows — nothing added, nothing dropped — so a caller holding the old flat `hits` and a
    caller reading the sections see the same rows. **The sections are grouped, not interleaved:**
    `nodes` then `messages` is the ordering, as `sorted` by kind, not the input's flat order.
    The searches already build `hits` as nodes-then-messages, so for them the two agree; the
    grouping is stated so a future producer's interleaved rows are not expected to survive.
    """
    nodes: list[dict[str, Any]] = []
    messages: list[dict[str, Any]] = []
    for hit in hits:
        (messages if hit.get("match") == "body" else nodes).append(hit)
    return {"nodes": nodes, "messages": messages}


def result_sections(result: Any) -> dict[str, list[dict[str, Any]]]:
    """The `{nodes, messages}` of any tool result, preferring `sections`.

    **One reader for every surface.** A result that already carries `sections` (all four
    producers do now) returns it as-is; an older or third-party result with only a flat
    `hits`/`rows` is split on the spot, so a caller migrating to `sections` keeps working
    against anything. This is the function the Viewer, the chat and MCP should call instead of
    reaching for `hits`/`rows` — it is how "all LLMs see what the Viewer sees" is guaranteed
    rather than re-derived in three places.
    """
    if not isinstance(result, dict):
        return {"nodes": [], "messages": []}
    sections = result.get("sections")
    if isinstance(sections, dict):
        nodes = sections.get("nodes")
        messages = sections.get("messages")
        return {
            "nodes": [r for r in nodes if isinstance(r, dict)] if isinstance(nodes, list) else [],
            "messages": (
                [r for r in messages if isinstance(r, dict)]
                if isinstance(messages, list) else []
            ),
        }
    for field in ("hits", "rows"):
        value = result.get(field)
        if isinstance(value, list):
            return _cypher_sections([r for r in value if isinstance(r, dict)])
    return {"nodes": [], "messages": []}


def _cypher_sections(rows: Sequence[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Split arbitrary Cypher rows into `{nodes, messages}` by what each row *is*.

    **A Cypher author chooses the columns**, so there is no `match` field to read (the searches
    set one; a template or a hand-written statement does not). The split is therefore by identity
    and shape, in this order:

    1. **A message row** — it carries `message_id`/`msg`, or a `body` alongside a `key`. These
       open a message inside a thread; they are the evidence, not the node.
    2. **A node row** — it carries an openable handle (`key`, `id` or `thread_key`) but is not a
       message. A Thread, a Correspondent, an entity or a merged node all land here.
    3. **Neither** — a bare aggregate (`count`, `n`, a score) opens nothing, so it goes to
       `messages` as a row that cannot be opened. That keeps every input row present exactly
       once (`nodes + messages` is the same set as `rows`), which is the contract the counts
       rely on.

    Anything unrecognised is a dead row, and a dead row in `messages` is visible; a dead row
    dropped silently is not.
    """
    nodes: list[dict[str, Any]] = []
    messages: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            messages.append(row)  # type: ignore[arg-type]
            continue
        is_message = bool(row.get("message_id") or row.get("msg")) or (
            bool(row.get("body")) and bool(row.get("key"))
        )
        if is_message:
            messages.append(row)
        elif row.get("key") or row.get("id") or row.get("thread_key"):
            nodes.append(row)
        else:
            messages.append(row)
    return {"nodes": nodes, "messages": messages}


def search_fulltext(
    query: str,
    *,
    # **Default 10, not 20.** A chat turn feeds its rows back to the model, and every
    # extra row costs context budget (`MAX_TOOL_CHARS`) — ten is what a projected
    # result actually ships. The schema advertises this default, so a model that
    # omits `limit` gets the same number the Viewer shows.
    limit: int = 10,
    platform: str | None = None,
) -> dict[str, Any]:
    """Exact words: BM25 over bodies, substring over names. For a word the user typed.

    Word match, no stemming ("graf" misses "grafana"); name hits come first as thread rows.

    **A message finder, not a question answerer.** It returns messages, ranked — it cannot
    count, group, join or tell you who someone is. "Anything about my car?" is *not* a word to
    find; that is `run_cypher_template`. Use this when the user names a specific word or phrase.
    """
    if not query or not str(query).strip():
        raise ToolError("query is required")
    needle = str(query).strip()
    limit = _clamp(limit, 1, 200)

    params: dict[str, Any] = {"q": needle, "n": limit}
    clauses: list[str] = []
    if platform and str(platform).strip():
        clauses.append("m.platform = $platform")
        params["platform"] = str(platform).strip()
    platform_clause = _platform_clause("m", params)
    if platform_clause:
        clauses.append(platform_clause)
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""

    # Writable, because the index may not exist yet on a store written before this
    # feature. The query itself is still read-only.
    timings: dict[str, float] = {}
    with _timed_session(timings, read_only=False) as conn:
        ensure_fulltext_index(conn)
        name_hits = _name_matches(conn, needle, params)
        # **Nodes whose name matches rank above message bodies, as in `search_vector`.**
        # Measured 2026-12-01: BM25 for `louisville` returned two messages and no Place
        # node, so the entity the corpus actually names was invisible — the user had to
        # guess it existed. Same rule as vector, so the two modes agree on shape.
        node_hits = _node_matches(conn, needle, params)
        # **`bm25` is the index search alone**, on the same rule as `vector`: the name
        # passes around it are Cypher too but are not credited to the full-text index.
        bm25_started = _clock()
        rows = _fetch(
            conn,
            f"MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX {FULLTEXT_INDEX} "
            "FOR $q LIMIT $n) SCORE AS score "
            f"{where}"
            "RETURN m.key AS key, m.ts_utc AS ts_utc, m.platform AS platform, "
            "       m.chat_id AS chat_id, m.sender_name AS sender_name, "
            "       m.is_self AS is_self, m.body AS body, score "
            "ORDER BY score DESC",
            params,
        )
        timings["bm25"] = _ms(bm25_started)
        context = _message_context(conn, [row["key"] for row in rows])

    body_hits = [
        {
            "key": row["key"],
            "ts_utc": row["ts_utc"],
            "platform": row["platform"],
            "thread_key": f"{row['platform']}:{row['chat_id']}",
            "sender_name": row["sender_name"],
            "is_self": row["is_self"],
            "snippet": _snippet(row["body"] or "", needle),
            "score": row.get("score"),
            "match": "body",
            # **Explicit: this row is one Message.** See `_message_context`.
            "node": "Message",
            **context.get(row["key"], {}),
        }
        for row in rows
    ]

    # Nodes first, then name-matched threads, then message evidence — the same order
    # `search_vector` uses, so a mode switch does not rearrange the result.
    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()
    for hit in node_hits + name_hits:
        identity = hit.get("key") or hit.get("thread_key")
        if identity:
            if identity in seen:
                continue
            seen.add(identity)
        ordered.append(hit)
    ordered.extend(h for h in body_hits if h["thread_key"] not in seen)
    hits = ordered

    shown = hits[:limit]
    return {
        "query": needle,
        "mode": "fulltext",
        # **`hits` stays, unchanged, as the flat ordered list.** `sections` is the same list
        # split into nodes and messages — the uniform shape (`SCRATCH-template-scheme` §1) —
        # added alongside so every existing reader (Viewer, MCP, trace) keeps working while
        # they migrate one at a time. `sections.nodes + sections.messages == hits`.
        "hits": shown,
        "sections": _sections(shown),
        "count": len(body_hits),
        "node_count": len({h.get("key") for h in node_hits if h.get("key")}),
        "name_matches": len(name_hits),
        "body_matches": len(body_hits),
        "limit": limit,
        "truncated": len(hits) > limit,
        TIMINGS_KEY: timings,
    }


# --------------------------------------------------------------- vector (semantic)

EMBED_DIMENSIONS = 768

# Measured ceiling on this box: 256 short bodies pass, 320-448 fail, 512 is slower
# than two 256s. Long bodies fail below that, so `_embed_chunk` halves on a 400.
EMBED_BATCH = 128

# **Task prefixes are MODEL-SPECIFIC, so they live beside the model, not as bare literals.**
# The store and the query must be embedded with the prefixes the *current* `EMBED_MODEL`
# expects — mixing models' prefix schemes puts two distributions in one index.
#
#   nomic-embed-text (v1/v1.5):  document `search_document: `   query `search_query: `
#   (the retired embedder used different strings; it is not supported and needs no row here)
#
# Applied in ONE place each — `_doc_text` and `_query_text` — so every writer and reader of
# the `emb`/`emb_profile` indexes agrees. A second literal prefix elsewhere would silently
# drift from these. Source: nomic-embed model card.
EMBED_DOC_PREFIX = "search_document: "
EMBED_QUERY_PREFIX = "search_query: "


def _doc_text(content: str) -> str:
    """A document's string for embedding — the document task prefix, then the content.

    Used by `embed_messages` (bodies) and `embed_profiles` (composed profiles). The profile
    compose string is not a message body, but it is still *a document* to be retrieved, so it
    takes the same prefix; mixing prefixed and unprefixed documents would put two distributions
    in one `emb`/`emb_profile` index and make every score incomparable.
    """
    return EMBED_DOC_PREFIX + (content or "")


def _query_text(needle: str) -> str:
    """A query's string for embedding — the query task prefix, then the words.

    The counterpart of `_doc_text`. A query embedded with the *document* prefix (or none)
    searches in the wrong cone; the split is the whole point of the asymmetry.
    """
    return EMBED_QUERY_PREFIX + (needle or "")


# --------------------------------------------------------------- embed screening

# A body with no subject and no predicate carries no meaning to embed. Measured on
# the live store: 1,185 distinct bodies, and a large tail of `hi`, `ok`, `thanks`.
# Those embed to nearly the same vector, so they crowd every semantic result — the
# "money I owe someone" query returned `hi` three times before this existed.
#
# The test is spaCy POS, not length: `what time is it at` is 19 chars and worthless,
# while `Hetzner is down` is 15 chars and worth keeping. Length alone would drop the
# second and keep the first.
_SCREENER: Any = None

# **A media placeholder, in either dialect.** The Android export writes
# `<Media omitted>`; the browser extension writes `\u200eGIF omitted`. Both are the same
# fact — a media row with no text — and neither is a sentence to embed.
#
# This lives here rather than in the adapter because the screener is the last gate
# before a vector is written, and a store ingested before the adapter learned the bare
# spelling still holds these rows. Screening them here fixes the old rows on the next
# embed pass without a re-ingest.
_BIDI_MARKS = "\u200e\u200f\u202a\u202b\u202c\u202d\u202e"
_MEDIA_PLACEHOLDER = re.compile(
    r"^(?:<[A-Za-z ]+(?: omitted| message)>|[A-Za-z ]+ omitted)$",
    re.IGNORECASE,
)


def _screener() -> Any:
    """The spaCy pipeline, loaded once. `None` if spaCy is unavailable.

    Lazy and cached: loading `en_core_web_sm` costs ~1.9 s, which must not be paid by
    a process that never embeds anything.
    """
    global _SCREENER
    if _SCREENER is None:
        try:
            import spacy

            _SCREENER = spacy.load("en_core_web_sm")
        except Exception:  # noqa: BLE001 - no model, no screening; embed everything
            _SCREENER = False
    return _SCREENER or None


def screen_body(body: str) -> tuple[bool, str]:
    """Should this body be embedded? Returns `(keep, reason)`.

    **Keeps** anything with a noun *and* a verb — a subject and a predicate. That is
    the cheapest honest test of "does this sentence say something".

    **Drops** greetings, acknowledgements and fragments: `hello`, `ok`, `thanks`,
    `im going there`, `what time is it at`. These embed to near-identical vectors and
    crowd every semantic result.

    **Fails open.** No spaCy, or a parse error, keeps the body. A missing vector is a
    silent hole in search; a junk vector is only noise, and noise is visible.
    """
    text = (body or "").strip()
    if not text:
        return False, "empty"

    # **A media placeholder is not a sentence.** `<Media omitted>`, `\u200eGIF omitted`,
    # `<image omitted>` — spaCy tags `Media` as a noun and `omitted` as a verb, so the
    # subject-predicate test below said "keep" and every one of them was embedded. They
    # are identical, so they embed to one vector and crowd every semantic result: a
    # search for "anthropic" returned five `<Media omitted>` rows at the same score.
    #
    # Checked before the parser, because the answer is a fact about the string, not a
    # guess about its grammar.
    if _MEDIA_PLACEHOLDER.match(text.strip(_BIDI_MARKS).strip()):
        return False, "media-placeholder"

    nlp = _screener()
    if nlp is None:
        return True, "no-screener"

    try:
        doc = nlp(text[:2000])
    except Exception:  # noqa: BLE001
        return True, "parse-error"

    has_noun = any(token.pos_ in ("NOUN", "PROPN") for token in doc)
    has_verb = any(token.pos_ in ("VERB", "AUX") for token in doc)

    # A dangling question — `what time is it at`, `where are we` — has a noun and an
    # auxiliary but no content word to embed. The tell is a WH-word plus a pronoun
    # subject and nothing else: no PROPN, no NOUN outside the WH phrase.
    wh = {"what", "when", "where", "who", "why", "how", "which"}
    if doc[0].lower_ in wh and not any(t.pos_ == "PROPN" for t in doc):
        content_nouns = [
            t for t in doc
            if t.pos_ == "NOUN" and t.lemma_.lower() not in {"time", "day", "thing"}
        ]
        if not content_nouns:
            return False, "dangling-question"

    if has_noun and has_verb:
        return True, "subject-predicate"
    if not has_noun and not has_verb:
        return False, "no-content"
    if not has_noun:
        return False, "no-subject"
    return False, "no-predicate"


def _embed(texts: Sequence[str]) -> list[list[float]]:
    """Embed with the local model. Batched at 256 — measured ceiling on this box.

    Ollama returns 400 above ~256 inputs, and 512 is slower than two 256s. The
    model is `models.EMBED_MODEL`; the dimension is read from the response, never
    assumed, because a mismatch silently returns nothing from the index.
    """
    import httpx

    from . import models

    host = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
    out: list[list[float]] = []
    for start in range(0, len(texts), EMBED_BATCH):
        chunk = list(texts[start:start + EMBED_BATCH])
        out.extend(_embed_chunk(host, models.EMBED_MODEL, chunk))
    return out


def embed_query(text: str) -> dict[str, Any]:
    """Embed one term or phrase: words in, the query vector out.

    **This is the ONLY way to make the `$v` a vector leg needs.** Relate has no
    `embed()` function in Cypher, so a `SEARCH … (VECTOR INDEX msg_emb FOR $v LIMIT k)`
    cannot take text — it needs a pre-embedded vector bound as a parameter. Call this
    first, take the `vector` field of the result, and bind it as `$v`:

        v = embed_query("European travel")          ->  {vector: [768 floats], ...}
        run_cypher("... SEARCH m IN (VECTOR INDEX msg_emb FOR $v LIMIT 50) ...",
                   {"v": v["vector"]})

    **A bare list of numbers that is NOT a real embedding returns an empty result with
    no error** — the engine cannot tell a hand-built vector from a genuine one. If a
    vector leg comes back empty, the first thing to check is "did I actually call
    embed_query?". The template runner does this internally (binds `$vec` from the
    `topic` slot); `tools/hybrid_demo.py` shows it end to end.

    **One text, one vector** — a query-side helper, not a batch embedder; the
    store-side pass is `embed_messages`. The dimension is the embed model's own
    (`EMBED_DIMENSIONS`), reported as `dimensions` so a caller can assert before
    binding: a wrong length raises `VectorIndexDimensionalityMismatch` on the query.
    """
    import httpx

    from . import models

    needle = str(text or "").strip()
    if not needle:
        raise ToolError("text is required")
    host = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
    started = time.perf_counter()
    # The query is embedded with the query task prefix, matching the document prefix in
    # `embed_messages`. Unprefixed, a query lands in the wrong cone (`more_docs/EmbedQueryResearch.md` §3).
    vector = _embed([_query_text(needle)])[0]
    return {
        "text": needle,
        "model": models.EMBED_MODEL,
        "dimensions": len(vector),
        # Rounded to 4 dp: a vector at full float precision is ~15,000 chars of JSON
        # that only the statement runner reads — rounding is invisible to cosine
        # ranking and keeps the tool result readable in a trace.
        "vector": [round(component, 4) for component in vector],
        "ms": round((time.perf_counter() - started) * 1000, 1),
        "host": host,
        "usage": (
            "bind the `vector` field as $v: SEARCH m IN (VECTOR INDEX msg_emb FOR $v LIMIT k). "
            "A hand-built list of numbers returns empty with no error — always use this tool. "
            "See tools/hybrid_demo.py for the fused statement."
        ),
    }


def _embed_chunk(host: str, model: str, chunk: list[str]) -> list[list[float]]:
    """Embed one chunk, halving on a 400.

    The ceiling is not a fixed count — it depends on total tokens, so a batch of 256
    short bodies passes while 256 long ones does not. Halving is cheaper than
    guessing a size that is safe for every body length.
    """
    import httpx

    if not chunk:
        return []
    response = httpx.post(
        f"{host}/api/embed",
        # **`keep_alive` is what stops an 87-second first search.** Measured 2026-12-08: the
        # Activity feed showed `search_vector` at 87,000 ms, and the whole of it was a cold
        # load of the embedder — `/api/embed` sends no keep-alive unless asked, so Ollama
        # used its default and evicted the model after every pause. 140 MB held in RAM is
        # the cheap side of this trade, unlike the 5 GB chat model's.
        json={"model": model, "input": chunk, "keep_alive": _embed_keep_alive()},
        timeout=600.0,
    )
    if response.status_code == 400 and len(chunk) > 1:
        middle = len(chunk) // 2
        return _embed_chunk(host, model, chunk[:middle]) + _embed_chunk(
            host, model, chunk[middle:]
        )
    response.raise_for_status()
    return response.json()["embeddings"]


def ensure_name_index(name: str, label: str) -> None:
    """A full-text index on one label's `display_name`, created on first use.

    **Why a full-text index and not `CONTAINS`.** A template slot is a literal substring match,
    so a misspelling is 0 rows. Relate's `~n` fuzzy term is the only edit-distance facility it
    ships, and it only works inside `SEARCH` — which needs an index on the property being
    searched. This is that index, for the two labels a name slot can carry.

    The name is passed by the caller but never by a model: `query._nearest_name` chooses between
    two constants, and the label comes with it.
    """
    try:
        conn = _connect(read_only=False)
        try:
            conn.cursor().execute(
                f"CREATE FULLTEXT INDEX {name} IF NOT EXISTS "
                f"FOR (n:{label}) ON EACH [n.display_name]"
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - already exists, or a locked store
        pass


def _vector_index_ddl(name: str, label: str, prop: str) -> str:
    """The `CREATE VECTOR INDEX` statement — one builder, because the `}}` at the end is a
    trap that bit twice.

    **A `}}` outside an f-string is a single `}`.** `ensure_vector_index` and
    `ensure_profile_indexes` both ended a *plain* string with `}}`, so the emitted Cypher was
    `…{indexConfig: {… 'cosine'}` — one brace short — and the engine answered
    `parse error: expected RightBrace, got "" (EOF)`. Both wrapped that in a bare
    `except: pass`, so the index was simply never created: `msg_emb` existed only because the
    UI path made it another way, and the profile indexes never appeared at all while every
    search against them returned nothing. **A swallow hides the fix, not the fault.**
    """
    return (
        f"CREATE VECTOR INDEX {name} IF NOT EXISTS FOR (n:{label}) ON n.{prop} "
        "OPTIONS {indexConfig: {`vector.dimensions`: "
        f"{EMBED_DIMENSIONS}, `vector.similarity_function`: 'cosine'}}"
        "}"
    )


def ensure_vector_index(conn: Any) -> None:
    """Create the vector index if absent. Same reason as `ensure_fulltext_index`.

    The dimension is `EMBED_DIMENSIONS`, which must match the model. A mismatch does
    not error — the index simply returns nothing — so the constant and the model are
    checked together in `embed_status`.
    """
    try:
        conn.cursor().execute(_vector_index_ddl("msg_emb", "Message", "emb"))
        conn.commit()
    except Exception:  # noqa: BLE001 - already exists, or a read-only connection
        pass


# An entity needs this many mentions before it is worth a vector.
#
# **Removed 2026-12-02: it was my invention.** The owner's model is that a node may be
# single-mention, multi-mention or multi-platform, and all three are worth finding. A floor of 3
# embedded 42 of 225 entities and would have made every node search miss four in five silently.
ENTITY_PROFILE_MIN_MENTIONS = 0


# **L2: one index per label, and a property of its own.** `emb_profile` sits beside `emb`, never
# replacing it: the Message index keeps serving while this one is measured, and dropping the two
# lines here plus an `emb_profile` null-out undoes the whole layer. Index names are constants for
# the same reason `FULLTEXT_INDEX` is — a name a model can choose is a name a model gets wrong.
PROFILE_INDEXES: tuple[tuple[str, str, str], ...] = (
    ("corr_profile_emb", "Correspondent", "emb_profile"),
    ("thread_profile_emb", "Thread", "emb_profile"),
    # **L3 — entities.** One index per label because `FOR (n:Place|Organization|Product)` is
    # accepted and silently builds the wrong thing (measured: it created an index over nothing).
    ("place_profile_emb", "Place", "emb_profile"),
    ("org_profile_emb", "Organization", "emb_profile"),
    ("product_profile_emb", "Product", "emb_profile"),
)


def ensure_profile_indexes(conn: Any) -> None:
    """Both profile vector indexes, created if absent. Same DDL shape, same swallow."""
    for name, label, prop in PROFILE_INDEXES:
        try:
            conn.cursor().execute(_vector_index_ddl(name, label, prop))
            conn.commit()
        except Exception:  # noqa: BLE001 - already exists, or a read-only connection
            pass


def embed_status() -> dict[str, Any]:
    """How much of the store is embedded, and how much disk the vectors cost.

    Two passes, two counts: `missing` is what `embed_messages` would still do,
    `profile_missing` is what `embed_profiles` would still do. `ready` is true only
    when both are zero — it means *nothing left to do*, not *no vectors present*.

    `store_bytes` is the whole `.rl` file, because Relate has no per-property size
    query and the file is the honest number: a store with vectors is ~15x the size
    of the same store without them.
    """
    with _session() as conn:
        total = _scalar(conn, "MATCH (m:Message) RETURN count(m) AS n") or 0
        done = _scalar(
            conn, "MATCH (m:Message) WHERE m.emb IS NOT NULL RETURN count(m) AS n"
        ) or 0
        skipped = _scalar(
            conn,
            "MATCH (m:Message) WHERE m.emb_skipped IS NOT NULL RETURN count(m) AS n",
        ) or 0
        # **The SECOND vector property must be counted, or a flush that leaves profiles
        # behind looks clean.** `embed_profiles` writes `emb_profile` on Thread /
        # Correspondent / entity nodes; before this, `embed_status` reported
        # `embedded: 0` while 838 profile vectors were still on disk (measured
        # 2026-12-07). Reported separately because they are a different pass over
        # different nodes, but a reader must be able to see both.
        profile_embedded = _scalar(
            conn, "MATCH (n) WHERE n.emb_profile IS NOT NULL RETURN count(n) AS n"
        ) or 0
        # **What the profile pass would still do.** `ready` used to test
        # `profile_embedded == 0`, which is backwards: a store with every profile
        # embedded reported `ready: false`, and `scripts/reembed.py` exited 1 on a
        # correctly embedded store. "Ready" means *nothing left to do*, so the
        # question is how many nodes are still pending — the same five queries
        # `embed_profiles` uses to report `remaining`, measured at under 4 ms each.
        profile_missing = sum(
            _scalar(conn, query) or 0
            for query in (
                "MATCH (:Thread)-[:WITH]->(c:Correspondent) "
                "WHERE c.emb_profile IS NULL RETURN count(DISTINCT c) AS n",
                "MATCH (t:Thread) WHERE t.emb_profile IS NULL "
                "AND (t)<-[:IN]-(:Message) RETURN count(DISTINCT t) AS n",
                "MATCH (e:Place) WHERE e.emb_profile IS NULL RETURN count(e) AS n",
                "MATCH (e:Organization) WHERE e.emb_profile IS NULL RETURN count(e) AS n",
                "MATCH (e:Product) WHERE e.emb_profile IS NULL RETURN count(e) AS n",
            )
        )
    from . import models

    path = store_path()
    store_bytes = path.stat().st_size if path.exists() else 0

    # `missing` counts only what the pass would still do, so a store where every
    # meaningful body is embedded reads as ready even though the greetings are not.
    missing = max(0, total - done - skipped)
    # **`ready` means both passes have nothing left to do.** It is not "no vectors
    # exist" — that is what a flush leaves behind, and a flushed store is the opposite
    # of ready. `profile_missing` is the profile pass's own pending count, so this is
    # the same question `embed_profiles` answers with `done`.
    return {
        "total": total,
        "embedded": done,
        "skipped": skipped,
        "missing": missing,
        "profile_embedded": profile_embedded,
        "profile_missing": profile_missing,
        "ready": total > 0 and missing == 0 and profile_missing == 0,
        "model": models.EMBED_MODEL,
        "store_bytes": store_bytes,
        "store_mb": round(store_bytes / 1_000_000, 1),
    }


def embed_messages(
    *,
    limit: int = 5000,
    write_enabled: bool = False,
) -> dict[str, Any]:
    """Embed messages that have no vector yet. The opt-in background pass.

    **Never part of ingest.** Measured on this box: 42 msg/s on short bodies, but
    ~3 msg/s on long ones, so a 200k-message store is hours. Ingest must stay fast;
    this runs when the user asks for it and only touches `m.emb IS NULL`.

    **Screened.** A body with no subject and no predicate (`hi`, `ok`, `thanks`,
    `im going there`) is skipped and stamped `emb_skipped` so it is never re-examined.
    Those bodies embed to near-identical vectors and crowd every semantic result.

    Batched at 128 with a halving retry, and written with one `UNWIND` per batch.
    """
    require(Access.WRITE, write_enabled=write_enabled)
    limit = _clamp(limit, 1, 200_000)

    with _session(read_only=False) as conn:
        rows = _fetch(
            conn,
            "MATCH (m:Message) WHERE m.emb IS NULL AND m.emb_skipped IS NULL "
            "RETURN m.key AS key, m.body AS body LIMIT $n",
            {"n": limit},
        )
        if not rows:
            remaining = _scalar(
                conn,
                "MATCH (m:Message) WHERE m.emb IS NULL "
                "AND m.emb_skipped IS NULL RETURN count(m) AS n",
            ) or 0
            return {"embedded": 0, "skipped": 0, "remaining": remaining,
                    "done": remaining == 0}

        keep: list[dict[str, Any]] = []
        skip: list[str] = []
        for row in rows:
            ok, _reason = screen_body(row["body"] or "")
            (keep if ok else skip).append(row if ok else row["key"])

        payload: list[dict[str, Any]] = []
        if keep:
            # The document task prefix, per `_doc_text` — a query-side reader uses `_query_text`.
            texts = [_doc_text((row["body"] or "")[:4000]) for row in keep]
            vectors = _embed(texts)
            payload = [
                {"key": row["key"], "emb": vector}
                for row, vector in zip(keep, vectors)
            ]
            conn.cursor().execute(
                "UNWIND $rows AS row MATCH (m:Message {key: row.key}) "
                "SET m.emb = row.emb",
                {"rows": payload},
            )

        if skip:
            # Stamped, not deleted: the message stays searchable by fulltext, and the
            # pass never re-examines it. A later screener change can clear the stamp.
            conn.cursor().execute(
                "UNWIND $keys AS k MATCH (m:Message {key: k}) "
                "SET m.emb_skipped = true",
                {"keys": skip},
            )
        conn.commit()

        remaining = _scalar(
            conn,
            "MATCH (m:Message) WHERE m.emb IS NULL "
            "AND m.emb_skipped IS NULL RETURN count(m) AS n",
        ) or 0

    return {
        "embedded": len(payload),
        "skipped": len(skip),
        "remaining": remaining,
        "done": remaining == 0,
    }


def profile_text_correspondent(row: dict[str, Any]) -> str:
    """The composed string a Correspondent is ranked by — not its name.

    **A name is a handle; a profile is meaning.** "Keiran Armstrong" embeds close to every
    other two-word human name, so a name vector buys nothing a `CONTAINS` does not already.
    The platforms and the thread count are what make "who do I talk to about guitar repairs"
    separable from "who is Keiran" — so they are in the string, in the order a person would
    say them.

    **Composed, not concatenated from bodies.** Bodies are L1 and already indexed; repeating
    them here would double the disk for a worse version of the same signal. `Scratch §2`
    rejected blind per-node embedding for the same reason.
    """
    platforms = row.get("platforms") or []
    bits = [row.get("display_name") or ""]
    if platforms:
        bits.append(", ".join(platforms))
    bits.append(f"{row.get('threads') or 0} threads")
    if row.get("last"):
        bits.append(f"last {str(row['last'])[:10]}")
    return " · ".join(b for b in bits if b)


def profile_text_thread(row: dict[str, Any]) -> str:
    """A Thread's profile: its title, its people, its span, its size.

    **The title alone is a trap.** `Eric McLaughlin; 09-01-2025->` embeds as a name and a date;
    the question "what did I discuss with Eric last year" needs *Eric* and *last year* to be in
    the string, which is why the people and the message count are spelled out rather than left
    to the edges.
    """
    bits = [row.get("title") or ""]
    people = [p for p in (row.get("people") or []) if p]
    if people:
        bits.append("with " + ", ".join(people))
    if row.get("platform"):
        bits.append(str(row["platform"]))
    bits.append(f"{row.get('messages') or 0} messages")
    return " · ".join(b for b in bits if b)


def profile_text_entity(row: dict[str, Any]) -> str:
    """An entity's embedded text: **what it is**, in words.

    **Only words go in.** `mention_count`, `first_seen_utc` and `platforms` are *non-vector meta*
    — they live on the node already and are compared as numbers and strings, not by meaning.
    Putting "17" or "2026-03-04" into an embedding produces a vector that is a poor number and no
    meaning. Platforms are the one exception, because `"sms, messenger"` reads as words a person
    would say ("I text them") — but the count and the date never help a semantic query.

    **The kind is in the string.** `AI` lives in this store twice, as a Place and an
    Organization; embedding the bare name makes the two identical, so a query cannot separate
    them.

    No mention bodies: bodies are the message embeds already, they change on every ingest, and a
    node profile that churned every ingest is the one thing the design avoids.
    """
    platforms = row.get("platforms") or []
    bits = [row.get("display_name") or "", str(row.get("kind") or "entity")]
    if platforms:
        bits.append(", ".join(str(p) for p in platforms))
    return " · ".join(b for b in bits if b)


def embed_profiles(
    *,
    limit: int = 5000,
    write_enabled: bool = False,
) -> dict[str, Any]:
    """Embed Correspondents and Threads — **L2** — into `emb_profile`.

    **Why this is a second pass, not part of ingest.** The same reason `embed_messages` is:
    a slow local embed call must never sit in a path a user is waiting on. It reads existing
    nodes and writes one property; no re-ingest, nothing overwritten.

    **Opt-in per node, by a worth-ranking rule.** `Scratch §2`: every node blindly would embed
    the 96 single-mention places into noise. So only a Correspondent with `>= 1` thread and a
    Thread with `>= 1` message is written — the ones a search could plausibly rank.

    **Not screened by `screen_body`.** That rule wants a noun and a verb, and a profile is a
    label phrase — it would drop every one of them. The composed strings already say what the
    node is; there is no `got it, thanks.` here to suppress.

    Idempotent: only nodes with `emb_profile IS NULL` are read, so a second call finishes a
    first and a third does nothing.
    """
    require(Access.WRITE, write_enabled=write_enabled)
    limit = _clamp(limit, 1, 200_000)

    with _session(read_only=False) as conn:
        ensure_profile_indexes(conn)

        correspondents = _fetch(
            conn,
            # **The edge is `(Thread)-[:WITH]->(Correspondent)`** — `writer.py` MERGEs it that
            # way. The reverse direction returns 0 rows and raises nothing, which is the
            # documented key-shaped trap in an edge: it read as "no correspondent has a
            # thread" and embedded nothing.
            "MATCH (t:Thread)-[:WITH]->(c:Correspondent) "
            "MATCH (t)<-[:IN]-(m:Message) "
            "WHERE c.emb_profile IS NULL "
            "RETURN c.key AS key, c.display_name AS display_name, c.platforms AS platforms, "
            "       count(DISTINCT t) AS threads, max(m.ts_utc) AS last "
            "GROUP BY c.key, c.display_name, c.platforms "
            "LIMIT $n",
            {"n": limit},
        )
        threads = _fetch(
            conn,
            "MATCH (t:Thread)<-[:IN]-(m:Message) "
            "WHERE t.emb_profile IS NULL "
            "OPTIONAL MATCH (t)-[:WITH]-(c:Correspondent) "
            "RETURN t.key AS key, t.title AS title, t.platform AS platform, "
            "       count(DISTINCT m) AS messages, collect(DISTINCT c.display_name) AS people "
            "LIMIT $n",
            {"n": limit},
        )

        # **Every entity, whatever its mention count.** The owner's rule (2026-12-02): a node can
        # be single-mention, multi-mention or multi-platform, and a merged node is just the
        # multi-platform case — all three are nodes worth finding. A `>= 3 mentions` floor was
        # tried first and was **my invention, not a requirement**: it embedded 42 of 225 entities and
        # would have made any node search silently miss four out of five. Dial back later if the
        # disk or the noise says to; do not start there.
        entities: dict[str, list[dict[str, Any]]] = {}
        for label in ("Place", "Organization", "Product"):
            entities[label] = _fetch(
                conn,
                f"MATCH (e:{label}) WHERE e.emb_profile IS NULL "
                "RETURN e.key AS key, e.display_name AS display_name, "
                f"       '{label}' AS kind, coalesce(e.mention_count, 0) AS mentions, "
                "       e.platforms AS platforms, e.first_seen_utc AS first_seen "
                "LIMIT $n",
                {"n": limit},
            )

        written = {"Correspondent": 0, "Thread": 0, "Place": 0, "Organization": 0, "Product": 0}
        bundles = [
            ("Correspondent", correspondents, profile_text_correspondent),
            ("Thread", threads, profile_text_thread),
        ] + [
            (label, rows, profile_text_entity) for label, rows in entities.items()
        ]
        for label, rows, compose in bundles:
            if not rows:
                continue
            texts = [_doc_text(compose(row)[:2000]) for row in rows]
            vectors = _embed(texts)
            payload = [
                {"key": row["key"], "emb": vector}
                for row, vector in zip(rows, vectors)
            ]
            # **One `UNWIND` per label, not one `execute` per node** — the measured lesson
            # from `flush_embeddings`: a per-node write is ~35x slower on this engine.
            conn.cursor().execute(
                f"UNWIND $rows AS row MATCH (n:{label} {{key: row.key}}) "
                "SET n.emb_profile = row.emb",
                {"rows": payload},
            )
            written[label] = len(payload)
        conn.commit()

        remaining_correspondents = (
            _scalar(
                conn,
                "MATCH (:Thread)-[:WITH]->(c:Correspondent) WHERE c.emb_profile IS NULL "
                "RETURN count(DISTINCT c) AS n",
            ) or 0
        )
        remaining_threads = _scalar(
            conn,
            "MATCH (t:Thread) WHERE t.emb_profile IS NULL "
            "AND (t)<-[:IN]-(:Message) RETURN count(DISTINCT t) AS n",
        ) or 0
        remaining_entities = sum(
            _scalar(
                conn,
                f"MATCH (e:{label}) WHERE e.emb_profile IS NULL RETURN count(e) AS n",
            ) or 0
            for label in ("Place", "Organization", "Product")
        )
        remaining = remaining_correspondents + remaining_threads + remaining_entities

    return {
        "embedded_correspondents": written["Correspondent"],
        "embedded_threads": written["Thread"],
        "embedded_entities": (
            written["Place"] + written["Organization"] + written["Product"]
        ),
        "embedded": sum(written.values()),
        "remaining": remaining,
        "done": remaining == 0,
    }


def _rename_with_retry(src: Path, dst: Path, *, what: str = "store") -> None:
    """`src.rename(dst)`, retrying the Windows share-violation while a handle lingers.

    **Why this exists.** On Windows, renaming `graph.rl` fails with `WinError 32`
    ("being used by another process") whenever *any* handle to the file is still open —
    including a read-only connection another request thread holds, or a memory map the
    engine has not released yet after `.close()`. Measured 2026-12-07: the flush rebuilt
    a correct 1.3 MB store but `path.rename(backup)` threw `PermissionError`, so Delete
    Embeds 500'd while the app was up, and only worked once the app was stopped.

    The lock is transient (a concurrent read finishing, or GC releasing a handle), so a
    short backoff — the same schedule `_connect` uses for `storage locked` — clears it
    in almost every case. If it never clears, raise a `ToolError` naming the fix rather
    than letting a raw `PermissionError` become an opaque 500.
    """
    last: Exception | None = None
    for delay in (0.0, *_LOCK_RETRY_SECONDS, 1.5, 2.0):
        if delay:
            time.sleep(delay)
        try:
            src.rename(dst)
            return
        except PermissionError as exc:  # WinError 32: share violation
            last = exc
            import gc
            gc.collect()  # nudge a lingering mmap handle from a just-closed conn
    raise ToolError(
        f"could not swap the {what}: {src.name} is locked by another process "
        f"(Windows WinError 32). Close the app (the running server holds the store "
        f"open) and try Delete Embeds again. The store was NOT modified: {dst.name} "
        f"is the untouched original."
    ) from last


def flush_embeddings(
    *,
    write_enabled: bool = False,
    confirm: bool = False,
) -> dict[str, Any]:
    """Delete every vector **and reclaim the disk**. Destructive.

    **Why this rewrites the store instead of nulling a property.** Measured on this
    engine: `SET m.emb = null` frees nothing — the file *grows*, because Relate
    appends to the WAL and has no compaction. `DROP INDEX` frees nothing either.
    The only thing that reclaims is writing the graph into a fresh file.

    So: read every node and relationship, write them into a sibling `.rl` with no
    `emb`/`emb_profile`/`emb_skipped`, then swap it in. The original is kept as `.rl.bak`
    until the swap succeeds, so a failure mid-way leaves the store intact.

    **All THREE vector properties are stripped.** `emb` is the Message vector;
    `emb_profile` is the Thread/Correspondent/entity profile vector written by
    `embed_profiles`; `emb_skipped` is the screener's stamp. Omitting `emb_profile` from
    the strip left 838 profile vectors behind on a real store (42.9 MB -> only 28.7 MB
    after "delete every vector", measured 2026-12-07).

    **Measured on the live store: 64.7 MB -> 3.6 MB in 1.9 s**, 3,113 nodes and
    3,183 edges kept. Three things made it fast, each found by timing a phase:

    1. One `UNWIND` per label, not one `execute()` per node (207 s -> 51 s).
    2. Edges grouped by **endpoint labels**, so the planner uses the key index
       instead of scanning every node per edge (51 s -> 1.9 s).
    3. The scratch file must end in `.rl` — `graph.rl.flush` is read as a
       *directory* store and the rebuild silently produced an empty graph.
    """
    require(Access.DESTRUCTIVE, write_enabled=write_enabled, confirmed=confirm)

    # **Phase rows, written before each destructive step.** This is the bug this
    # instrumentation exists for: a flush once left the store truncated, and nothing on
    # disk said which step died. A row lands *before* the step it names, so the last line
    # in `ui.activity.jsonl` is the phase that failed. Best-effort — a log must never
    # break the flush.
    from . import ui_log

    started = time.perf_counter()

    path = store_path()
    if not path.exists():
        raise ToolError(f"no store at {path}")

    before = path.stat().st_size
    ui_log.append(
        f"flush start · {before / 1_000_000:.1f} MB · {path.name}",
        phase="start", bytes=before,
    )
    # **The scratch name must END IN `.rl`.** Relate decides file-vs-directory store
    # from the extension: `graph.rl.flush` is read as a *directory* store, so the
    # rebuild silently wrote into a folder and the swap produced an empty graph.
    # `graph.flush.rl` is a file store, which is what we want.
    scratch = path.parent / (path.stem + ".flush.rl")
    backup = path.parent / (path.stem + ".bak.rl")
    for stale in (scratch, backup):
        if stale.is_file():
            stale.unlink()
        elif stale.is_dir():
            import shutil as _shutil

            _shutil.rmtree(stale)

    # 1. Read everything out of the live store.
    source = _connect(read_only=True)
    try:
        cur = source.cursor()
        cur.execute(
            "MATCH (n) RETURN labels(n) AS labels, properties(n) AS props"
        )
        nodes = [dict(row) for row in cur.fetchall()]
        cur.execute(
            "MATCH (a)-[r]->(b) RETURN type(r) AS type, properties(r) AS props, "
            "       a.key AS from_key, b.key AS to_key, "
            "       labels(a) AS from_labels, labels(b) AS to_labels"
        )
        edges = [dict(row) for row in cur.fetchall()]
        for edge in edges:
            # The first label is enough: every node in this store has exactly one
            # real label, and `:Merged` is an additive marker.
            from_labels = edge.pop("from_labels", None) or []
            to_labels = edge.pop("to_labels", None) or []
            edge["from_label"] = from_labels[0] if from_labels else ""
            edge["to_label"] = to_labels[0] if to_labels else ""
    finally:
        source.close()

    # 2. Write them into a fresh file, minus the vectors.
    #
    # **Batched, not per-node.** Measured: 6,300 individual `execute()` calls took
    # 207 s. One `UNWIND` per label and one per edge type takes seconds, because the
    # cost is the round trip, not the row.
    import relate

    target = relate.connect(str(scratch))
    try:
        cur = target.cursor()

        # Group by label set: a Cypher label is part of the statement, so nodes with
        # different labels cannot share one UNWIND.
        by_label: dict[str, list[dict[str, Any]]] = {}
        for node in nodes:
            labels = [label for label in (node["labels"] or []) if label]
            props = {
                key: value
                for key, value in (node["props"] or {}).items()
                # **`emb_profile` MUST be here.** It is the second vector property
                # (`embed_profiles` writes Thread/Correspondent/entity vectors). Leaving it
                # out of this strip list meant a "delete every vector" flush silently kept
                # 838 profile vectors and the store stayed ~26 MB above its clean size —
                # measured 2026-12-07: 42.9 -> 28.7 MB instead of -> ~3 MB. `emb` is the
                # Message vector, `emb_profile` the node-profile vector, `emb_skipped` the
                # screener's stamp; all three are vector-pass state and none is graph data.
                if key not in ("emb", "emb_profile", "emb_skipped")
            }
            if not labels or "key" not in props:
                continue
            by_label.setdefault(":".join(labels), []).append(props)

        for label_text, rows in by_label.items():
            for start in range(0, len(rows), 500):
                cur.execute(
                    f"UNWIND $rows AS props CREATE (n:{label_text}) SET n = props",
                    {"rows": rows[start:start + 500]},
                )
        target.commit()

        # Key indexes before the edges: `MATCH (a {key: $f})` without one is a full
        # scan per edge, which is what made the first version slow.
        for label_text in by_label:
            try:
                cur.execute(
                    f"CREATE INDEX IF NOT EXISTS FOR (n:{label_text}) ON (n.key)"
                )
            except Exception:  # noqa: BLE001 - a label with no key property
                pass
        target.commit()

        # **Edges are grouped by endpoint labels, not just by type.** An unlabelled
        # `MATCH (a {key: row.f})` scans every node in the store, and measured at
        # 3,000 edges that is 83 s of the 51 s total. With both labels named the
        # planner uses the key index and the same work takes under a second.
        by_type: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for edge in edges:
            if not edge.get("from_key") or not edge.get("to_key"):
                continue
            from_label = edge.get("from_label") or ""
            to_label = edge.get("to_label") or ""
            by_type.setdefault(
                (edge["type"], from_label, to_label), []
            ).append({"f": edge["from_key"], "t": edge["to_key"]})

        for (edge_type, from_label, to_label), rows in by_type.items():
            a = f"(a:{from_label})" if from_label else "(a)"
            b = f"(b:{to_label})" if to_label else "(b)"
            for start in range(0, len(rows), 500):
                cur.execute(
                    f"UNWIND $rows AS row MATCH {a} WHERE a.key = row.f "
                    f"MATCH {b} WHERE b.key = row.t "
                    f"CREATE (a)-[:{edge_type}]->(b)",
                    {"rows": rows[start:start + 500]},
                )
        target.commit()
    finally:
        target.close()

    # 3. Swap. The backup is kept until the rename succeeds.
    #
    # **Two rows, because this is the destructive window.** Between `path.rename` and
    # `scratch.rename` the live store does not exist. If the process dies here the last
    # row says `swap` and the recovery is `graph.bak.rl` -> `graph.rl`. Nothing else in
    # this function removes the original.
    ui_log.append(
        f"flush swap · {len(nodes)} nodes, {len(edges)} edges -> backup",
        phase="swap", nodes=len(nodes), edges=len(edges), bytes=before,
    )
    # **The live file must be moved aside before the scratch can take its name, and this
    # is the rename that failed on Windows while the app held a handle.** Retry it: a
    # concurrent read finishing, or GC releasing a just-closed connection's mmap, clears
    # the share violation in a moment. If it truly cannot move, raise a clear ToolError
    # (the store is untouched — only the scratch exists beside it).
    _rename_with_retry(path, backup, what="live store")
    try:
        _rename_with_retry(scratch, path, what="graph")
    except Exception as exc:
        ui_log.append(
            f"flush swap FAILED ({type(exc).__name__}) · backup restored",
            status="error", phase="swap",
        )
        _rename_with_retry(backup, path, what="restored store")
        raise

    # **Verify before the backup is deleted.** The old code unlinked the only surviving
    # copy on the assumption the rename had landed a good file. It had not always: a
    # rebuild that wrote an empty or unreadable store reported success and the backup
    # went with it. Reopen and count first; a mismatch restores and raises.
    try:
        check = _connect(read_only=True)
        try:
            found = check.cursor().execute(
                "MATCH (n) RETURN count(n) AS n"
            ).fetchall()[0]["n"]
        finally:
            check.close()
    except Exception as exc:  # noqa: BLE001 - an unopenable store is the failure
        found = None
        ui_log.append(
            f"flush verify FAILED ({type(exc).__name__}) · backup restored",
            status="error", phase="verify",
        )

    if found != len(nodes):
        # Put the good graph back. The backup has not been unlinked, so this is safe.
        try:
            path.unlink()
        except OSError:
            pass
        _rename_with_retry(backup, path, what="restored store")
        ui_log.append(
            f"flush ABORTED · rebuilt {found} nodes, expected {len(nodes)} · "
            f"graph.rl restored from backup",
            status="error", phase="verify", nodes=found, expected=len(nodes),
        )
        raise ToolError(
            f"flush rebuilt {found} of {len(nodes)} nodes; the store was restored "
            f"from {backup.name}"
        )

    ui_log.append(
        f"flush verify ok · {found} nodes present",
        phase="verify", nodes=found,
    )
    backup.unlink()

    # 4. Recreate **the whole schema**, not just the search indexes.
    #
    # The rebuild copies nodes and edges, not indexes. Recreating only the indexes
    # for labels that happen to hold nodes loses `place_key` and friends on a store
    # whose entity legs are empty — a real bug the fidelity test caught. `_SCHEMA`
    # is the one list of every index this app creates, so replay it.
    from .writer import _SCHEMA

    restored = _connect(read_only=False)
    try:
        for statement in _SCHEMA:
            try:
                restored.cursor().execute(statement)
            except Exception:  # noqa: BLE001 - already exists
                pass
        restored.commit()
    finally:
        restored.close()

    after = path.stat().st_size
    ui_log.append(
        f"flush done · {before / 1_000_000:.1f} -> {after / 1_000_000:.1f} MB · "
        f"{len(nodes)} nodes, {len(edges)} edges kept",
        ms=(time.perf_counter() - started) * 1000,
        phase="done", nodes=len(nodes), edges=len(edges),
        bytes_before=before, bytes_after=after,
    )
    return {
        "flushed": True,
        "nodes": len(nodes),
        "edges": len(edges),
        "bytes_before": before,
        "bytes_after": after,
        "mb_before": round(before / 1_000_000, 1),
        "mb_after": round(after / 1_000_000, 1),
        "reclaimed_mb": round((before - after) / 1_000_000, 1),
    }


# `search_vector` returns at most this many **message** rows, after the node rows — and
# at most one per thread (see `per_thread` in `search_vector`), so this is a cap on
# *distinct conversations*, not on messages. The vector leg always finds `limit` messages
# relevant or not; measured 2026-12-01, 40 of them drowned the node rows that answered the
# question. A query that matches no node still gets ten.
MSG_CAP = 10


def search_vector(
    query: str,
    *,
    # **Default 10, matching `search_fulltext`.** Same reason: the chat feeds its
    # rows back to the model, and `MSG_CAP` already caps the message section at ten,
    # so a bigger `limit` buys nothing but context cost.
    limit: int = 10,
    platform: str | None = None,
) -> dict[str, Any]:
    """Meaning: nearest-message vector search when the exact words are unknown.

    Needs an embed pass. Always returns `limit` rows, relevant or not — read the `score` band.

    **A message finder, not a question answerer.** It returns messages ranked by similarity and
    cannot count, group, join or name anyone. If the user asked a question rather than for a
    passage — "what do I talk about", "who stopped calling", "what goes with what" — use
    `run_cypher_template`; it fuses this same vector leg with words and graph hops. Use this raw
    tool only when you want bare message similarity with no structure.

    **The node rows here are NAME matches, not semantic ones.** `node_count` and
    `name_matches` count nodes whose `display_name`/`title` contains the query text. This tool
    searches `msg_emb` only — it never touches a profile index.

    **Nodes ARE searchable by meaning, just not by this tool.** Thread, Correspondent, Place,
    Organization and Product each carry `emb_profile` and their own index
    (`thread_profile_emb`, `corr_profile_emb`, `place_profile_emb`, `org_profile_emb`,
    `product_profile_emb`). To search one, use `run_cypher` with
    `SEARCH p IN (VECTOR INDEX place_profile_emb FOR $v LIMIT 20)` and a `$v` from
    `embed_query`; `kb(query="search a place by meaning")` has the full statement.

    **But a node vector is a NAME, not a topic.** The profile embeds the node's name and
    kind, so it finds a name you half-remember and never what the thing does: 'Cloudflare'
    matches "cloud infrastructure company", while "car brands" returns Department of
    Transport. For a topic, search messages here and hop to the entity.
    """
    if not query or not str(query).strip():
        raise ToolError("query is required")
    needle = str(query).strip()
    limit = _clamp(limit, 1, 200)

    status = embed_status()
    if status["embedded"] == 0:
        raise ToolError(
            "vector store empty — run embeds in the Ingest modal, then try again"
        )

    timings: dict[str, float] = {}
    embed_started = _clock()
    vector = _embed([_query_text(needle)])[0]
    timings["embed"] = _ms(embed_started)

    # `q` is for `_name_matches`, which shares the params dict.
    params: dict[str, Any] = {"q": needle, "vec": vector, "n": limit}
    clauses: list[str] = []
    if platform and str(platform).strip():
        clauses.append("m.platform = $platform")
        params["platform"] = str(platform).strip()
    platform_clause = _platform_clause("m", params)
    if platform_clause:
        clauses.append(platform_clause)
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""

    with _timed_session(timings, read_only=False) as conn:
        ensure_vector_index(conn)
        # Names first, for the same reason as `search_fulltext`: a person's name is
        # not in any message body, so a vector search for it would miss the person.
        name_hits = _name_matches(conn, needle, params)
        # **Full nodes carrying the term rank above every message.** Measured 2026-12-01:
        # `garmin` returned five real Garmin Fenix messages and nothing else, so nothing
        # said Garmin Fenix is a Product; `elastic` found the Organisation only by luck,
        # through a sender's email address. This pass is a **name** match, not a semantic
        # one — it is the only way a node reaches this tool's rows, because the vector leg
        # below searches `msg_emb` and nothing else. Node *meaning* search is a separate
        # index per label; see `kb("vectors")` and the docstring.
        node_hits = _node_matches(conn, needle, params)
        # **`vector` is the index search alone.** The timing wraps this one `_fetch` and
        # nothing else, so "9 ms of vector search" is a claim about Relate, not about the
        # two name passes above it — those are Cypher too, and they stay in the call's
        # wall time rather than being credited to the vector index.
        vector_started = _clock()
        rows = _fetch(
            conn,
            "CALL db.index.vector.queryNodes('msg_emb', $n, $vec) "
            "YIELD node AS m, score "
            f"{where}"
            "RETURN m.key AS key, m.ts_utc AS ts_utc, m.platform AS platform, "
            "       m.chat_id AS chat_id, m.sender_name AS sender_name, "
            "       m.is_self AS is_self, m.body AS body, score "
            "ORDER BY score DESC",
            params,
        )
        timings["vector"] = _ms(vector_started)
        context = _message_context(conn, [row["key"] for row in rows])

    body_hits = [
        {
            "key": row["key"],
            "ts_utc": row["ts_utc"],
            "platform": row["platform"],
            "thread_key": f"{row['platform']}:{row['chat_id']}",
            "sender_name": row["sender_name"],
            "is_self": row["is_self"],
            "snippet": (row["body"] or "")[:200],
            "score": row.get("score"),
            "match": "body",
            # Same shape as `search_fulltext`, because a mode switch must not rearrange
            # what the model is told about a hit.
            "node": "Message",
            **context.get(row["key"], {}),
        }
        for row in rows
    ]

    # **Three tiers, and the order is the product decision.** Full nodes carrying the term
    # first (a Thread / Correspondent / entity whose *name* matched), then the remaining
    # name hits, then the message evidence. `node_hits` can repeat a thread `name_hits`
    # already produced, so dedupe on identity; messages are never dropped, because they are
    # the evidence for the nodes above them.
    seen: set[str] = set()
    ordered: list[dict[str, Any]] = []
    for hit in node_hits + name_hits:
        identity = hit.get("key") or hit.get("thread_key")
        if identity:
            if identity in seen:
                continue
            seen.add(identity)
        ordered.append(hit)
    # **One message per thread, best score wins.** Vector search over messages always
    # finds `limit` of them, and a long conversation supplies many — measured 2026-12-01,
    # `almeida` gave ten messages from four threads, three of which were the same repeated
    # `got it, thanks.` in one Messenger thread. A thread is one row here for the same
    # reason it is one row in `search_fulltext`: the user clicks it and reads the rest.
    #
    # This is what bounds a 440-message thread: it can contribute one row, not forty.
    per_thread: list[dict[str, Any]] = []
    seen_threads: set[str] = set()
    for hit in body_hits:
        thread = hit["thread_key"]
        if thread in seen_threads:
            continue
        seen_threads.add(thread)
        per_thread.append(hit)

    ordered.extend(per_thread[:MSG_CAP])
    hits = ordered

    node_count = len({h.get("key") for h in node_hits if h.get("key")})

    shown = hits[:limit]
    return {
        "query": needle,
        "mode": "vector",
        # `hits` unchanged, `sections` added beside it — see `search_fulltext`.
        "hits": shown,
        "sections": _sections(shown),
        # **`count` stays the message count.** The UI and the chat both show it as "rows";
        # a 4B reading "40" when most rows are nodes would answer the wrong question.
        # **`count` is what the user can see**, not what the index fetched. It was
        # `len(body_hits)`, which at `limit=200` reported 200 messages while ten rows came
        # back — and the UI and a 4B both read this number as "messages found".
        "count": len(per_thread[:MSG_CAP]),
        # **`node_name_matches` is the honest name.** It counts nodes whose *name* contains
        # the query text — not nodes found by meaning, which this tool cannot do. The old
        # `node_count` read as "nodes the vector search found" and was kept only so an
        # existing bench log still parses; nothing should read it.
        "node_name_matches": node_count,
        "node_count": node_count,
        "name_matches": len(name_hits),
        "body_matches": len(body_hits),
        "limit": limit,
        "truncated": len(hits) > limit,
        "coverage": {"embedded": status["embedded"], "total": status["total"]},
        TIMINGS_KEY: timings,
    }


def message_view(message_key: str) -> dict[str, Any]:
    """One message in full, with its thread, attachments and what it replies to.

    The Viewer's `node` state for a message. Bodies are returned whole here —
    this is one message, not a page of them.
    """
    if not message_key or not str(message_key).strip():
        raise ToolError("message_key is required")
    key = str(message_key).strip()

    with _session() as conn:
        rows = _fetch(
            conn,
            "MATCH (m:Message {key: $k}) "
            "OPTIONAL MATCH (m)-[:IN]->(t:Thread) "
            "RETURN m.key AS key, m.platform AS platform, m.chat_id AS chat_id, "
            "       m.ts_utc AS ts_utc, m.sender_name AS sender_name, "
            "       m.sender_id AS sender_id, m.body AS body, m.is_self AS is_self, "
            "       m.raw_kind AS raw_kind, m.has_attachments AS has_attachments, "
            "       t.key AS thread_key, t.title AS thread_title",
            {"k": key},
        )
        if not rows:
            raise ToolError(f"no message with key {key!r}")
        if _PLATFORMS is not None and rows[0].get("platform") not in _PLATFORMS:
            raise ToolError(
                f"message {key!r} is from {rows[0].get('platform')!r}, "
                "which is hidden by the source filter"
            )

        reply = _fetch(
            conn,
            "MATCH (m:Message {key: $k})-[:REPLY_TO]->(r:Message) "
            "RETURN r.key AS key, r.ts_utc AS ts_utc, r.sender_name AS sender_name, "
            "       r.body AS body",
            {"k": key},
        )
        attachments = _attachments_for(conn, [key])

    message = rows[0]
    message["attachments"] = attachments.get(key, [])
    message["reply_to"] = reply[0] if reply else None
    return message


def viewer_node(key: str, *, skip: int = 0, limit: int = 50) -> dict[str, Any]:
    """Open ONE node in the Viewer, whatever kind it is — the unified `key` -> pane tool.

    The agent gets a single key (from a search row, a template row, or the user) and asks
    "show me that". This dispatches on what the key *is* and returns the shape the Viewer
    renders for it, tagged with `type` so a caller knows which pane opened:

      - `Message`  (`platform:chat_id:message_id`, two colons) -> the full message, its thread,
        attachments and `reply_to` (this is `message_view`).
      - `Thread`   (`platform:chat_id`, one colon)             -> the thread's messages, paged,
        with its correspondents and span (this is `thread_arc`). `skip`/`limit` apply.
      - an entity / attachment (`person:`/`place:`/`organization:`/`product:`/`attachment:`)
        -> the node itself with its mention/thread context.

    **Why one tool.** `thread_arc` and `message_view` both answer "open this key"; splitting
    them made the agent guess which to call from the key's shape. One entry point removes the
    guess. The two remain as internal functions because the UI routes (`/api/thread`,
    `/api/message`) return their exact shapes and the Viewer is built against them.
    """
    if not key or not str(key).strip():
        raise ToolError("key is required")
    raw = str(key).strip()
    head = raw.split(":", 1)[0].lower()

    # An entity/attachment key has a known prefix; dispatch those first so a `person:` key is
    # never mistaken for a thread (`person:` splits to a 1-colon string too).
    if head in {"person", "place", "organization", "org", "product", "attachment"}:
        result = _viewer_entity(raw)
        result["type"] = result.get("type") or "Node"
        return result

    # A Message key is `platform:chat_id:message_id` — at least two colons.
    if raw.count(":") >= 2:
        message = message_view(raw)
        return {"type": "Message", "message": message, **message}

    # Anything else with a platform prefix is a Thread (`platform:chat_id`).
    thread = thread_arc(raw, skip=skip, limit=limit)
    return {"type": "Thread", **thread}


def _viewer_entity(key: str) -> dict[str, Any]:
    """An entity/attachment node with the context the Viewer shows beside it."""
    with _session() as conn:
        rows = _fetch(
            conn,
            "MATCH (n {key: $k}) "
            "RETURN n.key AS key, labels(n) AS labels, n.display_name AS display_name, "
            "       n.platforms AS platforms, n.platform AS platform "
            "LIMIT 1",
            {"k": key},
        )
        if not rows:
            raise ToolError(f"wrong node key: no node {key!r}")
        node = rows[0]
        mentions = _scalar(
            conn,
            "MATCH (m:Message)-[:MENTIONS]->(n {key: $k}) RETURN count(m) AS n",
            {"k": key},
        ) or 0
    node["mention_count"] = mentions
    return node


# Labels that mark a node rather than describe its kind. `Merged` is additive — a
# merged Correspondent is still a Correspondent — so it must not appear in the
# Toggles modal as a switchable node type of its own.
_MARKER_LABELS = frozenset({"Merged"})


def types_present() -> dict[str, Any]:
    """Node and edge types that actually hold data, with counts.

    Populates the Toggles modal. A type with zero rows is omitted rather than
    listed as empty — a toggle that draws nothing is a lie about the store.

    Marker labels (`Merged`) are skipped: they are additive annotations on a node
    that already has its real type, and `db.labels()` cannot tell the two apart.
    """
    node_types: list[dict[str, Any]] = []
    edge_types: list[dict[str, Any]] = []
    with _session() as conn:
        for row in _fetch(conn, "CALL db.labels()"):
            label = row["label"]
            if label in _MARKER_LABELS:
                continue
            count = _scalar(conn, "MATCH (n) WHERE $lbl IN labels(n) RETURN count(n) AS n",
                            {"lbl": label}) or 0
            if count:
                node_types.append({"type": label, "count": count})

        for row in _fetch(conn, "CALL db.relationshipTypes()"):
            rel = row["relationshipType"]
            count = _scalar(conn, "MATCH ()-[r]->() WHERE type(r) = $t RETURN count(r) AS n",
                            {"t": rel}) or 0
            if count:
                edge_types.append({"type": rel, "count": count})

    return {
        "node_types": sorted(node_types, key=lambda t: t["type"]),
        "edge_types": sorted(edge_types, key=lambda t: t["type"]),
    }


# Alias prefixes the scrub gate writes (`scrub.AliasMap`): `PHONE-1`, `EMAIL-2`.
_ALIAS_PREFIXES: dict[str, str] = {
    "PHONE": "phones",
    "EMAIL": "emails",
    "ADDR": "addresses",
    "CARD": "card_numbers",
}
_ALIAS_RE = re.compile(r"\b(PHONE|EMAIL|ADDR|CARD)-(\d+)\b")


def evidence_counts() -> dict[str, Any]:
    """The evidence panel: what was withheld, and what is not plain text.

    `withheld` counts **distinct aliases**, not messages — "we withheld 14 phone
    numbers" is the claim, and one number repeated across 30 messages is one
    number. Aliases are recovered by scanning bodies for the `PHONE-1` shape,
    which is the only trace the scrub gate leaves by design.

    Blocked messages are absent from the store by construction, so they cannot be
    counted here; the ingest report is the record for those.
    """
    with _session() as conn:
        bodies = _fetch(
            conn,
            "MATCH (m:Message) "
            "WHERE m.body CONTAINS 'PHONE-' OR m.body CONTAINS 'EMAIL-' "
            "   OR m.body CONTAINS 'ADDR-' OR m.body CONTAINS 'CARD-' "
            "RETURN m.body AS body",
        )
        non_text = {
            row["kind"]: row["n"]
            for row in _fetch(
                conn,
                "MATCH (m:Message) WHERE m.raw_kind <> 'text' "
                "RETURN m.raw_kind AS kind, count(m) AS n ORDER BY n DESC",
            )
        }
        platforms = {
            row["platform"]: row["n"]
            for row in _fetch(
                conn,
                "MATCH (m:Message) RETURN m.platform AS platform, count(m) AS n "
                "ORDER BY n DESC",
            )
        }
        totals = {
            "messages": _scalar(conn, "MATCH (m:Message) RETURN count(m) AS n") or 0,
            "threads": _scalar(conn, "MATCH (t:Thread) RETURN count(t) AS n") or 0,
            "correspondents":
                _scalar(conn, "MATCH (c:Correspondent) RETURN count(c) AS n") or 0,
            "attachments":
                _scalar(conn, "MATCH (a:Attachment) RETURN count(a) AS n") or 0,
        }

    seen: dict[str, set[str]] = {kind: set() for kind in _ALIAS_PREFIXES.values()}
    for row in bodies:
        for prefix, number in _ALIAS_RE.findall(row["body"] or ""):
            seen[_ALIAS_PREFIXES[prefix]].add(f"{prefix}-{number}")

    withheld = {kind: len(values) for kind, values in seen.items() if values}

    return {
        **totals,
        "withheld": withheld,
        "withheld_total": sum(withheld.values()),
        "non_text": non_text,
        "non_text_total": sum(non_text.values()),
        "platforms": platforms,
    }


def kb(section: str | None = None, query: str | None = None) -> dict[str, Any]:
    """The app itself, and store counts: usage docs, exporting, privacy, how much is stored.

    **Pass `query` with the user's own words** ("how do I turn on embeddings"). It returns
    up to three matching sections in full. Leave it empty only to list the topics.

    `section=<id>` still reads one exact topic. Ids are opaque slugs — prefer `query`.
    """
    # Imported here, not at module level: `kb.py` imports `tools` for `evidence_counts`
    # and `ToolError`, so a top-level import in both directions would be circular.
    from . import kb as kb_module

    return kb_module.kb(section, query)


# **`query` is a free string now, and the section enum is gone.** Measured 2026-12-08: even
# with the ids enumerated in the schema, a 4B asked "how do I turn on embeddings" picked a
# section that merely contains the word "search" and invented a settings toggle. Listing 19
# ids was the wrong lever — it gives the model MORE to guess between. BM25 over the docs does
# the routing with no guessing at all, so the schema asks for the question instead of an id.
def _kb_with_schema(section: str | None = None, query: str | None = None) -> dict[str, Any]:
    """The app itself, and store counts: usage docs, exporting, privacy, how much is stored.

    Pass `query` with the user's words — the best-matching sections come back in full.
    """
    return kb(section, query)


_KB_SCHEMA_OVERRIDE: dict[str, Any] = {
    "query": {
        "type": "string",
        "description": (
            "The user's question in their own words, e.g. 'how do I turn on embeddings'. "
            "Returns the best-matching sections in full."
        ),
    },
    "section": {
        "type": "string",
        "description": (
            "Optional exact topic id, only if you already know it. Prefer `query`."
        ),
    },
}


_kb_with_schema.__schema_override__ = _KB_SCHEMA_OVERRIDE  # type: ignore[attr-defined]
_kb_with_schema.__name__ = "kb"
_kb_with_schema.__qualname__ = "kb"

# Statements that would mutate the store. The connection is opened read-only, so
# the engine refuses these anyway — this list exists to turn an engine error into
# a sentence a model can act on.
_WRITE_KEYWORDS = (
    "CREATE", "MERGE", "DELETE", "DETACH", "SET", "REMOVE", "DROP", "FOREACH",
    "LOAD CSV", "ALTER", "GRANT", "DENY", "REVOKE", "CALL DBMS", "CALL APOC",
)
_STRING_LITERAL = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")

# The keyword scan is word-bounded, not a substring test. `:Merged` contains `MERGE`,
# so a substring scan refused the audit query the build plan specifies
# (`MATCH (c:Correspondent:Merged) RETURN c.merged_by, count(*)`) — a read-only
# statement rejected as a write. `_WRITE_PATTERN` matches the keyword only as a whole
# word, so `:Merged`, `merged_by` and `SETTING` all pass while `SET` does not.
_WRITE_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(word) for word in _WRITE_KEYWORDS) + r")\b"
)


def run_cypher(
    query: str,
    params: dict[str, Any] | None = None,
    *,
    limit: int = 500,
    write_enabled: bool = False,
) -> dict[str, Any]:
    """Run a Cypher statement and return its rows.

    For the transparency panel and for an agent that needs a shape no other tool
    covers. **Read-only unless the surface has write access**: a statement the guard
    reads as a write is refused before it reaches the engine.

    Truncation happens after the query runs, so a statement with its own `LIMIT`
    is not rewritten. `truncated: true` means rows were dropped from the response,
    not that the query was altered.

    **`count: 0` is a success, not an error — and usually means the query was wrong.**
    An unknown label, an unknown edge and a misspelled property all match nothing and
    all return zero rows, so a typo is indistinguishable from a genuinely empty result.
    Read `kb("graph-schema")` before writing Cypher.

    **STRATEGY — when in doubt, decompose; always when a result surprises you.** Start
    narrow: find the node by name and return its `key` plus a property or two to confirm
    identity. Then inspect its real neighborhood — `MATCH (n)-[r]-(m) RETURN type(r),
    labels(m), count(*)` — then fan out one hop at a time. Several small, readable
    queries cost almost nothing and turn an empty result from "no data" into "wrong
    path": a 0 you did not expect is a wrong hop count, direction or relationship type
    far more often than it is missing data. The exception is a traversal shape you have
    already validated — a single fused hybrid statement is the point of this store; do
    not decompose it out of caution.

    **Hybrid — two indexes, one statement.** `Message` has `msg_body` (full-text) and
    `msg_emb` (vector). Also available: `corr_profile_emb`, `thread_profile_emb`,
    `place_profile_emb`, `org_profile_emb`, `product_profile_emb`. Fuse any number of
    lists with `CALL () { … UNION ALL … }`, and **each branch may name a different
    label** — that is how messages and Products land in one ranked list.

    The two SEARCH forms, verbatim (`LIMIT` is inside the parens and is the *window*):

        MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR 'text' LIMIT 50) SCORE AS s
        MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $vector LIMIT 50) SCORE AS s

    **Vector search takes a pre-embedded vector parameter, never text** — there is no
    `embed()` function in Cypher. **And the score must be RETURN-ed from each `CALL ()`
    branch** (`RETURN m, s AS sc, 'bm25' AS leg`), or the outer `WITH` sees an undefined
    variable.

    Rules that are silent when broken:
    1. One `SEARCH` per `MATCH`; two searches means two `CALL () {}` branches.
    2. `LIMIT` inside `SEARCH` is the **window**, not the answer size — you still need
       a final `LIMIT`.
    3. `SCORE AS x` — without it `score` is undefined.
    4. Fuse on **rank**, never on score: `sum(1.0 / (60 + rank))`. BM25 and cosine are
       not comparable; a rank is. **This is not enforced** — summing scores returns a
       plausible-looking ranking with no error.
    5. **`rank` does not exist — build it.** `SEARCH` returns only a score; there is no
       `rank`, `row_number()` or `OVER ()`. Number each list yourself:
       `WITH collect(key) AS ks UNWIND range(0, size(ks)-1) AS i RETURN ks[i] AS key,
       i+1 AS rank`. Do not collect the scores away before computing the ranks.
    6. `WHERE` goes **after** `SEARCH`, never inside it — a vector `SEARCH … WHERE` needs
       `WITH [prop]` on the index and ours have none. **It also filters the window, not the
       store**: raise the window when you filter or you silently lose rows.
    7. Return the leg that found each row (`collect(leg)`); it is the only evidence that
       fusion did anything.
    8. No Thread→Entity edge. Go `Message -[:IN]-> Thread` and
       `Message -[:MENTIONS]-> Entity`. **People are not entities here:** there is no
       `Message-[:MENTIONS]-> Correspondent` — reach a person via
       `Thread-[:WITH]-> Correspondent`.

    **A vector `SEARCH` always fills its `LIMIT` and never returns the zero-row `note`.**
    With no relevance floor, `count` from a vector leg is not evidence of a match — check
    the score column and apply your own cutoff. Only a fulltext leg can return 0 rows and
    a `note`, **and fusing it with a vector leg hides that note**: an empty fulltext branch
    simply disappears from the union, so a fused result always shows the vector leg's rows
    and never says the words found nothing. Decide relevance from the scores, never from
    `count`.

    **`rank` does not exist — build it.** `SEARCH` returns only the score; there is no
    `rank`, no `row_number()`, no `OVER ()`. RRF needs an integer position, so number each
    list yourself: `WITH collect(key) AS ks UNWIND range(0, size(ks)-1) AS i RETURN ks[i]
    AS key, i+1 AS rank`. Do not collect the scores away before you compute the ranks.

    **Aggregate over ONE `CALL () { A UNION ALL B }` block.** With two sibling blocks
    (`CALL () {A} UNION ALL CALL () {B}`), a bare `count(*)` with nothing else in the
    projection fails with `UNION requires same columns` — a misleading message, the columns
    do match. `collect` and plain `RETURN` are fine on siblings; grouping is not. One block
    avoids the whole question.

    `Attachment` carries only `key` and `filename_scrubbed`, so an invoice cannot be found
    *as an attachment* — search `body`. `Merged` is an additive label on merged entities.
    Message properties: `key`, `body`, `ts_utc` (ISO-8601 UTC text, compare directly),
    `platform`, `is_self`, `sender_name`. There is no `msg_key` and no `datetime()`.
    **`CONTAINS` is case-sensitive** — use `toLower(x) CONTAINS toLower(y)` for names.

    Names: entities carry `display_name`, a Thread carries `title`, a Message carries
    `body`. There is no `name` property and no `:Person` label — the other party is a
    `:Correspondent` keyed `person:<name>`. `platforms` is the list, `platform` is one
    string.

    "**A vector leg's `$v` comes from the `embed_query` tool** — words in, vector out. "
    "There is no `embed()` function in Cypher and nothing here embeds for you; a bare "
    "list bound to `$v` without a real embedding returns an empty result with no error. "
    "`tools/hybrid_demo.py` is the working fused statement.\n"
    "**0 rows on a shape you have not validated means check the traversal — hop count, "
    "direction, relationship type — not that the data is missing.**",
)
    """
    if not query or not str(query).strip():
        raise ToolError("query is required")
    text = str(query).strip()
    limit = _clamp(limit, 1, 5000)

    # Scan with string literals removed, so `WHERE m.body CONTAINS 'create'`
    # is not mistaken for a write. Word-bounded, so `:Merged` is not read as `MERGE`.
    scrubbed = _STRING_LITERAL.sub("''", text).upper()
    found = _WRITE_PATTERN.search(scrubbed)
    if found and not write_enabled:
        raise ToolError(
            f"read-only tool: {found.group(0)} is not allowed here; "
            "use ingest or prune_spool for writes"
        )

    # A write statement needs a writable connection, or the engine refuses it with
    # `WriteOnReadOnlyAccessDatabase` — a worse message than the one above.
    timings: dict[str, float] = {}
    with _timed_session(timings, read_only=not write_enabled) as conn:
        cypher_started = _clock()
        try:
            cur = conn.cursor()
            cur.execute(text, params or {})
            rows = [dict(row) for row in cur.fetchall()]
            columns = list(cur.columns)
        except ToolError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ToolError(f"cypher failed: {type(exc).__name__}: {exc}") from exc
        timings["cypher"] = _ms(cypher_started)

    truncated = len(rows) > limit
    shown = rows[:limit]
    # **`count` is what the query matched; `returned` is what this result carries.**
    # The template runner (`query.py`) appends a "top N of M" note by testing
    # `count > len(rows)` — which only means something if `count` is the matched total,
    # not the returned size. `count` was `min(len(rows), limit)` (i.e. always
    # `len(rows)` in practice), which made that test impossible; the two numbers are now
    # separate fields and each reader picks the one it means.
    result: dict[str, Any] = {
        "query": text,
        "params": params or {},
        "columns": columns,
        # **`rows` stays flat and unchanged**; `sections` is the same rows split into
        # `{nodes, messages}` — the one shape every producer returns now
        # (`SCRATCH-template-scheme` §1). A Cypher author picks the columns, so the split is
        # by *identity*, not by a `match` field: see `_cypher_sections`.
        "rows": shown,
        "sections": _cypher_sections(shown),
        "count": len(rows),
        "returned": min(len(rows), limit),
        "limit": limit,
        "truncated": truncated,
        TIMINGS_KEY: timings,
    }
    if not rows:
        # **A zero-row result is not evidence about the data.** Measured twice on
        # 2026-11-30: `MATCH (p:Platform)-[:MERGED]->(m)` (no such label, no such edge)
        # and `{name: 'Zoom'}` (the property is `display_name`) both returned 0 rows and
        # no error, and the model reported "there are no such connections" as a finding.
        # The store could answer both. So the tool states what *does* exist, in the result
        # the model is about to read — a correction it cannot skip over.
        result["note"] = _zero_row_note()
    return result


def _zero_row_note() -> str:
    """What actually exists, appended to a zero-row `run_cypher` result.

    Labels and relationship types come from the database, not a hardcoded list, so this
    cannot drift from the store. The property hint is a short reminder of the two names
    that keep being guessed wrong — it is a pointer to `kb("graph-schema")`, not a
    substitute for it.

    **The last line is the one that saves the calls.** Measured across four cold-agent
    sessions (2026-12-09): every one of them burned 3–4 queries proving a negative, because
    a 0 from a wrong traversal and a 0 from absent data look identical. The fix each agent
    found for itself was to count the label first — so the note now says it, in the result
    the model is already reading.
    """
    labels: list[str] = []
    rels: list[str] = []
    try:
        with _session() as conn:
            labels = [r["label"] for r in _fetch(conn, "CALL db.labels()")]
            rels = [r["relationshipType"] for r in _fetch(conn, "CALL db.relationshipTypes()")]
    except Exception:  # noqa: BLE001 - the note is a courtesy, never a failure
        return (
            "0 rows. A misspelled label, edge or property also returns 0 rows with no "
            "error — read kb(section='graph-schema') and check the names. "
            "Before concluding the data is absent, count the label: "
            "`MATCH (n:Place) RETURN count(n)` — a non-zero count means the traversal is "
            "wrong, not the data."
        )

    return (
        "0 rows — and that is not proof the data is absent. A wrong label, edge or "
        "property returns 0 rows and raises nothing. "
        f"Labels that exist: {', '.join(sorted(labels))}. "
        f"Edges: {', '.join(sorted(rels))}. "
        "There is no `Person`, no `Platform` label and no `MERGED` edge — platforms are a "
        "`platforms` list property, `:Merged` is a label not an edge. Entities use "
        "`display_name`, not `name`. "
        "**Before concluding the data is absent, count the label** — "
        "`MATCH (n:Place) RETURN count(n)`. A non-zero count means the traversal is wrong, "
        "not the data; then sample a body to learn the real wording."
    )


# -------------------------------------------------------------- write tools

def ingest(
    which: str = "real",
    *,
    paths_in: Sequence[str] | None = None,
    email: Sequence[str] | None = None,
    extra_results: Sequence[Any] | None = None,
    since: str | None = None,
    until: str | None = None,
    tz_offset_hours: float | None = None,
    exclude_spam_groups: bool = False,
    exclude_silent_groups: bool = False,
    silent_group_platforms: Sequence[str] | None = None,
    exclude_spam_threads: bool = False,
    spam_thread_platforms: Sequence[str] | None = None,
    exclude_unanswered_sent: bool = False,
    unanswered_sent_platforms: Sequence[str] | None = None,
    exclude_sponsored_threads: bool = False,
    sponsored_thread_platforms: Sequence[str] | None = None,
    prune: bool = False,
    prune_keep: int | None = None,
    write_enabled: bool = False,
    delta: bool = True,
) -> dict[str, Any]:
    """Parse exports into the store: stage, parse, resolve, scrub, write, verify.

    `which` is `"real"` (the user's own exports) or `"sample"` (generated demo
    data) — it selects one of the two spool queues. `paths_in` copies files into the
    spool first — the same call the drop zone makes; nothing outside the spool is
    ever parsed or deleted.

    `email` reads live mailboxes over IMAP by `.env` slot (`email`, `gmail`). Email is
    the one platform with no file to drop.

    `extra_results` is for a caller that already fetched a mailbox itself — the HTTP
    route does, because it needs the credentials to travel with the request rather than
    be saved first. The results are appended to the spool's batches unchanged.

    `exclude_spam_groups` applies to Facebook Messenger only: a group thread whose
    rows are mostly housekeeping (`sent a link`, `added X to the group`) is dropped
    rather than written. Off by default — the store is whole unless asked otherwise.

    `exclude_silent_groups` applies to Telegram, WhatsApp and Messenger: a group
    thread the owner never sent a message in is dropped. A group you never spoke in is
    not a conversation you had, and on the real export Messenger's 70 groups hold
    9,513 of 10,605 messages. `silent_group_platforms` narrows it to the platforms the
    user ticked; `None` means all three.

    `exclude_spam_threads` applies to Email and Outlook: a thread with more than 10
    messages where the owner never replied is dropped as likely spam. Separate from
    the group gate on purpose — different scope, different threshold.
    `spam_thread_platforms` narrows it the same way.

    `exclude_unanswered_sent` applies to Email and Outlook, **off by default**: a thread
    the owner SENT that nobody replied to is dropped. The inverse of the spam rule (its
    axis is owner-one-way mail, not someone else's blast), so it is a SEPARATE flag, not
    part of `exclude_spam_threads`. `unanswered_sent_platforms` narrows it.

    `exclude_sponsored_threads` applies to LinkedIn: a thread is dropped when the owner
    never sent anything in it and at least one row is promotional (LinkedIn's InMail
    editor markup, or a `LinkedIn Member` / `LinkedIn Talent Solutions` sender). Silence
    alone is not enough — the owner's own one-message InMails look identical to inbound
    spam, and 36 of them on the real export survive this rule.
    `sponsored_thread_platforms` narrows it the same way.

    `prune` deletes spool files **only after verification**. It is off by default and
    is not the same thing as `prune_spool`.

    `prune_keep` selects the policy: `None` is the age rule (older than 3 days), `0`
    keeps nothing, `1` keeps the newest run's files, `2` keeps the newest two. Applied
    after the whole run, because "the last ingest" is a property of the run.
    """
    require(Access.WRITE, write_enabled=write_enabled)

    from . import ingest as ingest_module

    staged: list[str] = []
    if paths_in:
        try:
            staged = [str(p) for p in ingest_module.stage(list(paths_in))]
        except FileNotFoundError as exc:
            raise ToolError(str(exc)) from exc

    fetched: list[Any] = list(extra_results or [])
    if email:
        from .cli import _fetch_mailboxes
        fetched.extend(_fetch_mailboxes(list(email), _iso(since), _iso(until)))

    report = ingest_module.ingest(
        which=str(which),
        since=_iso(since),
        until=_iso(until),
        exclude_spam_groups=bool(exclude_spam_groups),
        exclude_silent_groups=bool(exclude_silent_groups),
        silent_group_platforms=silent_group_platforms,
        exclude_spam_threads=bool(exclude_spam_threads),
        spam_thread_platforms=spam_thread_platforms,
        exclude_unanswered_sent=bool(exclude_unanswered_sent),
        unanswered_sent_platforms=unanswered_sent_platforms,
        exclude_sponsored_threads=bool(exclude_sponsored_threads),
        sponsored_thread_platforms=sponsored_thread_platforms,
        prune=bool(prune),
        prune_keep=None if prune_keep is None else int(prune_keep),
        tz_offset_hours=None if tz_offset_hours is None else float(tz_offset_hours),
        extra_results=fetched,
        delta=bool(delta),
    )
    payload = report.to_dict()
    payload["staged"] = staged
    payload["ok"] = report.ok
    return payload


def preview_ingest(which: str = "real") -> dict[str, Any]:
    """What is in the spool, and what has already been ingested. Read-only.

    The modal runs this before the Ingest button so the user is not asked to commit to
    an unknown quantity. It reports size and duplicate status per file; it does **not**
    count messages, because that needs the full parse this exists to avoid.
    """
    from . import ingest as ingest_module

    return ingest_module.preview(which=str(which))


def truncate_store(
    *,
    write_enabled: bool = False,
    confirm: bool = False,
    also_spool: bool = False,
) -> dict[str, Any]:
    """Delete the graph, and the record of what was ingested into it.

    Destructive: needs write access **and** `confirm=true` in the call itself, so a
    model cannot wipe the store on its own initiative.

    **The manifest goes with the graph, always.** `store/profile/ingested.json` says
    "this file is already in the store"; leaving it behind after a wipe would make the
    next ingest skip every file it had ever seen and produce an empty graph that looks
    like a successful run. That is the one thing this function must not allow.

    **So does the identity, and for the same reason.** `identity.json` says "who the
    owner is"; it is a fact about the graph that was just deleted. Keeping it is not a
    convenience — `ingest._owner_forms` **unions** the stored owner into *every*
    platform's match list, so a name recorded for a test world survives into a real one
    and silently labels the wrong person as `is_self`. The next ingest derives the owner
    from the export again (`infer_owner`, `owner_from_personal_information`, `is_self`
    rows), which is correct precisely because the store is empty.

    There is deliberately **no flag** for this. The rule is derivable rather than a
    preference: `graph.rl` absent means a first ingest, so derive; present means a delta,
    so reuse. A toggle would only let a caller pick the wrong answer.

    `also_spool` removes the exports themselves from `spool/real/`. Off by default —
    the spool is the user's own downloads, and a wipe of the graph is not a request to
    delete them. It exists because sample files dropped in for a test will otherwise be
    re-ingested alongside the real ones. **This one is a real choice**: it deletes data
    the graph never owned, which is why it alone keeps its switch.
    """
    require(Access.DESTRUCTIVE, write_enabled=write_enabled, confirmed=confirm)

    from . import manifest

    removed: list[str] = []
    kept: list[str] = []

    store = paths.store_path()
    if store.exists():
        store.unlink()
        removed.append(str(store))
    else:
        kept.append(f"{store} (did not exist)")

    # Always, and not optional: see the docstring.
    record = paths.profile_dir() / manifest.MANIFEST_FILE
    if record.exists():
        record.unlink()
        removed.append(str(record))

    # **The mailbox record goes with the graph too.** It is the email leg's only memory
    # — IMAP leaves no spool file — so leaving it behind would make the next ingest
    # believe it is continuing a mailbox that no longer has a single row.
    from . import imap_state

    if imap_state.clear(paths.profile_dir()):
        removed.append(str(imap_state.path_for(paths.profile_dir())))

    identity_file = paths.profile_dir() / "identity.json"
    if identity_file.exists():
        identity_file.unlink()
        removed.append(str(identity_file))

    if also_spool:
        root = paths.real_dir()
        for entry in sorted(root.rglob("*")):
            if entry.is_file() and entry.name != ".gitkeep":
                entry.unlink()
                removed.append(str(entry))

    return {
        "removed": removed,
        "kept": kept,
        "store_exists": paths.store_path().exists(),
    }


def verify_ingest(which: str = "real") -> dict[str, Any]:
    """Re-parse the spool and report, per file, how many keys are missing.

    The question this answers is "did everything land?", not "did the job exit 0".
    A file whose keys are not all in the store is the one thing that must block a
    prune.
    """
    from . import ingest as ingest_module

    batches = [b for b in ingest_module.discover(paths.real_dir()) if b.recognised]

    if not batches:
        return {"which": which, "files": [], "ok": True, "missing": 0,
                "note": "no recognised exports in the spool"}

    # Re-parse with the offset the store was built with. A wall-clock platform's
    # key hashes `ts_utc`, so verifying at the default 0 against rows written at -5
    # reports every key missing while the store is perfectly intact.
    from . import identity

    profile = paths.profile_dir()
    offsets = {
        platform: identity.load_tz_offset(profile, platform)
        for platform in {b.platform for b in batches if b.platform}
    }
    parse_kwargs: dict[str, Any] = {
        "tz_offsets": {p: o for p, o in offsets.items() if o is not None},
    }

    parsed = ingest_module.parse_batches(batches, parse_kwargs=parse_kwargs, workers=1)
    conn = _connect()
    try:
        from . import writer
        files: list[dict[str, Any]] = []
        total_missing = 0
        for batch, result, error in parsed:
            if error or result is None:
                files.append({"path": str(batch.path), "platform": batch.platform,
                              "error": error or "parse produced no result"})
                continue
            ok, info = writer.verify_present(conn, result)
            total_missing += info["missing"]
            files.append({"path": str(batch.path), "platform": batch.platform,
                          "ok": ok, **info})
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass

    return {
        "which": which,
        "files": files,
        "missing": total_missing,
        "ok": total_missing == 0 and not any("error" in f for f in files),
    }


def delete_spool(*, write_enabled: bool = False, confirm: bool = False) -> dict[str, Any]:
    """Delete every export in `spool/real/`, independent of the graph.

    **Why this is not `truncate_store(also_spool=True)`.** That wipes the graph *and*
    the spool in one action, so it is the wrong control for "throw away these files but
    keep what has been built from them" — and worse, a user who only wanted to clear the
    spool would silently lose the graph. These are two separate decisions.

    Also not `prune_spool`: that deliberately deletes only files that verified into the
    store, which is the right rule for routine housekeeping and the wrong one here —
    the point of this button is to clear the spool BEFORE an ingest, when nothing has
    verified yet.

    Destructive, so it needs write access and `confirm=true` in the call itself. The
    dedup manifest is left alone: the graph still holds what these files produced, and
    forgetting it would make a later re-ingest of the same export write duplicates.

    **The result is the empty scaffold, not an empty folder.** Everything under
    `spool/real/` is removed — files *and* directories — and then
    `paths.ensure_spool_scaffold()` rebuilds `real/<platform>/<artifact>/`. A wipe that
    only unlinked files left every directory any previous ingest had created, so the
    spool became a skeleton of empty folders that looked like data.
    """
    require(Access.DESTRUCTIVE, write_enabled=write_enabled, confirmed=confirm)

    root = paths.real_dir()
    removed: list[str] = []
    if root.exists():
        for entry in sorted(root.rglob("*"), reverse=True):
            if entry.name == ".gitkeep":
                continue
            try:
                if entry.is_file() or entry.is_symlink():
                    entry.unlink()
                    removed.append(str(entry))
                elif entry.is_dir():
                    entry.rmdir()          # only succeeds when empty
            except OSError:
                continue

    paths.ensure_spool_scaffold(root)
    return {"removed": removed, "count": len(removed)}


def prune_spool(
    older_than_days: int = 3,
    *,
    write_enabled: bool = False,
    confirm: bool = False,
) -> dict[str, Any]:
    """Delete spool files older than N days that already verified into the store.

    Destructive: requires write access **and** `confirm=true` in the call itself,
    so a model cannot tidy up the user's downloads on its own initiative. A file
    that cannot be re-parsed, or whose keys are not all present, is kept.
    """
    require(Access.DESTRUCTIVE, write_enabled=write_enabled, confirmed=confirm)

    from . import ingest as ingest_module

    days = _clamp(older_than_days, 1, 3650)
    removed = ingest_module.prune_spool(older_than=timedelta(days=days))
    return {"removed": removed, "count": len(removed), "older_than_days": days}


# --------------------------------------------------------------- registration

def _register_all() -> None:
    for fn, access in (
        (graph_slice, Access.READ),
        (search_fulltext, Access.READ),
        (search_vector, Access.READ),
        # **The `$v` factory for hand-written hybrid Cypher.** Read-only: it calls the
        # local embed model and returns numbers, touching no store state. Registered
        # 2026-12-04 — the MCP-surface gap `Cypher-hybrid-bug.md` documents: an agent
        # with `run_cypher` had no way to produce the query vector its own vector leg
        # needs, because `tools._embed` was private. See `embed_query`'s docstring for
        # the flow and `tools/hybrid_demo.py` for the reference statement.
        (embed_query, Access.READ),
        (embed_status, Access.READ),
        (embed_messages, Access.WRITE),
        # **Registered 2026-12-02.** It existed and was reachable only from Python: no tool, no
        # MCP binding, no UI button. The Ingest modal's Embed Ingest button now calls it
        # through the router, and this entry is what lets an MCP write key and any other surface do the
        # same. Without it, "embed everything" was true only if you had run a script by hand.
        (embed_profiles, Access.WRITE),
        (flush_embeddings, Access.DESTRUCTIVE),
        # **`viewer_node` is the one agent-facing "open a node" tool** — replaces the separate
        # `thread_arc` / `message_view` on the MCP + chat surface (both stay as internal
        # functions the UI routes call). One key in, the Viewer's shape out, dispatched by
        # whether the key is a Thread, a Message or an entity.
        (viewer_node, Access.READ),
        # **Not registered (internal-only).** `screen_body` is the embed gate; `types_present`
        # and `evidence_counts` feed UI panels and the KB. None answer a question an agent asks,
        # so they are functions, not tools. `thread_arc`/`message_view` likewise stay internal.
        (_kb_with_schema, Access.READ),
        # READ, but it takes `write_enabled` so a write statement can be gated by the
        # surface rather than by the regex alone. The guard is a speed bump; the
        # surface's write toggle is the protection.
        (run_cypher, Access.READ),
        (ingest, Access.WRITE),
        (preview_ingest, Access.READ),
        (truncate_store, Access.DESTRUCTIVE),
        (verify_ingest, Access.READ),
        (prune_spool, Access.DESTRUCTIVE),
        (delete_spool, Access.DESTRUCTIVE),
    ):
        register(Tool(
            name=fn.__name__,
            fn=fn,
            access=access,
            description=(fn.__doc__ or "").strip(),
        ))


_register_all()

# **`run_cypher_template` is imported and registered after this module's body finishes.** It has to be:
# `relate_comms.query` imports `run_cypher` from here, so touching it *during* `_register_all()`
# finds a half-built module and raises ImportError. Importing at the end means `query` can
# import this module normally, and `tools.run_cypher_template` still resolves for every caller.
from relate_comms.query import run_cypher_template as _raw_run_cypher_template  # noqa: E402


# **Flat argument names.** Almost every slot can be advertised under its own name, but three
# cannot:
#
#   `from` / `to`  — Python keywords, so they are not valid parameter names at all
#   `name`         — would shadow nothing, but `date_from`/`date_to` read better than `from`
#
# The mapping is applied in both directions: the signature advertises the outer name, and `call`
# turns it back into the slot the template declares. A template still declares `from`/`to`; only
# the *model-facing* name differs.
_FLAT_ALIASES = {"from": "date_from", "to": "date_to"}
_FLAT_TO_SLOT = {v: k for k, v in _FLAT_ALIASES.items()}


# **Every slot name across the template set.** Populated by `_run_cypher_template_registered`.
# Flat arguments advertise these as siblings of `template`; `_non_slot` uses the same list to
# avoid passing a slot twice.
_SLOT_NAMES: list[str] = []


def _run_cypher_template_registered():
    """`run_cypher_template`, wrapped so a template refusal is a `ToolError` to every surface.

    `relate_comms.query` raises `TemplateError` because it must not import this module at
    load time. The chat's `_call_tool` and MCP's error handling both know only `ToolError`, so
    the translation happens here, once, at the boundary — not in every caller.

    The raw function is bound under a **different name** (`_raw_run_cypher_template`) because the module
    attribute is reassigned to this wrapper below; closing over `run_cypher_template` and then rebinding
    it made the wrapper call itself until the stack blew.
    """
    from relate_comms import templates as tpl_module
    from relate_comms.templates import TemplateError

    # The concrete `Literal`, not the string annotation. See the note on `call.__signature__`.
    #
    # **Each id carries its slots.** `cross_platform_entities(min_platforms)` rather than a
    # bare `cross_platform_entities`, because measured on the first day: the model picked that
    # template and passed `{platform: 'linkedin'}`, inferring the argument name from the
    # question's wording. The tool refused it correctly and the model reported the refusal
    # instead of answering. Slots in the label cost ~20 chars per template and remove the
    # guess entirely.
    def _label(entry):
        slots = sorted((entry.get("slots") or {}).keys())
        suffix = f"({', '.join(slots)})" if slots else "()"
        # **Description first, id last** (owner's call, `SCRATCH-template-scheme` §5). A 4b
        # keys on the words it can read; the id is the machine token at the end.
        return f"{entry['about']}: {entry['id']}{suffix}"

    # **Every slot name in the whole template set, module-wide.** Flat arguments need it in two
    # places: the signature (to advertise them) and `_non_slot` (to stop a slot being passed
    # twice). A set rather than a list because it is only ever a membership test.
    global _SLOT_NAMES
    _SLOT_NAMES = sorted({s for t in tpl_module.TEMPLATES for s in (t.get("slots") or {})})

    TemplateId = Literal[tuple(_label(t) for t in tpl_module.TEMPLATES)]  # type: ignore[valid-type]
    ID_TO_LABEL = {t["id"]: _label(t) for t in tpl_module.TEMPLATES}
    _ALL_SLOTS = _SLOT_NAMES

    def call(template, params=None, **kwargs):
        # **Three forms a model may emit, all accepted** (`SCRATCH-template-scheme` §5):
        #   - `who talks about a topic: who_topic_h(topic, from, to)` — description first
        #   - `who_topic_h(topic, from, to)` — the bare labelled id
        #   - `who_topic_h` — the plain id
        # When a `:` is present the id is the text **after the last `:`**, because the
        # description may itself contain a colon and ids never do. Then `(slots)` is stripped.
        name = str(template or "").strip()
        if ":" in name:
            name = name.rsplit(":", 1)[1].strip()
        if "(" in name:
            name = name.split("(", 1)[0].strip()
        # **Fallback for a model that garbles the form** — the id is somewhere in the string.
        # Try the head (`id(slots): about`), then any `:`-segment, so a doubled colon or a
        # trailing note still resolves rather than refusing.
        if name not in tpl_module.TEMPLATE_BY_ID:
            parts = [str(template or "").split("(", 1)[0].strip()]
            parts += [seg.split("(", 1)[0].strip() for seg in str(template or "").split(":")]
            for candidate in parts:
                if candidate in tpl_module.TEMPLATE_BY_ID:
                    name = candidate
                    break
        # **Flat slots are repacked here.** The schema advertises every slot as a sibling of
        # `template` (`query=…`, `person=…`) because a 4B cannot reliably emit a nested object;
        # measured 2026-12-02 it sent `{"name=find_messages_vehicles": "", …}` instead of
        # `{"template": …, "params": {…}}`. A caller that still uses `params` keeps working:
        # an explicit `params` wins, and flat keys only fill in what it does not name.
        #
        # **Keep only the slots THIS template declares.** `_SLOT_NAMES` is the union across
        # every template; a client that echoes the whole advertised schema sends `entity` to
        # `merged_people`, which declares only `min_platforms`, and the validator refuses it
        # ("has no slot 'entity'"). Filtering to the chosen template's own slots fixes every
        # such over-send, and is still a no-op for a caller that sends only what it needs.
        declared = set((tpl_module.TEMPLATE_BY_ID.get(name) or {}).get("slots") or {})
        flat = {
            k: v for k, v in kwargs.items()
            if k in _SLOT_NAMES and k in declared and v is not None
        }
        # `date_from`/`date_to` are the advertised names for the `from`/`to` slots.
        for outer, slot in _FLAT_TO_SLOT.items():
            if kwargs.get(outer) is not None and slot in declared:
                flat[slot] = kwargs[outer]
        if flat:
            merged = dict(flat)
            if isinstance(params, dict):
                merged.update(params)
            params = merged
        try:
            return _raw_run_cypher_template(name, params, **_non_slot(kwargs))
        except TemplateError as exc:
            raise ToolError(str(exc)) from exc

    call.__name__ = "run_cypher_template"
    call.__doc__ = (_raw_run_cypher_template.__doc__ or "").strip()
    # **The annotations are set as real objects, not left as strings.** `query.py` uses
    # `from __future__ import annotations`, so its `TemplateId` annotation is the string
    # `"TemplateId"` and the schema builder cannot resolve it — the `enum` of template ids
    # silently disappeared from the tool schema, leaving `template` as an unconstrained
    # string, which is exactly the ambiguity the enum exists to remove.
    #
    # **Every slot is a sibling parameter.** The signature the model sees is
    # `(template, params=None, *, query=None, name=None, person=None, …)`, so the schema
    # advertises `query` next to `template` rather than inside a nested object. See `call`.
    _base = inspect.signature(_raw_run_cypher_template)
    call.__signature__ = _base.replace(  # type: ignore[attr-defined]
        parameters=[
            *(
                p.replace(annotation=TemplateId) if p.name == "template" else p
                for p in _base.parameters.values()
            ),
            *(
                inspect.Parameter(
                    _FLAT_ALIASES.get(slot, slot),
                    inspect.Parameter.KEYWORD_ONLY,
                    default=None,
                    annotation=str | None,
                )
                for slot in _ALL_SLOTS
            ),
        ],
        return_annotation=inspect.Signature.empty,
    )

    # **`params` keeps a description for callers that still nest.** Flat slots are the
    # advertised path (`query` beside `template`), but a model or a client that sends
    # `{"params": {"query": …}}` must not break — `call` merges the two.
    call.__schema_override__ = {  # type: ignore[attr-defined]
        "params": {
            "type": "object",
            "description": (
                "Optional object form of the slots. Prefer the flat arguments — "
                "each slot is its own argument (`query`, `name`, `person`, …)."
            ),
            "additionalProperties": {"type": "string"},
        }
    }
    return call


def _non_slot(kwargs: dict[str, Any]) -> dict[str, Any]:
    """The kwargs that are not template slots, so they reach the runner unchanged.

    `limit`, `write_enabled` and anything a surface adds travel here; a slot value is consumed
    by `call` and must not be passed twice.

    **Filter against BOTH the slot names and the advertised aliases.** `_SLOT_NAMES` holds the
    template slots (`from`, `to`, `topic`, `person_a`, …); the schema advertises `from`/`to` as
    `date_from`/`date_to` (`_FLAT_ALIASES`). An MCP client echoes the whole advertized schema, so
    `date_from`/`date_to` arrive even when the template ignores them — testing only against
    `_SLOT_NAMES` + `_FLAT_TO_SLOT` left one spelling un-stripped, and it reached the raw runner
    as `unexpected keyword argument 'date_to'`. Drop every alias name too.
    """
    dropped = set(_SLOT_NAMES) | set(_FLAT_TO_SLOT) | set(_FLAT_ALIASES.values())
    return {k: v for k, v in kwargs.items() if k not in dropped}


register(Tool(
    name="run_cypher_template",
    fn=_run_cypher_template_registered(),
    access=Access.READ,
    description=(_raw_run_cypher_template.__doc__ or "").strip(),
))

# **The module attribute is the wrapped one.** `from relate_comms import tools; tools.run_cypher_template`
# must behave identically to `tools.REGISTRY['run_cypher_template'].fn` — otherwise the same call raises
# `TemplateError` from one path and `ToolError` from the other, and `chat._call_tool` (which
# looks the tool up in the registry) would not catch it at all.
run_cypher_template = REGISTRY["run_cypher_template"].fn
