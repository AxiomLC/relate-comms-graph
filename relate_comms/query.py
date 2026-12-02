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
_KINDS = {"person", "entity", "thread", "date", "platform", "number"}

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
    """Structural question: pick one template id, fill its slots. Never write Cypher.

    Each id in `template` is `name(slot)` followed by what it answers. Fill the slots in
    `params`; no slots means `params={}`. Ten rows max. If no id fits, say so — do not
    approximate with the nearest. A name slot takes the exact spelling, case-insensitive, or a
    literal piece of it — a misspelling returns 0 rows, so pass the name the data spells. 0
    rows is a finding.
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
    missing = sorted(set(declared) - set(supplied))
    if missing:
        raise TemplateError(
            f"template {template!r} needs {missing[0]!r} "
            f"({declared[missing[0]]}). It takes: {', '.join(sorted(declared))}"
        )

    bound: dict[str, Any] = {}
    for slot, kind in declared.items():
        bound[slot] = _coerce(slot, kind, supplied[slot])

    bound["limit"] = max(1, min(int(limit or tpl.TOP_N), tpl.TOP_N))

    from relate_comms import tools as tools_module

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
    return {**result, "template": template, "slots": bound}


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
    return value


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


def _coerce(slot: str, kind: str, value: Any) -> Any:
    """Turn one supplied value into what the query expects, or raise a readable error."""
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

    if kind == "platform":
        cleaned = tpl.normalise_platform(value)
        if cleaned is None:
            raise TemplateError(
                f"slot {slot!r} needs a platform, one of: {', '.join(tpl.PLATFORMS)}"
            )
        return cleaned

    if kind == "date":
        text = str(value or "").strip()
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
