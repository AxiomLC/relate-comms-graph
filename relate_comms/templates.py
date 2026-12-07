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

# **The vector-relevance gate — off by default. The 0.75 value (2026-12-03) is RETIRED (2026-12-07).**
#
# A vector `SEARCH` always fills its `LIMIT` with a score and no relevance floor. The
# 2026-12-03 fix put a `WHERE s >= 0.75` on every vector leg to stop junk seeds reaching the
# hop. **Measured 2026-12-07 (`more_docs/EmbedQueryResearch.md` §0, `tools/embed_bands.py`), the gate fails:**
#
#   after task prefixes:  real topics top-1 0.658 – 0.736
#                         noise topics top-1 0.593 – 0.711
#
# The two bands OVERLAP. A single real hit (`databases and companies` 0.658) sits below two
# noise probes (`shipping delays` 0.711, `coffee` 0.684), and the `cameras` CANON answer
# (the §8 A7 regression case) scores 0.693 — below 0.75, so the old floor dropped the very
# thing it was meant to keep. **No single cosine cutoff separates EmbeddingGemma's
# anisotropic output**; Google's own unrelated-sentence example scores 0.688, and
# `king`/`car` 0.835.
#
# So the floor is **0.0 by default** — the vector leg is ungated, and relevance comes from
# fusion/rank, not an absolute score. This is Neo4j's and OpenSearch's explicit guidance
# (`more_docs/EmbedQueryResearch.md` §5): never put a `min_score` on a leg feeding a rank fusion; the candidate
# window (`$window` = 10 x limit) is the gate, ranked by RRF. A caller may still pass `floor`
# explicitly for a deliberate abstain path — that value, not a guess, is the only cutoff used.
#
# **Corpus-tuned, not universal.** A different embedder or store needs its own measurement;
# both loops bind `$floor`, so a caller can still override it per query.
VECTOR_FLOOR = 0.0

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
        "id": "who_topic_h",
        "about": "who talks about a topic",
        "slots": {"topic": "text", "from": "date", "to": "date"},
        # **Covers 1a / 4b / 4d in `SCRATCH-template-scheme` §7.** Words and meaning pick the
        # messages, the hop finds the people, a count ranks them — the old `drifted_contacts`
        # without the drift window, and with `from`/`to` as optional bounds instead of `since`.
        #
        # **Empty date = no bound.** `$from` and `$to` arrive as `""` when the user gave no
        # range; the two `CASE` clauses are what make that mean "no filter" rather than
        # "compare against an empty string", which would drop every row.
        #
        # `$window` is wider than `$limit`: the question is about people, and the top ten
        # near-matches are usually one conversation.
        #
        # **The vector leg is corroborated, not floor-gated (`more_docs/EmbedQueryResearch.md` §0/§4).** Measured
        # 2026-12-07 on nomic: vector ranks 2..N are noise even when rank-1 is right, and no
        # absolute cosine separates real from noise (bands overlap). So a vector hit drives the
        # hop only if it is the vector leg's **top-1**, OR it also appears in the fulltext leg
        # (corroboration). Each branch tags its `leg` and its `rank`; the outer `WHERE` keeps
        # `words` always, and `meaning` only at rank 1. A word-covered message survives through
        # the words branch regardless of its vector rank — that is the corroboration.
        "cypher": (
            "CALL () { "
            "  MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR $topic LIMIT $window) "
            "  SCORE AS s WITH m ORDER BY s DESC WITH collect(m) AS ms "
            "  UNWIND range(0, size(ms)-1) AS i RETURN ms[i] AS m, 'words' AS leg, i + 1 AS rank "
            "  UNION ALL "
            "  MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $vec LIMIT $window) "
            "  SCORE AS s WHERE s >= $floor WITH m, s ORDER BY s DESC WITH collect(m) AS ms "
            "  UNWIND range(0, size(ms)-1) AS i RETURN ms[i] AS m, 'meaning' AS leg, i + 1 AS rank "
            "} "
            "WITH m, collect(leg) AS legs, min(rank) AS best_rank "
            "WHERE 'words' IN legs OR ('meaning' IN legs AND best_rank = 1) "
            "WITH DISTINCT m "
            "WHERE ($from = '' OR m.ts_utc >= $from) "
            "  AND ($to = '' OR m.ts_utc < $to) "
            "MATCH (m)-[:IN]->(t:Thread)-[:WITH]->(c:Correspondent) "
            "WITH c, count(DISTINCT m) AS about, max(m.ts_utc) AS last "
            "RETURN c.display_name AS person, c.key AS key, c.platforms AS platforms, "
            "       about, last "
            "ORDER BY about DESC, last DESC LIMIT $limit"
        ),
    },
    {
        "id": "entity_topic_h",
        "about": "what entities come up about a topic",
        "slots": {"topic": "text", "person": "person", "from": "date", "to": "date"},
        # **`person` is an optional filter here**, unlike every other `person` slot. Declared in
        # `optional` so the runner binds `""` when it is absent rather than refusing.
        "optional": ("person", "from", "to"),
        # **Covers 2b / 2c / 2e / 4a.** The entity node is what comes back; `person` narrows to
        # one correspondent and the dates narrow the window, but both are optional — a bare
        # `topic` answers "what do I talk about most". `person` is a *filter*, not an identity,
        # so an empty value means "anyone" rather than a refusal.
        # **Corroborated vector leg, as in `who_topic_h`** (`more_docs/EmbedQueryResearch.md` §0/§4): a vector hit
        # drives the entity hop only if it is the vector leg's top-1 or is also word-matched.
        "cypher": (
            "CALL () { "
            "  MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR $topic LIMIT $window) "
            "  SCORE AS s WITH m ORDER BY s DESC WITH collect(m) AS ms "
            "  UNWIND range(0, size(ms)-1) AS i RETURN ms[i] AS m, 'words' AS leg, i + 1 AS rank "
            "  UNION ALL "
            "  MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $vec LIMIT $window) "
            "  SCORE AS s WHERE s >= $floor WITH m, s ORDER BY s DESC WITH collect(m) AS ms "
            "  UNWIND range(0, size(ms)-1) AS i RETURN ms[i] AS m, 'meaning' AS leg, i + 1 AS rank "
            "} "
            "WITH m, collect(leg) AS legs, min(rank) AS best_rank "
            "WHERE 'words' IN legs OR ('meaning' IN legs AND best_rank = 1) "
            "WITH DISTINCT m "
            "WHERE ($from = '' OR m.ts_utc >= $from) "
            "  AND ($to = '' OR m.ts_utc < $to) "
            "OPTIONAL MATCH (m)-[:IN]->(:Thread)-[:WITH]->(p:Correspondent) "
            "  WHERE $person <> '' "
            "WITH m, count(p) AS matched_person "
            "WHERE $person = '' OR matched_person > 0 "
            "MATCH (m)-[:MENTIONS]->(e) "
            "WHERE (e:Place OR e:Organization OR e:Product) "
            "RETURN e.display_name AS entity, e.key AS key, labels(e)[0] AS kind, "
            "       count(DISTINCT m) AS mentions, "
            "       size(coalesce(e.platforms, [])) AS platforms "
            "ORDER BY mentions DESC LIMIT $limit"
        ),
    },
    {
        "id": "messages_topic_h",
        "about": "messages about a topic",
        "slots": {"topic": "text"},
        # **Covers 3a.** The one template whose natural answer is a message list: words and
        # meaning fused, one row per message, with the thread it belongs to so the Viewer opens
        # it. This is the fold of `hybrid_messages` and `hybrid_with_subject` — the subject
        # column the latter added is now on the entity template, so it is not repeated here.
        "cypher": (
            "CALL () { "
            "MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR $topic LIMIT $limit) "
            "SCORE AS score WITH m ORDER BY score DESC, m.key "
            "WITH collect(m) AS ms UNWIND range(0, size(ms)-1) AS i "
            "RETURN ms[i] AS m, 'words' AS leg, i + 1 AS rank "
            "UNION ALL "
            "MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $vec LIMIT $limit) "
            "SCORE AS score WHERE score >= $floor WITH m ORDER BY score DESC, m.key "
            "WITH collect(m) AS ms UNWIND range(0, size(ms)-1) AS i "
            "RETURN ms[i] AS m, 'meaning' AS leg, i + 1 AS rank "
            "} "
            "WITH m, sum(1.0 / (60 + rank)) AS rrf, collect(leg) AS legs "
            "ORDER BY rrf DESC, m.key LIMIT $limit "
            "MATCH (m)-[:IN]->(t:Thread) "
            "RETURN m.key AS key, m.platform AS platform, m.ts_utc AS ts, "
            "t.key AS thread_key, t.title AS thread, m.sender_name AS sender, "
            "substring(m.body,0,200) AS body, legs "
            "ORDER BY rrf DESC"
        ),
    },
    {
        "id": "merged_people",
        "about": "people on several platforms",
        "slots": {"min_platforms": "number"},
        # **Covers 1b / 3b.** A person is merged on `platforms` (the list), never `platform`
        # (one string) — the string holds only the first platform by date and hides every
        # merged node the user did not name earliest. `min_platforms` has a floor of 1 in the
        # validator, so this cannot return "people on zero platforms".
        "cypher": (
            "MATCH (c:Correspondent) "
            "WHERE size(coalesce(c.platforms, [])) >= $min_platforms "
            "OPTIONAL MATCH (c)<-[:WITH]-(t:Thread) "
            "OPTIONAL MATCH (t)<-[:IN]-(m:Message) "
            "RETURN c.display_name AS person, c.key AS key, c.platforms AS platforms, "
            "       size(c.platforms) AS platform_count, count(DISTINCT t) AS threads, "
            "       count(DISTINCT m) AS messages, max(m.ts_utc) AS last "
            "ORDER BY platform_count DESC, messages DESC LIMIT $limit"
        ),
    },
    {
        "id": "entity_alongside",
        "about": "an entity two people both mention",
        "slots": {"person_a": "person", "person_b": "person"},
        # **Covers 2d.** The one genuinely two-hop question in the set: an entity reached from
        # two different correspondents. Kept separate rather than a slot on `entity_topic_h`
        # because it takes *two* names and no topic, which no other template does.
        "cypher": (
            "MATCH (a:Correspondent) WHERE toLower(a.display_name) CONTAINS $person_a "
            "MATCH (b:Correspondent) WHERE toLower(b.display_name) CONTAINS $person_b "
            "AND a.key <> b.key "
            "MATCH (a)<-[:WITH]-(:Thread)<-[:IN]-(:Message)-[:MENTIONS]->(e) "
            "MATCH (b)<-[:WITH]-(:Thread)<-[:IN]-(:Message)-[:MENTIONS]->(e) "
            "WHERE (e:Place OR e:Organization OR e:Product) "
            "RETURN e.display_name AS entity, e.key AS key, labels(e)[0] AS kind "
            "LIMIT $limit"
        ),
    },
    {
        "id": "silent_people",
        "about": "people who stopped discussing a topic",
        "slots": {"topic": "text", "since": "date"},
        # **Covers 4c, and the combo-6 demo.** Kept whole from `drifted_contacts`: two time
        # windows compared over one fused message set. `since` is required here because the
        # question *is* the boundary — a drift answer with no boundary has no meaning.
        #
        # **Corroborated vector leg, as in `who_topic_h`.** This template is the A7 regression
        # case ("not talked to about cameras in 3 months" -> Charlotte Shields): it must keep
        # the semantic Canon hit (vector top-1) while dropping the noise the 200-deep window used
        # to carry in. Same rule: words always, meaning only at rank 1.
        "cypher": (
            "CALL () { "
            "  MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR $topic LIMIT $window) "
            "  SCORE AS s WITH m ORDER BY s DESC WITH collect(m) AS ms "
            "  UNWIND range(0, size(ms)-1) AS i RETURN ms[i] AS m, 'words' AS leg, i + 1 AS rank "
            "  UNION ALL "
            "  MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $vec LIMIT $window) "
            "  SCORE AS s WHERE s >= $floor WITH m, s ORDER BY s DESC WITH collect(m) AS ms "
            "  UNWIND range(0, size(ms)-1) AS i RETURN ms[i] AS m, 'meaning' AS leg, i + 1 AS rank "
            "} "
            "WITH m, collect(leg) AS legs, min(rank) AS best_rank "
            "WHERE 'words' IN legs OR ('meaning' IN legs AND best_rank = 1) "
            "WITH DISTINCT m "
            "MATCH (m)-[:IN]->(:Thread)-[:WITH]->(c:Correspondent) "
            "WITH c, "
            "     count(CASE WHEN m.ts_utc >= $since THEN 1 END) AS recent, "
            "     count(CASE WHEN m.ts_utc <  $since THEN 1 END) AS older, "
            "     max(m.ts_utc) AS last "
            "WHERE older > 0 AND recent = 0 "
            "RETURN c.display_name AS person, c.key AS key, c.platforms AS platforms, "
            "       older, last "
            "ORDER BY older DESC, last ASC LIMIT $limit"
        ),
    },
    {
        "id": "entity_neighbours",
        "about": "what connects to a company or product",
        "slots": {"entity": "entity"},
        # **Covers the structural hop the searches cannot answer.** Measured 2026-12-04:
        # "which product is 2 hops from ABC Corp?" was asked, the model had no template
        # for entity-to-entity structure, and `qwen3.5:4b` (not cypher-capable, so no
        # `run_cypher`) spent its round on `search_vector` calls that rank messages, not
        # relationships — it answered from nothing. The graph answer is one hop per
        # message: shared *threads* are the junction, exactly as `bridged_threads_h`
        # argues — two things the corpus never mentions together have no thread in
        # common, and a thread in common is the relationship a user is pointing at on
        # the canvas.
        #
        # **The named entity can be any of the three extracted kinds.** A `CONTAINS` over
        # `display_name` across Place/Organization/Product finds it wherever it lives.
        # The neighbour rows are the OTHER entities: the shared thread is counted once
        # per neighbour, ranked by how many messages bind them, and the platforms list
        # rides along so the Viewer's merged-row rule has something to read.
        "cypher": (
            "MATCH (anchor) WHERE (anchor:Place OR anchor:Organization OR anchor:Product) "
            "AND toLower(anchor.display_name) CONTAINS $entity "
            "MATCH (anchor)<-[:MENTIONS]-(:Message)-[:IN]->(t:Thread) "
            "MATCH (t)<-[:IN]-(m:Message)-[:MENTIONS]->(other) "
            "WHERE (other:Place OR other:Organization OR other:Product) "
            "AND other <> anchor "
            "RETURN other.display_name AS entity, other.key AS key, "
            "       labels(other)[0] AS kind, count(DISTINCT m) AS shared, "
            "       count(DISTINCT t) AS threads, "
            "       coalesce(other.platforms, [other.platform]) AS platforms, "
            "       other.platform AS platform "
            "ORDER BY shared DESC, threads DESC LIMIT $limit"
        ),
    },
    {
        "id": "bridged_threads_h",
        "about": "chats where a named thing meets a topic",
        "slots": {"entity": "entity", "topic": "text"},
        # **The hop the indexes cannot do alone (SCRATCH §9).** Two lookups on their own share
        # nothing: vector/BM25 on `topic` finds messages about, say, a database company
        # *anywhere*; `CONTAINS` on `entity` finds messages naming, say, Detroit *anywhere*.
        # Neither returns a chat. The answer — "the conversation where both happened" — exists
        # only when a Thread is the junction, and only Cypher walks it:
        #
        #     Detroit-message -> Thread <- company-message
        #
        # Verified on the live store 2026-12-03 with plain Cypher: `Detroit` + `Monday.com`
        # share two threads (`Confluent` shares none). The topic leg is fused (words + meaning)
        # so "database company" reaches `Monday.com` by concept; the entity leg is a literal
        # name, because a place the user names is a node, not a vector.
        #
        # **Two `RETURN` shapes on purpose.** A Thread row (openable in the Viewer) and the
        # bridging Message rows (the evidence) both come back; `_cypher_sections` puts the
        # thread in `nodes` and the messages in `messages`. No special-casing — the flat shape
        # every producer returns carries both.
        #
        # **A real 0 is a finding.** "Did I mention Detroit in a chat that connects to
        # Confluent?" is a valid question whose honest answer is "no thread" — the template
        # returns nothing, and that is the result, not a failure.
        "cypher": (
            # 1. The topic leg — words + meaning, fused to a set of message keys. This is the
            #    same two-branch RRF every hybrid template uses, so the bridge inherits the
            #    fusion rather than trusting a pre-computed list.
            "CALL () { "
            "  MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR $topic LIMIT $window) "
            "  SCORE AS s WITH m ORDER BY s DESC WITH collect(m) AS ms "
            "  UNWIND range(0, size(ms)-1) AS i RETURN ms[i] AS m, 'words' AS leg, i + 1 AS rank "
            "  UNION ALL "
            "  MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $vec LIMIT $window) "
            "  SCORE AS s WHERE s >= $floor WITH m, s ORDER BY s DESC WITH collect(m) AS ms "
            "  UNWIND range(0, size(ms)-1) AS i RETURN ms[i] AS m, 'meaning' AS leg, i + 1 AS rank "
            "} "
            "WITH m, collect(leg) AS legs, min(rank) AS best_rank "
            "WHERE 'words' IN legs OR ('meaning' IN legs AND best_rank = 1) "
            "WITH DISTINCT m "
            "MATCH (m)-[:IN]->(t:Thread) "
            # 2. The named-thing leg — a literal name, no vector. Keep only messages whose
            #    thread ALSO contains a message naming the entity: the hop is Thread as junction.
            "MATCH (e) WHERE (e:Place OR e:Organization OR e:Product) "
            "AND toLower(e.display_name) CONTAINS $entity "
            "MATCH (e)<-[:MENTIONS]-(:Message)-[:IN]->(t) "
            "OPTIONAL MATCH (m)-[:MENTIONS]->(o) "
            "WHERE (o:Place OR o:Organization OR o:Product) "
            # 3. **Message rows only.** A row cannot be both a thread and a message (they
            #    would fight for `nodes` vs `messages` in `_cypher_sections`), so the answer is
            #    the bridging messages, each carrying its `thread_key` — which is what the Viewer
            #    opens. "Did I mention X in a chat…" is answered by "yes, these messages in
            #    thread Y", and the thread is one click from every row.
            "WITH t, m, collect(DISTINCT o.display_name) AS about "
            "RETURN m.key AS key, m.platform AS platform, m.ts_utc AS ts, "
            "       t.key AS thread_key, t.title AS thread_title, "
            "       m.sender_name AS sender, substring(m.body,0,200) AS body, about "
            "ORDER BY ts DESC LIMIT $limit"
        ),
    },
)
TEMPLATE_BY_ID = {t["id"]: t for t in TEMPLATES}
