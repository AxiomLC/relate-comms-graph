"""Run a template by id: bind slots, validate them, cap the rows.

`run_query` is the tool the chat calls instead of writing Cypher. Everything a model got wrong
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
# module at the end of its own body (to register `run_query`), so a top-level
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
_KINDS = {"person", "entity", "thread", "date", "platform", "number"}

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def run_query(
    template: TemplateId,
    params: dict[str, Any] | None = None,
    *,
    limit: int = tpl.TOP_N,
    write_enabled: bool = False,
) -> dict[str, Any]:
    """Structural question: pick one template id, fill its slots. Never write Cypher.

    Each id in `template` is `name(slot)` followed by what it answers. Fill the slots in
    `params`; no slots means `params={}`. Ten rows max. If no id fits, say so — do not
    approximate with the nearest. Names are partial and case-insensitive. 0 rows is a finding.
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

    # **A thread key is checked against the store before the query runs.** Measured
    # 2026-12-01 14:55: the model passed a thread *title* (`"Eric McLaughlin; 09-01-2025->"`)
    # instead of the key (`telegram:9004711236`), the template matched nothing, and it then
    # explained the zero rows with an invented schema claim — ":MENTIONS does not exist". A
    # 0-row result is indistinguishable from a mistake, so a wrong key must not reach it.
    #
    # The check is one indexed lookup and it is worth it: the refusal names the real key, so
    # the model can fix the slot on the round it has instead of fabricating a reason.
    if "thread" in bound:
        _require_thread(bound["thread"], tools_module)

    result = tools_module.run_cypher(
        found["cypher"], bound, limit=tpl.TOP_N, write_enabled=write_enabled,
    )
    # Same shape `run_cypher` returns, so `chat_viewer` and the Viewer need no change — plus
    # the id that produced it, which is what the trace and the UI label should show.
    return {**result, "template": template, "slots": bound}


def _require_thread(key: str, tools_module: Any) -> None:
    """Raise unless `key` is a real Thread key, naming a real one when it is not.

    **A title is the common miss, so the error says so explicitly.** A thread's `title` is
    what the UI displays (`Eric McLaughlin; 09-01-2025->`) and its `key` is what every
    template needs (`telegram:9004711236`); a model reading its own previous answer has the
    title in front of it. Naming the difference is cheaper than letting it retry blind.
    """
    rows = tools_module.run_cypher(
        "MATCH (t:Thread) WHERE t.key = $k "
        "OPTIONAL MATCH (c:Correspondent)-[:WITH]->(t) "
        "RETURN t.key AS key, t.title AS title, collect(c.display_name) AS people LIMIT 1",
        {"k": key},
    ).get("rows") or []
    if rows:
        return

    # Not a key. Was it a title? That turns "0 rows" into "you passed the title".
    by_title = tools_module.run_cypher(
        "MATCH (t:Thread) WHERE toLower(t.title) CONTAINS toLower($t) "
        "RETURN t.key AS key, t.title AS title LIMIT 3",
        {"t": key},
    ).get("rows") or []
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

    **Measured 2026-11-30, the day `run_query` shipped.** `qwen3:8b` picked
    `cross_platform_entities` and passed `{platform: 'linkedin'}`. The tool refused it
    correctly — "requires `min_platforms`, not `platform`" — and the model *reported the
    refusal* instead of answering. Correct behaviour, no answer.

    The cause is that the schema listed 22 ids and no slots, so the model had to guess
    argument names from the question's wording ("LinkedIn", "platforms"). This function
    supplies the missing half; `tools._run_query_registered` folds it into the enum so the
    model sees `cross_platform_entities(min_platforms)` and nothing to guess.
    """
    return {
        t["id"]: sorted((t.get("slots") or {}).keys()) for t in tpl.TEMPLATES
    }
