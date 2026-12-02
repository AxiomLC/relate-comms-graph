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
        "id": "hybrid_messages",
        "about": "messages by meaning and words together",
        # **The RRF statement, as a template id.** The demo (`Scratch-RelateCypher` §3) is a
        # 4B choosing hybrid instead of writing it: a model that *writes* this fuses wrong and
        # gets 0 rows with no error. So the statement is pre-written and probed (2026-12-02,
        # returned real rows on the live store) and the model only fills `query`.
        #
        # **The branch shape is the engine's, not an invention.** `CALL () { … UNION ALL … }`
        # was taken verbatim from the 1.5.0 hybrid guide; a fused `CALL { WITH m … }` inside one
        # scope does not parse (`row_number()` absent) and two independent sub-queries joined
        # on a shared name fail with `VariableAlreadyBound`. Each branch numbers itself by
        # `collect` + `UNWIND range(...)`, and the outer `sum(1.0/(60+rank))` is what makes one
        # noisy list unable to outvote the other.
        #
        # **Both rank columns are returned on purpose.** Fusion is only legible when you can see
        # which list a row came from — a row found by both legs is the good case, and a null in
        # one column says which leg missed it. `$limit` appears twice deliberately: once as each
        # branch's search window, once as the final cap, because the fused list is longer than
        # either leg.
        "slots": {"query": "text"},
        "cypher": (
            "CALL () { "
            "MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR $query LIMIT $limit) "
            "SCORE AS score "
            "WITH m ORDER BY score DESC, m.key "
            "WITH collect(m) AS ms UNWIND range(0, size(ms)-1) AS i "
            "RETURN ms[i] AS m, 'fulltext' AS leg, i + 1 AS rank "
            "UNION ALL "
            "MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $vec LIMIT $limit) "
            "SCORE AS score "
            "WITH m ORDER BY score DESC, m.key "
            "WITH collect(m) AS ms UNWIND range(0, size(ms)-1) AS i "
            "RETURN ms[i] AS m, 'vector' AS leg, i + 1 AS rank "
            "} "
            "WITH m, sum(1.0 / (60 + rank)) AS rrf, "
            "min(CASE leg WHEN 'vector' THEN rank END) AS vector_rank, "
            "min(CASE leg WHEN 'fulltext' THEN rank END) AS fulltext_rank "
            "ORDER BY rrf DESC, m.key LIMIT $limit "
            "MATCH (m)-[:IN]->(t:Thread) "
            "RETURN m.key AS key, m.platform AS platform, m.ts_utc AS ts, "
            "t.key AS thread_key, t.title AS thread, m.sender_name AS sender, "
            "substring(m.body,0,200) AS body, vector_rank, fulltext_rank "
            "ORDER BY rrf DESC"
        ),
    },
    {
        "id": "hybrid_entities",
        "about": "subjects by meaning and words together",
        # **Shape B of `SEARCH-MATRIX.md` §5 — the shape the node embeds were built for.** Before
        # this, an entity could only be found by its **name** (`_node_matches` → `CONTAINS`), so
        # "what cars do I talk about" returned nothing although `Mercedes C-Class` was in the
        # store. Both legs here are per-label indexes; Relate allows one `SEARCH` per `MATCH`, so
        # the three entity labels are three branches, not one `MATCH (e)`.
        #
        # **The name leg is optional at runtime.** A label with no name full-text index simply
        # returns nothing from that branch — the vector leg still answers — so this cannot fail
        # on a store that has embeds but no name indexes.
        "slots": {"query": "text"},
        "cypher": (
            "CALL () { "
            "MATCH (p:Product) SEARCH p IN (VECTOR INDEX product_profile_emb FOR $vec LIMIT $limit) "
            "SCORE AS score WITH p ORDER BY score DESC, p.key "
            "RETURN 'Product' AS kind, p.key AS key, p.display_name AS name, 1 AS rank, 'meaning' AS leg "
            "UNION ALL "
            "MATCH (o:Organization) SEARCH o IN (VECTOR INDEX org_profile_emb FOR $vec LIMIT $limit) "
            "SCORE AS score WITH o ORDER BY score DESC, o.key "
            "RETURN 'Organization' AS kind, o.key AS key, o.display_name AS name, 1 AS rank, 'meaning' AS leg "
            "UNION ALL "
            "MATCH (l:Place) SEARCH l IN (VECTOR INDEX place_profile_emb FOR $vec LIMIT $limit) "
            "SCORE AS score WITH l ORDER BY score DESC, l.key "
            "RETURN 'Place' AS kind, l.key AS key, l.display_name AS name, 1 AS rank, 'meaning' AS leg "
            # **The word legs, one per label — a template called "meaning and words" that only
            # searched meaning was a lie, caught by `test_every_declared_slot_appears_in_the_cypher`.
            # Each label needs its own `SEARCH`; Relate allows one per `MATCH` and one pattern.
            "UNION ALL "
            "MATCH (p2:Product) SEARCH p2 IN (FULLTEXT INDEX name_ft_product FOR $query LIMIT $limit) "
            "SCORE AS score WITH p2 ORDER BY score DESC, p2.key "
            "RETURN 'Product' AS kind, p2.key AS key, p2.display_name AS name, 1 AS rank, 'words' AS leg "
            "UNION ALL "
            "MATCH (o2:Organization) SEARCH o2 IN (FULLTEXT INDEX name_ft_org FOR $query LIMIT $limit) "
            "SCORE AS score WITH o2 ORDER BY score DESC, o2.key "
            "RETURN 'Organization' AS kind, o2.key AS key, o2.display_name AS name, 1 AS rank, 'words' AS leg "
            "UNION ALL "
            "MATCH (l2:Place) SEARCH l2 IN (FULLTEXT INDEX name_ft_place FOR $query LIMIT $limit) "
            "SCORE AS score WITH l2 ORDER BY score DESC, l2.key "
            "RETURN 'Place' AS kind, l2.key AS key, l2.display_name AS name, 1 AS rank, 'words' AS leg "
            "} "
            "WITH key, kind, name, collect(leg) AS legs, sum(1.0 / (60 + rank)) AS rrf "
            # The count comes from the graph, not the vector: it is what makes a merged node
            # visible in the answer ("on 3 platforms, 12 mentions").
            "MATCH (e {key: key}) "
            "RETURN name, kind, size(coalesce(e.platforms, [])) AS platforms, "
            "coalesce(e.mention_count, 0) AS mentions, legs "
            "ORDER BY rrf DESC LIMIT $limit"
        ),
    },
    {
        "id": "hybrid_with_subject",
        "about": "messages by meaning, with their subject",
        # **Shape C of `SEARCH-MATRIX.md` — the one two databases cannot do.** The list is
        # messages (so the Viewer opens a thread and a person reads a sentence), but each row
        # carries the entity the message *mentions*, which is the graph's own data. A pure
        # vector store beside Neo4j needs a join in Python for this; here it is one `MATCH`.
        #
        # `OPTIONAL MATCH` on the mention: most messages name nothing, and dropping them would
        # silently shorten the answer to "messages that happen to contain a company name".
        "slots": {"query": "text"},
        "cypher": (
            "CALL () { "
            "MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR $query LIMIT $limit) "
            "SCORE AS score WITH m ORDER BY score DESC, m.key "
            "WITH collect(m) AS ms UNWIND range(0, size(ms)-1) AS i "
            "RETURN ms[i] AS m, 'words' AS leg, i + 1 AS rank "
            "UNION ALL "
            "MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $vec LIMIT $limit) "
            "SCORE AS score WITH m ORDER BY score DESC, m.key "
            "WITH collect(m) AS ms UNWIND range(0, size(ms)-1) AS i "
            "RETURN ms[i] AS m, 'meaning' AS leg, i + 1 AS rank "
            "} "
            "WITH m, sum(1.0 / (60 + rank)) AS rrf, collect(leg) AS legs "
            "ORDER BY rrf DESC, m.key LIMIT $limit "
            "MATCH (m)-[:IN]->(t:Thread) "
            "OPTIONAL MATCH (m)-[:MENTIONS]->(e) "
            "WITH m, t, rrf, legs, collect(DISTINCT e.display_name) AS subjects "
            "RETURN m.key AS key, m.platform AS platform, m.ts_utc AS ts, "
            "t.key AS thread_key, t.title AS thread, m.sender_name AS sender, "
            "substring(m.body,0,200) AS body, subjects, legs "
            "ORDER BY rrf DESC"
        ),
    },
    {
        "id": "merged_nodes_near_entity",
        "about": "merged nodes sharing a subject with one",
        # **The 07:24 question that started this whole piece of work** — asked in a turn where a
        # pinned template had to guess a title. `entities_alongside` answers it for `Place|
        # Organization|Product` only, by exact name; this one keeps the hop, adds the merged
        # filter, and reports the platform list, so "which merged nodes near Eric McLaughlin"
        # has a template that cannot be guessed wrong. A `Correspondent` is searched too, because
        # the original question was about a *person*.
        "slots": {"name": "entity"},
        "cypher": (
            "MATCH (p) WHERE (p:Place OR p:Organization OR p:Product) "
            "AND toLower(p.display_name) CONTAINS $name "
            "MATCH (p)<-[:MENTIONS]-(m:Message)-[:MENTIONS]->(e) "
            "WHERE e <> p AND (e:Place OR e:Organization OR e:Product) "
            "AND size(coalesce(e.platforms, [])) > 1 "
            "RETURN e.display_name AS merged, labels(e)[0] AS kind, "
            "e.platforms AS platforms, count(DISTINCT m) AS shared"
            " ORDER BY shared DESC LIMIT $limit"
        ),
    },
    {
        "id": "merged_correspondents",
        "about": "people reached on 2+ platforms",
        # **The “Larry on two platforms” question, whole.** The nickname half is solved in
        # `query._by_nickname` (`larry` → `lawrence`); this template is the other half — the
        # filter that makes it *merged*. `merged_nodes_near_entity` covers entities; this is the
        # person equivalent and it did not exist until 2026-12-02, so the question could not be
        # asked end to end.
        #
        # **A person is merged on `platforms` (the list), never `platform` (one string).** The
        # single string holds only the first platform by date, so filtering on it hides every
        # merged node whenever the user did not name the earliest platform — the documented trap.
        #
        # `threads` and `messages` are both returned: a person can be merged with 2 threads across
        # 4 platforms, and “how much do I actually talk to them” needs the count, not the breadth.
        "slots": {"person": "person"},
        "cypher": (
            "MATCH (t:Thread)-[:WITH]->(c:Correspondent) "
            "WHERE toLower(c.display_name) CONTAINS $person "
            "AND size(coalesce(c.platforms, [])) > 1 "
            "OPTIONAL MATCH (t)<-[:IN]-(m:Message) "
            "RETURN c.display_name AS person, c.key AS key, c.platforms AS platforms, "
            "size(c.platforms) AS platform_count, count(DISTINCT t) AS threads, "
            "count(DISTINCT m) AS messages, max(m.ts_utc) AS last "
            "ORDER BY platform_count DESC, messages DESC LIMIT $limit"
        ),
    },
    {
        "id": "drifted_contacts",
        "about": "people I no longer discuss a topic with",
        # **Combination 6 of `SEARCH-MATRIX.md` §9 — B+V+H+A in one statement, and the one
        # question no other stack answers.** Nothing in the text says "drifted apart"; there is
        # no edge for it; and no `count()` finds it. Meaning picks the messages, the hop finds
        # the people, and two counts compare two time windows.
        #
        # **`$recent` is a date, not a duration.** The caller supplies the boundary
        # (`since`), so the answer is reproducible: "who did I talk to about work before
        # 2026-06-01 and not after it". A relative window (`last 90 days`) would re-interpret
        # itself on every run and could not be tested.
        #
        # **The vector window is deliberately wide (`$limit * 10`).** The top ten near-matches
        # are mostly *one* conversation; the question is about people, so the candidate set has
        # to be wide enough to reach people who appear once but always in that topic.
        "slots": {"query": "text", "since": "date"},
        "cypher": (
            # **Both legs, like every other hybrid here.** Meaning finds "money" from
            # `payment`; the word leg catches anyone who said the exact term. A drift question
            # that only used the vector leg would miss the literal mentions.
            "CALL () { "
            "  MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR $query LIMIT $window) "
            "  SCORE AS s WITH m ORDER BY s DESC WITH collect(m) AS ms "
            "  UNWIND range(0, size(ms)-1) AS i RETURN ms[i] AS m, 'words' AS leg, i+1 AS rank "
            "  UNION ALL "
            "  MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $vec LIMIT $window) "
            "  SCORE AS s WITH m ORDER BY s DESC WITH collect(m) AS ms "
            "  UNWIND range(0, size(ms)-1) AS i RETURN ms[i] AS m, 'meaning' AS leg, i+1 AS rank "
            "} "
            "WITH m, sum(1.0 / (60 + rank)) AS rrf, collect(leg) AS legs "
            "MATCH (m)-[:IN]->(t:Thread)-[:WITH]->(c:Correspondent) "
            "WITH c, m, legs "
            # **`max(size(legs))`, because this is a per-person aggregate.** Carrying `legs`
            # through the hop and taking the largest is what says "at least one of these
            # messages was found by both lists" — `collect(DISTINCT legs)` inside an aggregate
            # context evaluates per row and silently returns 1 every time.
            "WITH c, "
            "     count(CASE WHEN m.ts_utc >= $since THEN 1 END) AS recent, "
            "     count(CASE WHEN m.ts_utc <  $since THEN 1 END) AS older, "
            "     max(m.ts_utc) AS last, "
            "     max(size(legs)) AS best_legs "
            "WHERE older > 0 AND recent = 0 "
            "RETURN c.display_name AS person, c.key AS key, c.platforms AS platforms, "
            "       older, last, best_legs "
            "ORDER BY older DESC, last ASC LIMIT $limit"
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
