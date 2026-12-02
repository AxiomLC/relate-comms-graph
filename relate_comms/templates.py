"""Pre-written Cypher, chosen by id, with slots the model fills.

**Why templates exist.** Measured 2026-11-30: a general 8B model wrote Cypher for this schema
four times and invented something each time — a `:Platform` label, a `MERGED` edge, a `name`
property on `:Product`, `[:*?]` as a relationship. CypherBench puts sub-10B models under 20%
execution accuracy; this store agreed exactly. A template is a query that was already written,
already run, and cannot be invented wrong.

**What the model does instead.** It picks an `id` and fills slots. That is the same skill as
tool selection, which it already passes.

Design rules, each learned from a real failure:

1. **Never match by `key`.** Keys are `canon`-generated — `product:linked in` has a space,
   `person:bernard williams (441)` has a bracket. A guessed key returns 0 rows and raises
   nothing, which is indistinguishable from "the data is absent". Every lookup below uses
   `display_name` with `CONTAINS` or `=`.
2. **Slots are `$` parameters, always.** The model supplies arguments; the driver binds them.
   No string interpolation means no injection and no quote bugs.
3. **Every query is capped at `TOP_N`.** A hop can return thousands of rows on a bigger store,
   and the answer pass has 8k of context in total.
4. **0 rows is a finding.** "Bernard has no shared threads" is a true answer, and the map
   instruction says so rather than letting the model call it a failed query.
5. **Entity and platform slots are normalised, not trusted.** A user types `adidas` (the store
   has `Adidas Samba`) or `LINKEDIN` (the store has `linkedin`), and a slot that forwards that
   verbatim finds nothing. See `normalise` below.
"""
from __future__ import annotations

import re
from typing import Any

# **Ten.** Every template returns at most this many rows. Rationale is not taste: the answer
# pass is `system + history + tool result` against `num_ctx 8192`, and `MAX_TOOL_CHARS` is
# 2,500. Ten rows of ~200 chars each fits; twenty did not, and a truncated result is what made
# the model report "nothing found" over ten real hits.
TOP_N = 10

# The platforms a `platforms` list can contain. Lower-case, as the store writes them.
PLATFORMS = ("email", "linkedin", "messenger", "sms", "telegram", "whatsapp")

# `platforms` (a list) vs `platform` (one string, first by date). Verified on the live store:
# filtering Products by the *string* found 18, by the *list* found 21. Three entities are
# invisible to the string, which is the documented trap and the reason H4 filters messages.
PLATFORM_LIST = "platforms"


class TemplateError(Exception):
    """A slot or template id the runner refused, with a message a model can act on.

    Defined here rather than reusing `tools.ToolError` because `relate_comms.query` must not
    import `tools` at module level: `tools` registers `run_cypher_template` at the end of its own body,
    which would be a cycle. `query` re-raises these as `ToolError` for the tool surface.
    """


def normalise_platform(value: str | None) -> str | None:
    """`LINKEDIN`, `LinkedIn` and `linked in` all become `linkedin`; unknown returns `None`.

    Returns `None` rather than a guess: a platform that is not one of the six is a mistake the
    caller should see, not a filter that silently matches nothing.
    """
    if not value:
        return None
    squashed = re.sub(r"[\s_-]+", "", str(value)).lower()
    for platform in PLATFORMS:
        if re.sub(r"[\s_-]+", "", platform) == squashed:
            return platform
    return None


def normalise_entity(value: str | None) -> str | None:
    """Text for a `CONTAINS` match — trimmed and lower-cased, nothing more.

    **Deliberately does not expand or stem.** `adidas` must match `Adidas Samba`, which
    `CONTAINS` already does; `eleanor` must match `Eleanor Saunders`, same. What it must not do
    is rewrite the term: a `canon`-style expansion here would turn `adidas` into something the
    store never wrote. Case is the only thing the store cannot do for itself, because
    `display_name` is preserved verbatim and `CONTAINS` is case-sensitive.
    """
    text = str(value or "").strip()
    return text.lower() or None


# ---------------------------------------------------------------- the templates
#
# `about` is a **tag phrase written for matching, not for reading**: a noun phrase, no article,
# no verb, ≤ 40 chars. That is load-bearing: the model's only decision is choosing between
# neighbours, so two entries that read alike are one entry with two names, and prose costs
# context on every `-auto-` turn, which is the single largest fixed cost of a turn.
#
# **Two entries were dropped on 2026-11-30, not silently trimmed.** `person_albums` returned
# 0 rows on every live sample (it needs group threads to fire) and `people_i_never_spoke_to`
# was included on completeness grounds and nobody asks for it. Kept here as a note so the
# decision is reviewable; recover them from git history if that changes.
#
# `slots` maps a parameter to its kind, which `run_cypher_template` validates before running. The kinds
# are: person, entity, thread, date, platform, limit.

TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "id": "find_person",
        "about": "person by name (exact or a literal part)",
        "slots": {"person": "person"},
        # **`display_name`, not the key.** Verified 2026-12-01: `display_name` holds the raw
        # spelling the user knows (`Larry Iversen`, `Larry Almeida RN`) while the key holds the
        # normalised form (`person:lawrence iversen`). So "Larry" matches here and would not
        # match a key lookup — this is the template for a name the user typed.
        #
        # **`CONTAINS`, so exact or a literal fragment — never a misspelling.** `Iversen`,
        # `Iver` and `larry` all match; `Iversn` matches nothing. The slot is not fuzzy and
        # cannot be: Relate 1.5.0 has no edit-distance function. That is the documented
        # contract, not a gap to be worked around in a test.
        "cypher": (
            "MATCH (c:Correspondent) "
            "WHERE toLower(c.display_name) CONTAINS $person "
            "RETURN c.display_name AS name, c.key AS key, c.platforms AS platforms "
            "ORDER BY size(c.platforms) DESC LIMIT $limit"
        ),
    },
    {
        "id": "find_entity",
        "about": "entity by name (exact or a literal part)",
        "slots": {"entity": "entity"},
        # Same rule as `find_person`: `CONTAINS` on the lowercased `display_name`, so a real
        # spelling or a literal piece of it matches and a typo returns 0 rows by design.
        "cypher": (
            "MATCH (e) WHERE (e:Place OR e:Organization OR e:Product) "
            "AND toLower(e.display_name) CONTAINS $entity "
            "RETURN e.display_name AS name, labels(e)[0] AS kind, e.key AS key, "
            "e.platforms AS platforms, e.mention_count AS mentions "
            "ORDER BY mentions DESC LIMIT $limit"
        ),
    },
    {
        "id": "threads_with_person",
        "about": "conversations with a person",
        "slots": {"person": "person"},
        "cypher": (
            "MATCH (t:Thread)-[:WITH]->(c:Correspondent) "
            "WHERE toLower(c.display_name) CONTAINS $person "
            "OPTIONAL MATCH (m:Message)-[:IN]->(t) "
            "RETURN t.key AS key, t.title AS title, t.platform AS platform, "
            "count(m) AS messages, max(m.ts_utc) AS last "
            "ORDER BY last DESC LIMIT $limit"
        ),
    },
    {
        "id": "messages_with_person",
        "about": "recent messages with a person",
        "slots": {"person": "person"},
        "cypher": (
            "MATCH (m:Message)-[:IN]->(t:Thread)-[:WITH]->(c:Correspondent) "
            "WHERE toLower(c.display_name) CONTAINS $person "
            "RETURN m.key AS key, m.platform AS platform, m.ts_utc AS ts, "
            "m.is_self AS mine, m.sender_name AS sender, substring(m.body,0,200) AS body "
            "ORDER BY ts DESC LIMIT $limit"
        ),
    },
    {
        "id": "messages_between",
        "about": "messages with a person, dated range",
        "slots": {"person": "person", "from": "date", "to": "date"},
        "cypher": (
            "MATCH (m:Message)-[:IN]->(t:Thread)-[:WITH]->(c:Correspondent) "
            "WHERE toLower(c.display_name) CONTAINS $person "
            "AND m.ts_utc >= $from AND m.ts_utc < $to "
            "RETURN m.key AS key, m.ts_utc AS ts, m.is_self AS mine, "
            "m.sender_name AS sender, substring(m.body,0,200) AS body "
            "ORDER BY ts DESC LIMIT $limit"
        ),
    },
    {
        "id": "thread_detail",
        "about": "messages in one conversation",
        "slots": {"thread": "thread"},
        "cypher": (
            "MATCH (m:Message)-[:IN]->(t:Thread {key: $thread}) "
            "RETURN m.key AS key, m.ts_utc AS ts, m.is_self AS mine, "
            "m.sender_name AS sender, substring(m.body,0,300) AS body "
            "ORDER BY ts DESC LIMIT $limit"
        ),
    },
    {
        "id": "thread_entities",
        "about": "subjects in one conversation",
        "slots": {"thread": "thread"},
        "cypher": (
            "MATCH (t:Thread {key: $thread})<-[:IN]-(m:Message)-[:MENTIONS]->(e) "
            "WHERE (e:Place OR e:Organization OR e:Product) "
            "RETURN e.display_name AS entity, labels(e)[0] AS kind, "
            "count(DISTINCT m) AS mentions "
            "ORDER BY mentions DESC LIMIT $limit"
        ),
    },
    {
        "id": "person_entities",
        "about": "subjects a person talks about",
        "slots": {"person": "person"},
        "cypher": (
            "MATCH (a:Correspondent) WHERE toLower(a.display_name) CONTAINS $person "
            "MATCH (a)-[:WITH]-(t:Thread)<-[:IN]-(m:Message)-[:MENTIONS]->(e) "
            "WHERE (e:Place OR e:Organization OR e:Product) "
            "RETURN e.display_name AS entity, labels(e)[0] AS kind, "
            "count(DISTINCT m) AS mentions "
            "ORDER BY mentions DESC LIMIT $limit"
        ),
    },

    {
        "id": "threads_by_person_count",
        "about": "most conversations, per person",
        "slots": {},
        "cypher": (
            "MATCH (t:Thread)-[:WITH]->(c:Correspondent) "
            "RETURN c.display_name AS person, count(t) AS threads, "
            "c.platforms AS platforms "
            "ORDER BY threads DESC LIMIT $limit"
        ),
    },
    {
        "id": "unanswered_threads",
        "about": "conversations waiting on my reply",
        "slots": {},
        "cypher": (
            "MATCH (t:Thread)<-[:IN]-(m:Message) "
            "WITH t, m ORDER BY m.ts_utc DESC "
            "WITH t, collect(m)[0] AS lastm "
            "WHERE lastm.is_self = false "
            "RETURN t.key AS key, t.title AS title, lastm.ts_utc AS last, "
            "lastm.sender_name AS awaiting "
            "ORDER BY last DESC LIMIT $limit"
        ),
    },

    {
        "id": "messages_in_range",
        "about": "message volume in a date range",
        "slots": {"from": "date", "to": "date"},
        "cypher": (
            "MATCH (m:Message) "
            "WHERE m.ts_utc >= $from AND m.ts_utc < $to "
            "RETURN count(m) AS messages, count(DISTINCT m.platform) AS platforms, "
            "collect(DISTINCT m.platform) AS platform_list"
        ),
    },
    {
        "id": "top_entities",
        "about": "top mentioned entities",
        "slots": {},
        "cypher": (
            "MATCH (m:Message)-[:MENTIONS]->(e) "
            "WHERE (e:Place OR e:Organization OR e:Product) "
            "RETURN e.display_name AS name, labels(e)[0] AS kind, "
            "count(DISTINCT m) AS mentions, e.platforms AS platforms "
            "ORDER BY mentions DESC LIMIT $limit"
        ),
    },
    {
        "id": "entity_mentions",
        "about": "messages mentioning an entity",
        "slots": {"entity": "entity"},
        "cypher": (
            "MATCH (m:Message)-[:MENTIONS]->(e) "
            "WHERE (e:Place OR e:Organization OR e:Product) "
            "AND toLower(e.display_name) CONTAINS $entity "
            "RETURN m.key AS key, m.platform AS platform, m.ts_utc AS ts, "
            "e.display_name AS entity, substring(m.body,0,200) AS body "
            "ORDER BY ts DESC LIMIT $limit"
        ),
    },
    {
        "id": "entities_alongside",
        "about": "entities mentioned beside one",
        "slots": {"entity": "entity"},
        "cypher": (
            "MATCH (p) WHERE (p:Place OR p:Organization OR p:Product) "
            "AND toLower(p.display_name) = $entity "
            "MATCH (p)<-[:MENTIONS]-(m:Message)-[:MENTIONS]->(e) "
            "WHERE e <> p AND (e:Place OR e:Organization OR e:Product) "
            "RETURN e.display_name AS alongside, labels(e)[0] AS kind, "
            "count(DISTINCT m) AS times "
            "ORDER BY times DESC LIMIT $limit"
        ),
    },
    {
        "id": "entity_across_platforms",
        "about": "entity per platform, mention counts",
        "slots": {"entity": "entity"},
        "cypher": (
            "MATCH (m:Message)-[:MENTIONS]->(e) "
            "WHERE (e:Place OR e:Organization OR e:Product) "
            "AND toLower(e.display_name) CONTAINS $entity "
            "RETURN e.display_name AS entity, m.platform AS platform, "
            "count(DISTINCT m) AS messages "
            "ORDER BY messages DESC LIMIT $limit"
        ),
    },
    {
        "id": "cross_platform_entities",
        "about": "entities spanning N platforms",
        "slots": {"min_platforms": "number"},
        "cypher": (
            "MATCH (e) WHERE (e:Place OR e:Organization OR e:Product) "
            "AND size(coalesce(e.platforms, [])) >= $min_platforms "
            "RETURN e.display_name AS name, labels(e)[0] AS kind, "
            "e.platforms AS platforms, size(e.platforms) AS n "
            "ORDER BY n DESC LIMIT $limit"
        ),
    },
    {
        "id": "bridge_entities",
        "about": "entities on two given platforms",
        "slots": {"platform_a": "platform", "platform_b": "platform"},
        "cypher": (
            "MATCH (e) WHERE (e:Place OR e:Organization OR e:Product) "
            "MATCH (e)<-[:MENTIONS]-(m1:Message) WHERE m1.platform = $platform_a "
            "MATCH (e)<-[:MENTIONS]-(m2:Message) WHERE m2.platform = $platform_b "
            "RETURN e.display_name AS entity, labels(e)[0] AS kind, "
            "count(DISTINCT m1) AS on_first, count(DISTINCT m2) AS on_second "
            "ORDER BY on_first + on_second DESC LIMIT $limit"
        ),
    },
    {
        "id": "search_body",
        "about": "messages containing exact words",
        "slots": {"words": "entity"},
        "cypher": (
            "MATCH (m:Message) "
            "WHERE toLower(m.body) CONTAINS $words "
            "RETURN m.key AS key, m.platform AS platform, m.ts_utc AS ts, "
            "m.sender_name AS sender, substring(m.body,0,200) AS body "
            "ORDER BY ts DESC LIMIT $limit"
        ),
    },
    {
        "id": "platform_counts",
        "about": "messages per platform",
        "slots": {},
        "cypher": (
            "MATCH (m:Message) "
            "RETURN m.platform AS platform, count(m) AS messages "
            "ORDER BY messages DESC"
        ),
    },
    {
        "id": "attachment_threads",
        "about": "conversations with attachments",
        "slots": {},
        "cypher": (
            "MATCH (m:Message)-[:IN]->(t:Thread) "
            "MATCH (m)-[:HAS_ATTACHMENT]->(a:Attachment) "
            "RETURN t.key AS key, t.title AS title, count(DISTINCT a) AS files "
            "ORDER BY files DESC LIMIT $limit"
        ),
    },
)

TEMPLATE_BY_ID = {t["id"]: t for t in TEMPLATES}
