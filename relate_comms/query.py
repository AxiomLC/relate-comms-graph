"""Run a template by id: bind slots, validate them, cap the rows.

`run_cypher_template` is the tool the chat calls instead of writing Cypher. Everything a model got wrong
when writing Cypher itself is impossible here: the labels are in the query, the properties are
in the query, and the only free variables are slot values.

**Validation is the point of the layer.** A model that picks `threads_with_person` and passes
`person: "Zoom"` must get a message it can read on the answer pass, not an empty result it then
reports as missing data.
"""
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, Literal

from relate_comms import canon
from relate_comms import templates as tpl
from relate_comms.templates import TemplateError

# **`tools` is imported inside the functions, not at module level.** `tools` imports this
# module at the end of its own body (to register `run_cypher_template`), so a top-level
# `from relate_comms import tools` here creates a cycle that fails depending on which module
# the caller imported first. Deferring the import costs nothing: Python caches the module, so
# it is a dict lookup per call.

if TYPE_CHECKING:  # pragma: no cover
    TemplateId = str
else:
    # **The ids, as an enum in the tool schema.** A bare `template: str` gives the model no
    # idea what to pass — measured: the parameter arrived as an unconstrained string and the
    # only guidance was prose. A `Literal` of the ids costs 364 chars in the schema and makes
    # an invalid id a validation error rather than a wasted round.
    #
    # `about` text (1,444 chars) is deliberately **not** here: it would double the tool schema
    # and push the answer pass toward `num_ctx`. The prompt carries a short routing summary
    # instead; `list_templates()` is there for the model to read the full set on demand.
    TemplateId = Literal[tuple(t["id"] for t in tpl.TEMPLATES)]  # type: ignore[valid-type]

# What a slot's value must look like, checked before the query runs. `number`, `date`,
# `platform` and `thread` are cheap to check exactly; `person` and `entity` cannot be — a name
# is free text until the graph says otherwise — so they are normalised and left to match.
#
# **"Left to match" means a literal `CONTAINS`, not a fuzzy match.** `find_person` and
# `find_entity` compare `toLower(display_name) CONTAINS $value`, so a fragment of the real
# spelling matches (`dubl` in `Dublin`) and a misspelling never does (`dubln` returns 0 rows).
# Full-text `~1` does fuzzy matching but a template slot is not a full-text query, so it is not
# available here. The prompt and the tool description both say so, because a model told "typos
# are fine" fills the slot with a corrupted name and then reports 0 rows as missing data.
_KINDS = {"person", "entity", "thread", "date", "platform", "number", "text"}

# **Bound by the runner, never by the model.** `hybrid_messages` fuses a BM25 list with a
# vector list, and the vector is the embedding of the same slot text the model typed. A model
# cannot produce 768 floats it has not been given, and must not try: two rules from
# `templates.py` meet here — slots are parameters, and a name is free text until the store
# says otherwise. So the model fills `query` (one string) and this expands it into `$vec`.
_RUNNER_SLOTS = frozenset({"vec"})

# **Slots that may be omitted or empty.** Only dates — see the `from`/`to` note in
# `run_cypher_template`. A name, a topic or a thread identifies the question; a date narrows it.
_OPTIONAL_KINDS = frozenset({"date"})

# Slots the runner derives and therefore does not report back in `slots`.
_RUNNER_BOUND = frozenset({"vec", "window", "floor"})


class _NeedsEmbedding(TemplateError):
    """A template that cannot run because the store has no vectors — an actionable refusal."""

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# **A key is refused in a name slot, and the refusal names what is on screen instead.** The
# Viewer shows `display_name` / `title` (`tools.py` does `RETURN e.display_name AS label`), so a
# user copying from the canvas has the right string; a model that has just read a `run_cypher`
# row has the *key* (`organization:abc`) in front of it and would paste that. Measured
# 2026-12-02: `ABC Corp` has the key `organization:abc` — not a substring of it — so a key in a
# `CONTAINS` slot is 0 rows by construction, and the model explains the silence with a schema
# claim. One regex plus one lookup turns that into a message that says which name to use.
_KEY_SHAPE = re.compile(r"^[a-z][a-z0-9_]*:", re.IGNORECASE)

# A display name that is also a prefix character from an email signature. `• Federal` is a real
# node in this store and ranks near the top of `top_entities`; it is never what a person meant.
_NOT_A_NAME = re.compile(r"^[^\w\s]+")


def run_cypher_template(
    template: TemplateId,
    params: dict[str, Any] | None = None,
    *,
    limit: int = tpl.TOP_N,
    write_enabled: bool = False,
) -> dict[str, Any]:
    """A **structural** question about the messages: counting, grouping or joining.
    Pick one template id, fill its slots — never write Cypher.

    **Use this for shape, not for finding.** Reach for it when the answer is a set or a
    count — "who do I talk to about X", "which people span platforms", "who stopped". For
    **one named person's conversations**, or "find the messages that mention X", use
    `search_fulltext` (exact words) or `search_vector` (meaning) instead: those return rows
    the Viewer opens, which a template does not.

    **There is no template for a person's threads.** A query like `threads_with_person`
    does not exist and must not be invented — `search_fulltext` with the person's name
    finds their threads. A refused template is a wrong choice, not a wrong argument: retry
    with a search tool, never with another guessed id.

    The seven real ids, and nothing else: `who_topic_h`, `entity_topic_h`,
    `messages_topic_h`, `merged_people`, `entity_alongside`, `silent_people`,
    `bridged_threads_h`.

    Each id in `template` is `name(slot)` followed by what it answers. **Pass each slot as its
    own argument** (`query=…`, `person=…`, `date_from=…`), not inside an object; the slots a
    template takes are in its label. No slots = pass only `template`. Ten rows max. If no id
    fits, say so — do not approximate with the nearest. A name slot takes the spelling the Viewer
    shows; a near miss is resolved to the real name, and a name that matches nothing is refused
    with the nearest names offered instead. 0 rows is a finding.

    **What a slot value should look like.** A `query`/`words` slot takes a few keywords, not the
    user's question — `car servicing`, not "anything about getting my car fixed?". A `person`
    slot is the other party by name; an `entity` slot is a company, brand, place or product.

    **There is no person-template family.** `find_person`, `threads_with_person`,
    `messages_with_person`, `person_entities` and `messages_between` do **not** exist — earlier
    text here listed them and a 4B then invented them (`threads_with_person`, refused, 0 rows,
    nothing in the Viewer). A person's conversations are found with `search_fulltext` on their
    name, which returns their threads as rows; their discussion topics come from
    `entity_topic_h(person=…)`.

    **Read a single result from a semantic topic as uncertain.** Words and meaning are both used,
    but a topic that has **no exact word** in the messages (e.g. "cameras" when people only say
    "Nikon" / "Fujifilm") is matched by meaning alone, and meaning cannot fully separate a real
    topic from unrelated small-talk. So a word-matched topic returning many people is reliable;
    a semantic-only topic returning **one** person is weak evidence — say so, or widen the topic,
    rather than presenting it as certain.
    """
    found = tpl.TEMPLATE_BY_ID.get(template)
    if found is None:
        raise TemplateError(
            f"no template {template!r}. Available: {', '.join(sorted(tpl.TEMPLATE_BY_ID))}"
        )

    # **`params` arrives as a JSON string from some models.** Measured on `qwen3.5:4b`: it
    # emitted `"params": "{\"person\": \"Eleanor\"}"` — a string containing JSON, not an
    # object — and `dict()` on that raises "dictionary update sequence element #0 has length 1".
    # The model got the content right and the encoding wrong, so decode it rather than
    # failing the turn. The decode must happen **before** any `dict()` call, which is how the
    # first version of this fix still crashed.
    if isinstance(params, str):
        try:
            decoded = json.loads(params)
        except json.JSONDecodeError as exc:
            raise TemplateError(
                f"params must be an object, not a string: {exc.msg}"
            ) from None
        params = decoded
    if params is not None and not isinstance(params, dict):
        raise TemplateError("params must be an object of slot names to values")

    supplied = dict(params or {})
    declared = dict(found.get("slots") or {})
    unknown = sorted(set(supplied) - set(declared))
    if unknown:
        raise TemplateError(
            f"template {template!r} has no slot {unknown[0]!r}. "
            f"It takes: {', '.join(sorted(declared)) or 'no slots'}"
        )
    # **A slot is optional if it is a date or the template lists it in `optional`.** Dates are
    # filters by nature; a `person` is usually an identity but is a filter on `entity_topic_h`.
    # An optional slot binds `""` when absent, and the template's own Cypher treats `""` as
    # "no filter". Every other slot stays required.
    optional = set(found.get("optional") or ()) | _OPTIONAL_KINDS
    for slot, kind in declared.items():
        if kind in optional and not str(supplied.get(slot) or "").strip():
            supplied[slot] = ""
    missing = sorted(
        slot for slot, kind in declared.items()
        if slot not in supplied or (
            not str(supplied.get(slot) or "").strip() and kind not in optional
        )
    )
    if missing:
        raise TemplateError(
            f"template {template!r} needs {missing[0]!r} "
            f"({declared[missing[0]]}). It takes: {', '.join(sorted(declared))}"
        )

    bound: dict[str, Any] = {}
    for slot, kind in declared.items():
        bound[slot] = _coerce(slot, kind, supplied.get(slot))

    # Imported here rather than at module level: `tools` imports `query` for the templates,
    # so a top-level import either way would be circular. It is hoisted above the embed block
    # because the timers below need it. 
    from relate_comms import tools as tools_module

    # **`$vec` from the model's own words.** Only for a template that names it, so nothing
    # else pays an embed call. The empty-store case is reported as a refusal rather than
    # allowed through: `SEARCH` on an empty vector index returns nothing and says nothing,
    # which is the 0-rows-with-no-error trap a template exists to prevent.
    #
    # Timed separately because it crosses a process boundary: this is Ollama, every
    # millisecond below it is Relate. The Activity feed shows the two side by side, which
    # is the whole argument — a 12 ms embed and a 9 ms hybrid query, not one 21 ms blob.
    timings: dict[str, float] = {}
    if "$vec" in found["cypher"]:
        # **The text to embed is whichever `text` slot the template declared**, because the
        # slot was renamed `query` → `topic` (SCRATCH §3) and this line was still reading
        # `query`, so every hybrid template embedded an empty string — a real 768-vector of
        # nothing, which returns arbitrary nearest messages and no error. Found 2026-12-03 by
        # spying on `_embed_query`. Fall back to `query` only for a stale caller.
        text_slot = next(
            (s for s, k in declared.items() if k == "text" and bound.get(s)),
            None,
        )
        embed_text = bound.get(text_slot, "") if text_slot else bound.get("query", "")
        embed_started = tools_module._clock()
        bound["vec"] = _embed_query(embed_text)
        timings["embed"] = tools_module._ms(embed_started)

    # **`$floor`: the vector-relevance gate (`templates.VECTOR_FLOOR`, now 0.0).** A `SEARCH`
    # returns a score with no relevance floor, so the template's `WHERE s >= $floor` is the only
    # place a cutoff can live. The default is **0.0 — no gate** (measured 2026-12-07: the two
    # score bands overlap, so an absolute floor drops real hits and admits noise; purity comes
    # from the RRF/window, not a cosine cutoff — `more_docs/EmbedQueryResearch.md` §0/§4). A caller that passed
    # `floor` explicitly wins, which is how a deliberate abstain path opts back in.
    if "$floor" in found["cypher"]:
        try:
            bound["floor"] = float(supplied.get("floor", tpl.VECTOR_FLOOR))
        except (TypeError, ValueError):
            bound["floor"] = tpl.VECTOR_FLOOR

    bound["limit"] = max(1, min(int(limit or tpl.TOP_N), tpl.TOP_N))

    # **`$window`: a wider candidate set than the returned rows.** A question about *people*
    # needs more near-matches than a question about ten messages, because the top ten are often
    # one conversation. The runner owns the width for the same reason it owns `$vec`: a number a
    # model could set is a number a model could set to 1. `$limit` still caps the answer.
    if "$window" in found["cypher"]:
        bound["window"] = min(bound["limit"] * 10, 200)

    bound["limit"] = max(1, min(int(limit or tpl.TOP_N), tpl.TOP_N))

    # **Names are checked against the store before the query runs** — a key in a name slot is
    # refused with the name to use instead, and a name that belongs to two nodes is reported as
    # two. See `_require_name`. Runs after `_coerce` because it is a store lookup, and before
    # the query because a 0-row result cannot be told apart from a wrong slot.
    for slot, kind in declared.items():
        if kind in ("person", "entity"):
            bound[slot] = _require_name(slot, kind, bound[slot], tools_module)

    # **Resolved, not just checked.** A title or a near-title is replaced with the real key
    # here, and the check names a real key when it refuses. Measured 2026-12-01 14:55: the
    # model passed a thread *title* (`"Eric McLaughlin; 09-01-2025->"`) instead of the key
    # (`telegram:9004711236`), the template matched nothing, and it then explained the zero
    # rows with an invented schema claim — ":MENTIONS does not exist". A 0-row result is
    # indistinguishable from a mistake, so a wrong key must not reach one.
    #
    # The check is one indexed lookup and it is worth it: either the real key is substituted,
    # the refusal names it, so the model can fix the slot on the round it has instead of
    # fabricating a reason.
    if "thread" in bound:
        bound["thread"] = _require_thread(bound["thread"], tools_module)

    result = tools_module.run_cypher(
        found["cypher"], bound, limit=tpl.TOP_N, write_enabled=write_enabled,
    )
    # Same shape `run_cypher` returns, so `chat_viewer` and the Viewer need no change — plus
    # the id that produced it, which is what the trace and the UI label should show.
    # **Runner-bound slots are not echoed back.** `$vec` is 768 floats and `$window` is derived
    # from `$limit`: they are the runner's, not the model's, so a caller reading `slots` to see
    # what it passed should not receive 12,000 characters of embedding. Measured 2026-12-02 — it
    # dominated the trace and the tool result.
    shown = {k: v for k, v in bound.items() if k not in _RUNNER_BOUND}
    # **A truncated result says so, with the way out.** `TOP_N` is the runner's cap and the
    # model cannot raise it past 10; when the store had more, the honest answer is "the top
    # ten of more" — otherwise a model reads rank 11 as absence and reports "no records".
    # Measured 2026-12-04, the `who_topic_h`("kitchen sauce") turn: the reply said Chad
    # Greer "is not among the correspondents" while the real row sat just below the cut.
    # `max_ts`/`count` are already returned by `run_cypher`; `count > len(rows)` is the
    # store saying "more existed than I returned".
    returned = len(result.get("rows") or [])
    if result.get("count") and int(result["count"]) > returned:
        result["note"] = (
            f"showing the top {returned} of {result['count']} rows the query matched; "
            "ask again with a narrower slot, or say 'more' to widen the cut."
        )
    # **Template rows are normalised to the hit shape.** A search row carries `type`, `snippet`,
    # `match` and `score`; a template's raw Cypher row carries whatever its author selected
    # (`entity`, `person`, `body`). Both must reach the Viewer and the model as one thing
    # (`SCRATCH-template-scheme` §1), so each row gets those four fields added if missing, and
    # `sections` is recomputed over the normalised rows rather than the raw columns.
    rows = [_project_template_row(r) for r in (result.get("rows") or [])]
    # `run_cypher` below this already reported its own `timings.cypher`; the embed above is
    # only known here. Merged rather than overwritten, so a hybrid row reads
    # `embed 12ms · cypher 9ms` and a non-hybrid template reads just `cypher`.
    if timings:
        result["timings"] = {**timings, **(result.get("timings") or {})}
    return {
        **result,
        "rows": rows,
        "sections": _template_sections(rows),
        "template": template,
        "slots": shown,
    }


def _project_template_row(row: dict[str, Any]) -> dict[str, Any]:
    """Add the search-row fields a template row lacks, without removing any it has.

    The name a row displays is `entity` / `person` / `merged` / `alongside` / `title` / `name`,
    in that order — whichever the template selected — and its snippet is that name, or the
    message `body` when the row is a message. `match` marks the section; `score` is `None`
    because a template ranks by its own `ORDER BY`, not by the index.

    **A node row without one `platform` carries the count of platforms it spans.** Measured
    2026-12-04 on `who_topic_h`: its rows select `platforms` (the list — the writer's
    multi-platform rule) and no single `platform`, so the Viewer's meta rendered
    `platformLabel("")` as "unknown" on every row. A list of one is that platform; a longer
    list renders as `N platforms`, which is honest and matches the canvas's merged-glyph
    rule rather than inventing a single string.

    **A person row carries its message count in `about`.** The template ranks by it, but
    the field name was invisible to the Viewer's meta, which reads `n`. Copied to `n` when
    present, so a Correspondent row shows "12 messages" like a search row does.
    """
    if not isinstance(row, dict):
        return row
    name = next(
        (row[k] for k in ("entity", "person", "merged", "alongside", "title", "name")
         if row.get(k)),
        None,
    )
    out = dict(row)
    out.setdefault("label", name)
    if "snippet" not in out:
        out["snippet"] = row.get("body") or name or ""
    out.setdefault("match", "body" if row.get("body") else "node")
    out.setdefault("score", None)
    if "type" not in out:
        if row.get("body"):
            out["type"] = "Message"
        elif row.get("kind"):
            out["type"] = row["kind"]
        elif "person" in row or row.get("key", "").startswith("person:"):
            out["type"] = "Correspondent"
        elif row.get("thread_key"):
            out["type"] = "Thread"
    # **Platform for the meta line.** One platform passes through; several (a merged
    # row) renders the count, because picking the first would repeat the
    # first-by-date trap the `platforms` list exists to fix.
    if "platform" not in out or not out.get("platform"):
        platforms = row.get("platforms") or []
        # **A template may select a scalar where a list is expected.** `platforms` is a list on a
        # real Correspondent, but a shape can hand back a single string or a count; `len()` on an
        # int is the `TypeError` this guard removes. A non-list is treated as one platform.
        if not isinstance(platforms, (list, tuple)):
            platforms = [platforms] if platforms else []
        out["platform"] = platforms[0] if len(platforms) == 1 else ""
        if len(platforms) > 1:
            out["platform_count"] = len(platforms)
    # **The rank count the template sorted by.** `about` (messages about the topic) is
    # what `who_topic_h` ranks on; without it the row shows no count at all.
    if row.get("about") is not None and "n" not in out:
        out["n"] = row["about"]
    # **Sender alias.** A template message row selects `m.sender_name AS sender`; the
    # search-row field the Viewer and `_for_model` read is `sender_name`, so it is
    # copied across rather than left where only the raw row could see it.
    if row.get("sender") and not out.get("sender_name"):
        out["sender_name"] = row["sender"]
    return out


def _template_sections(
    rows: Sequence[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Split normalised template rows by `match`, same rule `tools._sections` uses."""
    nodes: list[dict[str, Any]] = []
    messages: list[dict[str, Any]] = []
    for row in rows:
        (messages if row.get("match") == "body" else nodes).append(row)
    return {"nodes": nodes, "messages": messages}


# How close two thread titles have to be before one is taken as the other. Measured
# 2026-12-02: the model passed `Eric McLaughlin; 09-01-2025` for a thread whose real title
# is `Eric McLaughlin; 09-01-2025->` — the half of the title that the date block carries was
# dropped, and the thread is single-day so there is no second date to anchor on.
_TITLE_PREFIX = 20


def _require_thread(key: str, tools_module: Any) -> str:
    """The thread key to bind, or raise naming a real one.

    **A title is the common miss, so it is resolved rather than refused.** A thread's `title`
    is what the UI displays (`Eric McLaughlin; 09-01-2025->`) and its `key` is what every
    template needs (`telegram:9004711236`); a model reading its own previous answer has the
    title in front of it. Refusing an exact title would order it to retry when the answer is
    already unambiguous.

    **`->` is half the title.** Measured 2026-12-02 07:24: the model passed
    `Eric McLaughlin; 09-01-2025` — the real title `Eric McLaughlin; 09-01-2025->` minus its
    last two characters — and an exact match refused it. That is a title, not a mistake, so
    the rule is: the whole title matches, or a substantial prefix of one does (`->` may
    change on a re-ingest). Two different keys matching the same string is ambiguous, and an
    ambiguity is refused rather than guessed.
    """
    rows = tools_module.run_cypher(
        "MATCH (t:Thread) WHERE t.key = $k "
        "OPTIONAL MATCH (c:Correspondent)-[:WITH]->(t) "
        "RETURN t.key AS key, t.title AS title, collect(c.display_name) AS people LIMIT 1",
        {"k": key},
    ).get("rows") or []
    if rows:
        return key

    # Not a key. A title, or enough of one to be unambiguous, turns the miss into the key
    # the model needed — it does not get a refusal it has to convert into a retry itself.
    by_title = tools_module.run_cypher(
        "MATCH (t:Thread) WHERE toLower(t.title) CONTAINS toLower($t) "
        "RETURN t.key AS key, t.title AS title LIMIT 3",
        {"t": key},
    ).get("rows") or []
    exact = [r for r in by_title if str(r["title"]).lower() == str(key).lower()]
    if len(exact) == 1:
        return exact[0]["key"]

    stem = str(key).lower()[: _TITLE_PREFIX]
    near = [
        r for r in by_title
        if len(str(key)) >= _TITLE_PREFIX - 4
        and str(r["title"]).lower().startswith(stem)
    ]
    if len(near) == 1:
        return near[0]["key"]

    if by_title:
        found = "; ".join(f"{r['key']!r}" for r in by_title)
        raise TemplateError(
            f"{key!r} is a thread title, not a key. Thread slots take the `key` "
            f"(e.g. {found}). Titles are what the user reads; keys are what the graph uses."
        )
    raise TemplateError(
        f"no thread with key {key!r}. Thread keys look like 'telegram:9004711236' or "
        "'email:m_cef2ce5f85baec04' — a platform, a colon, and the chat id."
    )


def _require_name(slot: str, kind: str, value: str, tools_module: Any) -> str:
    """The name to bind, or a refusal that says what to pass — never a key.

    Three things a name slot gets wrong, each measured, each with a different answer:

    1. **A key** (`organization:abc`) — refused, naming the display name. `ABC Corp` is not a
       substring of its key, so letting it through is a guaranteed 0 rows.
    2. **An ambiguity** (`AI` is `place:ai` *and* `organization:ai`) — reported, with both
       labels and mention counts, because a silent pick is a wrong pick half the time.
    3. **A leading bullet** (`• Federal`) — refused. It is a signature artifact, not a name.

    Everything else passes through unchanged: the query keeps its `CONTAINS`, so a fragment of
    a real name still matches and the resolver does not become a second search engine.
    """
    if _KEY_SHAPE.match(value) and not _looks_like_a_url_or_time(value):
        shown = _names_for_key(value, tools_module)
        hint = f" Pass the name you see: {shown!r}." if shown else ""
        raise TemplateError(
            f"slot {slot!r} takes a name, not a key ({value!r}).{hint} A key is what the graph "
            "stores; the name is what the Viewer shows, and the two do not have to look alike."
        )

    if _NOT_A_NAME.match(value) and not value[0].isalnum():
        raise TemplateError(
            f"slot {slot!r} got {value!r}, which starts with a symbol. That is a fragment of an "
            "email signature, not a name — pass the entity as a person would write it."
        )

    label = "Correspondent" if kind == "person" else "Place|Organization|Product"
    rows = tools_module.run_cypher(
        f"MATCH (e) WHERE e:{label} AND toLower(e.display_name) = toLower($v) "
        "RETURN e.key AS key, e.display_name AS name, labels(e)[0] AS kind, "
        "coalesce(e.mention_count, 0) AS mentions LIMIT 5",
        {"v": value},
    ).get("rows") or []
    if len(rows) > 1:
        seen = "; ".join(
            f"{r['name']!r} as a {r['kind']} ({r['mentions']} mentions)" for r in rows
        )
        raise TemplateError(
            f"slot {slot!r}: {value!r} is more than one node — {seen}. Ask about the one you "
            "mean by its kind, or use a longer form of the name."
        )
    if rows:
        return value

    # **A nickname is a known mapping, so it is tried before any fuzzy guess.** `larry` →
    # `lawrence` is four edits apart, so `~1` can never reach it; `canon.NICKNAMES` already holds
    # the table (used at *ingest* to fold `Larry Smith` into `person:lawrence smith`), and until
    # 2026-12-02 a query never consulted it. The store writes `Lawrence`, a user types `Larry`,
    # and the two never met at query time. `_by_nickname` returns the expanded name only when it
    # matches something, so a nickname that resolves to nothing falls through to the fuzzy pass.
    if kind == "person":
        expanded = _by_nickname(slot, kind, value, tools_module)
        if expanded:
            return expanded

    # **A misspelling is the one error a small model cannot diagnose.** Measured 2026-12-02:
    # `find_person 'Sofya'` was 0 rows *and no error*, which a model reads as "this person does
    # not exist" — the same class of silent wrong answer the templates were built to remove.
    #
    # The template itself stays a literal `CONTAINS` (a fragment must match, a typo must not be
    # silently rewritten), so the *substitution* happens here: if the literal match found
    # nothing, ask full-text for the nearest name and either use the one clear winner or say
    # what was close. Relate's `~n` term is the only edit-distance facility it ships.
    return _nearest_name(slot, kind, value, tools_module)


# How far "near" is, in edits. 1 covers a dropped, doubled, swapped or wrong letter — the typos
# a model and a thumb actually make. 2 was tried and mis-resolves short surnames (`Rose` →
# `Rosa`, `Ross`), which is worse than a miss because the answer is confidently about someone else.
_FUZZY_DISTANCE = 1


def _by_nickname(slot: str, kind: str, value: str, tools_module: Any) -> str | None:
    """The canonical spelling for a nickname, if the store holds someone under it.

    Two directions, because either can be the one written down:

    * **Typed a nickname** (`larry`) → try `lawrence`.
    * **Typed the full name** (`lawrence`) → try the nicknames that fold into it (`larry`),
      because the store may have been written from an export that used the short form.

    Returns the *slot value to bind* (lower-cased, as every template compares
    `toLower(display_name) CONTAINS`), or `None` when neither direction finds a node — so the
    caller falls through to the fuzzy pass and a genuinely unknown name still gets refused.

    **Why the whole slot value, not the first token.** `_resolve_nicknames` in `canon` is
    first-token-only because it is canonicalising a person into a key. Here the value is a
    search fragment: `larry smith` must try `lawrence smith` **and** fall back to `larry`, which
    matches nothing if the store spells it out.
    """
    text = value.strip()
    if not text:
        return None

    lowered = text.casefold()
    first, _, rest = lowered.partition(" ")

    candidates: list[str] = []
    canonical_first = canon.NICKNAMES.get(first)
    if canonical_first:
        candidates.append(" ".join(p for p in (canonical_first, rest) if p))
    # The reverse: every nickname that folds to this name.
    for nickname, canonical_name in canon.NICKNAMES.items():
        if canonical_name == first:
            candidates.append(" ".join(p for p in (nickname, rest) if p))

    for candidate in candidates:
        if candidate == lowered:
            continue
        # **A whole word, not a substring.** Measured 2026-12-02: typing `Margaret` expanded to
        # the nicknames that fold into it (`meg`, `peg`, `maggie`) and `CONTAINS 'meg'` matched
        # **`Megan Owen`** — a different person, confidently bound, template then returned 0 rows.
        # That is the worst failure shape this resolver exists to prevent, so the candidate must
        # match a word boundary. `margaret lynch` still matches via the full-name path below.
        found = tools_module.run_cypher(
            "MATCH (c:Correspondent) "
            "WHERE toLower(c.display_name) = $v "
            "   OR toLower(c.display_name) STARTS WITH $vspace "
            "   OR toLower(c.display_name) ENDS WITH $spacev "
            "   OR toLower(c.display_name) CONTAINS $wordv "
            "RETURN c.display_name AS name LIMIT 1",
            {
                "v": candidate,
                "vspace": f"{candidate} ",
                "spacev": f" {candidate}",
                "wordv": f" {candidate} ",
            },
        ).get("rows") or []
        if found:
            # **Bind the name the store actually holds, lower-cased.** Binding the candidate
            # would work for `lawrence`, but if the store has `Lawrence Gibbs` the candidate is
            # only a fragment — the real residue is what `CONTAINS` finally matches.
            return tpl.normalise_entity(str(found[0]["name"])) or candidate
    return None

# A name with no letter in it is not worth a fuzzy pass (`2025`, `+44`) and a term with a `~` or
# `*` in it is already a query, not a name.
_FUZZY_SAFE = re.compile(r"^[A-Za-z][\w\s.'-]*$")


def _nearest_name(slot: str, kind: str, value: str, tools_module: Any) -> str:
    """The name to bind for a near-miss, or a refusal listing what was close.

    Three outcomes, and the middle one is the point:

    1. **One clear winner** — bind its real spelling, so the template's `CONTAINS` finds it.
    2. **Nothing close** — a refusal that says what the nearest names *were*, so the model can
       use one on the turn it has instead of answering "not found".
    3. **Not fuzzable** (`+44`, a two-letter token) — pass through unchanged; the template's
       normal 0-row contract applies and no query is spent.
    """
    if not _FUZZY_SAFE.match(value.strip()):
        return value

    # **One index per label, because `FOR (n:Place|Organization|Product)` is not a pattern.**
    # It was tried first and created a `name_ft_entity` index over nothing: a union of labels
    # in DDL is accepted and silently wrong, the same 0-rows-no-error shape as everywhere else.
    # So the entity kinds are searched one at a time and the results merged on score.
    specs = (
        [("Correspondent", "name_ft_corr")]
        if kind == "person"
        else [("Place", "name_ft_place"), ("Organization", "name_ft_org"), ("Product", "name_ft_product")]
    )

    rows: list[dict[str, Any]] = []
    for label, index in specs:
        tools_module.ensure_name_index(index, label)
        rows += tools_module.run_cypher(
            f"MATCH (e:{label}) "
            f"SEARCH e IN (FULLTEXT INDEX {index} FOR $q LIMIT 5) SCORE AS score "
            "RETURN e.display_name AS name, labels(e)[0] AS kind, score",
            {"q": f"{value.strip()}~{_FUZZY_DISTANCE}"},
        ).get("rows") or []

    # Scores come from three separate indexes, so they are **not comparable across labels** —
    # but within a label they rank correctly, which is what picking a winner needs. Sorting the
    # merge by score, name makes the order deterministic and keeps the engine's own ranking.
    rows.sort(key=lambda r: (-float(r.get("score") or 0), str(r.get("name") or "")))

    names = [str(r["name"]) for r in rows if r.get("name")]
    if len(names) == 1:
        # **Returned lower-cased, because that is what the template compares against.**
        # `_coerce` lowercases a name slot and every template matches
        # `toLower(display_name) CONTAINS $value`, so handing back the pretty spelling
        # (`Callum Martinez`) is a 0-row result: the slot is compared against a lowercased
        # display name. The real spelling is only for a *message* — the binding stays in the
        # same shape `_coerce` would have produced.
        return tpl.normalise_entity(names[0]) or value
    if len(names) > 1:
        best, rest = rows[0], rows[1:]
        # **A tie is not a winner.** Two candidates within a whisker of each other means the
        # typo fits both, and picking one is guessing on the user's behalf.
        if float(best.get("score") or 0) <= float(rest[0].get("score") or 0) * 1.05:
            names = [str(r["name"]) for r in rows if r.get("name")][:4]
            close = ", ".join(repr(n) for n in names)
            raise TemplateError(
                f"slot {slot!r}: no exact match for {value!r}, and several names are close — "
                f"{close}. Ask about the one you mean by its full spelling."
            )
        return tpl.normalise_entity(str(best["name"])) or value

    raise TemplateError(
        f"slot {slot!r}: nothing matches {value!r}, not even approximately. Use the name as "
        "the Viewer spells it, or ask for the list you want and read the names off it."
    )


def _looks_like_a_url_or_time(value: str) -> bool:
    """`http:`, `https:` and `mailto:` are not node keys, and a name may contain a colon."""
    return value.lower().startswith(("http:", "https:", "mailto:", "tel:"))


def _names_for_key(key: str, tools_module: Any) -> str | None:
    """The display name behind a key, so the refusal can quote it."""
    rows = tools_module.run_cypher(
        "MATCH (e) WHERE e.key = $k "
        "RETURN coalesce(e.display_name, e.title) AS name LIMIT 1",
        {"k": key},
    ).get("rows") or []
    return str(rows[0]["name"]) if rows and rows[0].get("name") else None


def _embed_query(text: str) -> list[float]:
    """The query's vector, or a refusal naming the fix.

    Imported inside the function for the same reason `tools` is: this module must not pull
    the tool layer in at load time.
    """
    from relate_comms import tools as tools_module

    status = tools_module.embed_status()
    if not status.get("embedded"):
        raise _NeedsEmbedding(
            "hybrid search needs message vectors and this store has none — run embeds in "
            "the Ingest modal, then try again. `search_body` finds exact words without them."
        )
    return tools_module._embed([tools_module._query_text(text or " ")])[0]


def _coerce(slot: str, kind: str, value: Any) -> Any:
    """Turn one supplied value into what the query expects, or raise a readable error."""
    # **Empty is legal here** — the caller already decided this slot is optional and blank, so a
    # `person`/`entity` filter is "anyone"/"anything". It binds `""` and the Cypher skips it.
    if value is None or (isinstance(value, str) and not value.strip()):
        return ""
    if kind == "person":
        cleaned = tpl.normalise_entity(value)
        if cleaned is None:
            raise TemplateError(f"slot {slot!r} needs a person name")
        return cleaned

    if kind == "entity":
        cleaned = tpl.normalise_entity(value)
        if cleaned is None:
            raise TemplateError(f"slot {slot!r} needs a place, organisation or product name")
        return cleaned

    # **Free text, trimmed — not lowercased.** A `text` slot feeds both a BM25 query, whose
    # terms are case-folded by the index, and an embedding, which is case-sensitive in effect.
    # `normalise_entity` lowercases because a name is compared to `display_name`; nothing here
    # is compared, so flattening the sentence only loses signal.
    if kind == "text":
        text = str(value or "").strip()
        if not text:
            raise TemplateError(f"slot {slot!r} needs the words or question to search for")
        return text

    if kind == "platform":
        cleaned = tpl.normalise_platform(value)
        if cleaned is None:
            raise TemplateError(
                f"slot {slot!r} needs a platform, one of: {', '.join(tpl.PLATFORMS)}"
            )
        return cleaned

    if kind == "date":
        text = str(value or "").strip()
        # **Empty is allowed** (optional date slot); `""` binds and the Cypher skips the bound.
        if not text:
            return ""
        if not _ISO_DATE.match(text):
            raise TemplateError(
                f"slot {slot!r} needs a date as YYYY-MM-DD, got {text!r}"
            )
        return text

    if kind == "thread":
        text = str(value or "").strip()
        if not text:
            raise TemplateError(f"slot {slot!r} needs a thread key")
        return text

    if kind == "number":
        try:
            number = int(value)
        except (TypeError, ValueError):
            raise TemplateError(f"slot {slot!r} needs a whole number") from None
        # **A floor of 1, because 0 is not a question.** Measured 2026-12-01: passed
        # `min_platforms: 0`, the template returned 10 arbitrary entities — every node has
        # `>= 0` platforms — and the model read them as "entities on zero platforms". A
        # question about spanning platforms is always about two or more.
        if number < 1:
            raise TemplateError(
                f"slot {slot!r} must be 2 or more — it counts platforms spanned, and every "
                "node spans at least one"
            )
        return number

    raise TemplateError(f"template uses an unknown slot kind {kind!r}")


def list_templates() -> dict[str, Any]:
    """Every template id and the question it answers.

    Exposed as a **function rather than a prompt block** so the chat's system prompt does not
    carry 22 lines of routing text on every turn. The chat calls it once and keeps the result
    in its own transcript, which is cheaper than re-sending it to the model each time.
    """
    return {
        "templates": [
            {
                "id": t["id"],
                "about": t["about"],
                "slots": sorted((t.get("slots") or {}).keys()),
            }
            for t in tpl.TEMPLATES
        ],
        "count": len(tpl.TEMPLATES),
        "limit": tpl.TOP_N,
    }


def slot_catalogue() -> dict[str, list[str]]:
    """`{template_id: [slot names]}` — the routing table the tool schema is built from.

    **Measured 2026-11-30, the day `run_cypher_template` shipped.** `qwen3:8b` picked
    `cross_platform_entities` and passed `{platform: 'linkedin'}`. The tool refused it
    correctly — "requires `min_platforms`, not `platform`" — and the model *reported the
    refusal* instead of answering. Correct behaviour, no answer.

    The cause is that the schema listed 22 ids and no slots, so the model had to guess
    argument names from the question's wording ("LinkedIn", "platforms"). This function
    supplies the missing half; `tools._run_cypher_template_registered` folds it into the enum so the
    model sees `cross_platform_entities(min_platforms)` and nothing to guess.
    """
    return {
        t["id"]: sorted((t.get("slots") or {}).keys()) for t in tpl.TEMPLATES
    }
