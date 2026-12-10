# SEARCH.md — the graph model, and every way to query it

`README.md` says what this is. `ARCHITECTURE.md` says how it is built. **This file is the
reference for the data and the query surface**: the schema, the tools, the seven templates,
and the rules that make hybrid search trustworthy.

Every claim here was executed against `store/graph.rl` on relate-db 1.5.0.

---

## 1. Schema

### Nodes

| label | carries | notes |
|---|---|---|
| `Thread` | `key, title, platform, is_group` | one conversation. **Never merged.** |
| `Correspondent` | `key, display_name, platform, platforms` | the other party, identity-folded across platforms |
| `Message` | `key, body, ts_utc, platform, is_self, sender_name, chat_id, message_id` | one message |
| `Place` / `Organization` / `Product` | `key, display_name, platforms, platform, mention_count` | entities named in message bodies |
| `Attachment` | `key, filename_scrubbed, mime, size` | metadata only — bytes are never read |

- `ts_utc` is **ISO-8601 UTC text**, so dates compare directly (`m.ts_utc >= $from`). There is
  no `datetime()`.
- `platforms` is the **list**; `platform` is **one string** (first by date). Filter merged
  nodes on `platforms`, never `platform` — the string hides a node that spans platforms.
- `:Merged` is an additive label on a Correspondent/Place/Organization/Product seen on more
  than one platform. A Thread is never merged.
- **People are not entities.** There is no `Message-[:MENTIONS]->Correspondent`; reach a person
  via `Thread-[:WITH]->Correspondent`.

### Edges

```
(Message)-[:IN]->(Thread)
(Thread)-[:WITH]->(Correspondent)
(Message)-[:MENTIONS]->(Place | Organization | Product)
(Message)-[:HAS_ATTACHMENT]->(Attachment)
```

### Names, per node

There is no `name` property and no `:Person` label. Each node names itself differently:

| node | name property | match |
|---|---|---|
| Thread | `title` | `CONTAINS` / exact |
| Correspondent | `display_name` | `CONTAINS` |
| Place / Organization / Product | `display_name` | `CONTAINS` |
| Message | `body` | full-text / vector |

**`CONTAINS` is case-sensitive** — always `toLower(x) CONTAINS toLower($v)` for names.
**Never match by `key`.** Keys are canonicalised (`product:linked in` has a space), so a
guessed key returns 0 rows and raises nothing — indistinguishable from missing data.

---

## 2. The tool registry — one surface, three ways in

**18 tools**, defined once in `relate_comms/tools.py` and reached from the UI, the chat, and
MCP. Each carries an access level, and the surface enforces it. MCP exposes 16 of them under the
read key (the registry's read tools plus three surface-only helpers) and 23 under the write key.

| access | tools |
|---|---|
| read | `search_fulltext`, `search_vector`, `viewer_node`, `run_cypher`, `run_cypher_template`, `graph_slice`, `kb`, `embed_status`, `embed_query`, `job_list`, `job_status` |
| write | the above + `ingest`, `preview_ingest`, `verify_ingest`, `embed_messages`, `embed_profiles` |
| destructive | the above + `truncate_store`, `prune_spool`, `delete_spool`, `flush_embeddings` |

The chat exposes four of them: `kb`, `search_vector`, `search_fulltext`, `run_cypher_template`.
MCP exposes the read set under a **read key** and everything under a **write key**.

**Internal functions, not tools** (2026-12-07): `thread_arc`, `message_view` (the UI routes
call these; agents use `viewer_node`), `screen_body` (the embed gate), `types_present`,
`evidence_counts` (UI panels + the KB). `search_messages` (the legacy substring scan) was
deleted — `search_fulltext` ranks and finds nodes, it does not.

### `timings` — the UI-only breakdown (2026-12-08)

The five read tools (`search_fulltext`, `search_vector`, `run_cypher`, `run_cypher_template`,
`graph_slice`) also return a `timings` dict naming **the boundary the time was spent
crossing**. This is the one place a millisecond is attributed, so the vocabulary is closed:

| key | who did the work | shown by |
|---|---|---|
| `embed` | Ollama — the query vector, a different process on loopback | `search_vector`, hybrid templates |
| `vector` | Relate, the vector index search alone | `search_vector` |
| `bm25` | Relate, the full-text index search alone | `search_fulltext` |
| `cypher` | Relate, the rest of the statement | `run_cypher`, every template |
| `graph` | Relate, node + edge reads | `graph_slice` |
| `open` | opening the store file — **on every query, and it cannot be cached** | any of them |

**`open` happens on every query.** Relate loads the whole graph into RAM on `connect()` and has
no buffer pool, so the open scales with the store. On a graph of a few thousand nodes it is a
few hundred milliseconds, and most of that is vectors — a 768-float embedding is ~6 KB, so
embeds dominate both the file and the load.

**A connection cannot be reused across threads.** Relate's Python client is thread-affine
(DB-API `threadsafety = 1`); using a connection from another thread raises
`Relate connection used from a thread other than the one that opened it`. FastAPI serves sync
routes from a worker pool, so a process-wide cache is impossible, and a per-thread cache costs
one full graph copy per thread. Neither is worth it — the store is opened per call.

**The lever is store size, not caching.** `flush_embeddings` rewrites the file without vectors
and the open drops with it, at the cost of re-embedding.

**Never split finer than these.** "The vector leg took 4 ms and the RRF 1 ms" is not
something a cursor reports; a number invented there would be a lie in the exact place the
demo points. Everything inside one `_fetch` stays in one key.

**Stripped at the MCP and chat boundaries** (`tools._strip_timings`): the Activity feed
renders it, a model never sees it. A model paying context tokens for its own latency gains
nothing.

### The four searches, one result shape

Every producer returns the **same two-section shape** — this is settled and load-bearing:

```jsonc
{ "mode": "...", "query": "...", "limit": 20, "truncated": false,
  "sections": { "nodes": [ ... ], "messages": [ ... ] },
  "count": { "nodes": n, "messages": n } }
```

- **Nodes first, then messages**, ranked within each. A user who wants messages only scrolls.
- A **message-only** answer has an empty `nodes` list — no mode switch.
- Any row with a `thread_key`/`key` is **openable** in the Viewer; a message row carries the
  thread it belongs to, so a node and a message are the same click.

| tool | what it answers |
|---|---|
| `search_fulltext` | an exact word or phrase known to be in a body — BM25 |
| `search_vector` | meaning, when the words are unknown — nearest messages |
| `run_cypher_template` | a structural question — the model picks a **template**, never writes Cypher |
| `viewer_node` | open one `key` in the Viewer — a Thread (its messages), a Message (full body), or an entity. The one "show me that" tool; replaces `thread_arc`/`message_view` on the agent surface. |

`search_messages` (a substring scan) was **deleted 2026-12-07** — `search_fulltext` ranks and
finds nodes, it never did.

### Node-name precision

Name lookups (`_node_matches`, `_name_matches`) require a **whole word**: `car` no longer
matches `Caroline Savage` or `North Carolina`, while `Almeida` still matches
`Larry Almeida RN`. Exact hits sort first. When no whole-word match exists, a fragment fallback
runs so a half-typed name still finds something.

---

## 3. The seven templates

`run_cypher_template` offers these by id. Each is a pre-written, pre-tested statement; the
model fills the slots. **Slots:**

| slot | value | matched by |
|---|---|---|
| `topic` | words describing a subject — `car servicing`, `money` | BM25 + vector (gated) |
| `entity` | a named node — `Coke`, `Detroit`, `Deutsche Bank` | `CONTAINS` on `display_name` |
| `person` | the other party | `CONTAINS` on `display_name` |
| `from`, `to`, `since` | dates, `YYYY-MM-DD`; **optional** — empty means no bound | ISO compare |
| `min_platforms` | a count, ≥ 1 | integer |

| id | slots | answers |
|---|---|---|
| `who_topic_h` | `topic`, from?, to? | who talks about a subject |
| `entity_topic_h` | `topic`, person?, from?, to? | what brands/places come up about a subject |
| `messages_topic_h` | `topic` | the messages about a subject |
| `merged_people` | `min_platforms` | people reachable on several platforms |
| `entity_alongside` | `person_a`, `person_b` | an entity two people both mention |
| `silent_people` | `topic`, `since` | people who stopped discussing a subject |
| `bridged_threads_h` | `entity`, `topic` | chats where a named thing meets a topic, via the thread |

**Ids are description-first** (`who talks about a topic: who_topic_h(...)`); the parser takes
the id after the last colon. The six plain shapes come from 13 real human questions that
collapse to five shapes; `bridged_threads_h` is the two-hop proof below.

### `bridged_threads_h` — the hop no single index can do

Two lookups alone share nothing: vector/BM25 on `topic` finds messages about a company
*anywhere*; `CONTAINS` on `entity` finds messages naming Detroit *anywhere*. The answer — "the
conversation where both happened" — exists only when a **Thread is the junction**, and only
Cypher walks it:

```
Detroit-message → Thread ← company-message
```

Returns message rows, each carrying its `thread_key` (the Viewer opens the chat from any row).

---

## 4. The vector relevance gate — why hybrid search is trustworthy

**The rule: no absolute score floor. A vector hit drives a hop only if it is the vector leg's
top-1 or is also word-matched (corroboration).**

A vector `SEARCH` always fills its `LIMIT` and returns a score with no relevance floor. The
The obvious gate — `WHERE score >= 0.75` — **does not work**: the embedder packs scores
into a narrow band, so real and noise overlap and no cutoff separates them (measured; a noise
topic outscored a real one). Retired `VECTOR_FLOOR` to `0.0`; the union templates
(`who_topic_h`, `entity_topic_h`, `silent_people`, `bridged_threads_h`) keep a message only if:

```
WHERE 'words' IN legs OR ('meaning' IN legs AND best_rank = 1)
```

`messages_topic_h` keeps true RRF (`sum(1.0/(60+rank))`), which already down-weights a weak
vector-only row. `floor` remains an **explicit abstain hook** (default `0.0` = off).

**Consequence:** a word-matched topic is reliable; a semantic-only topic (the words are absent
from the messages) returns few hits and one is weak evidence — the tool tells the model so.

**Model + prefixes:** `nomic-embed-text` (768d), with the model's own task prefixes
(`search_document: ` / `search_query: `) applied in `tools._doc_text`/`_query_text` — one
literal each (`tools.EMBED_DOC_PREFIX` / `EMBED_QUERY_PREFIX`), so a writer and a reader cannot
drift. Changing a prefix means a re-embed: old vectors become incomparable.

> **Why, and the measurements:** the full investigation — the model decision, the task
> prefixes, the non-GPU settings, the agent test questions and the band numbers — lives in
> [`more_docs/EmbedQueryResearch.md`](more_docs/EmbedQueryResearch.md). Re-measure with
> `tools/embed_bands.py`; re-embed with `scripts/reembed.py`. This section is the *rule*; that
> file is the *evidence*.

---

## 5. What only a graph database does here

The pitch, in combinations. Each row is one statement over two indexes, graph edges, and (for
the last) an aggregate — something a vector store alone or a relational table cannot answer:

| combination | example question |
|---|---|
| words + hop | "who did I talk to about the invoice?" |
| meaning + hop | "who did I talk to about *money*?" (word not in the text) |
| both + relevance gate | "what brands come up about cars" |
| hop + aggregate | "who do I reach on more than one platform?" |
| **two hops, thread as junction** | "did I mention Detroit in a chat that also covers a contract review?" |
| two windows (drift) | "who did I talk to about money and then stop?" |

The demo statement — words, meaning, and a graph hop fused in one call — is
`python -m tools.hybrid_demo`.

---

## 6. Raw Cypher — the brief a capable agent must be given

**First, which tool.** Two very different animals sit behind vector search:

- **`run_cypher_template(template, slots)`** — the agent fills **slots** (`topic`, `person`,
  `from`…), never Cypher, and **never produces a vector**. The runner embeds the `topic`
  itself and binds `$vec` internally, applies the relevance gate, and returns the settled two-
  section shape. The agent does **not** call `embed_query` for a template — the whole point of
  the template is that the vector leg is invisible.
- **`run_cypher(cypher, params)`** — hand-written Cypher. **This is the only place the agent
  must produce a vector itself**, and it must do so with `embed_query`. Everything below
  applies only to this second case.

The MCP and `-auto-` chat surfaces may offer `run_cypher`. A model that writes Cypher against
this schema without the rules below invents labels and returns zeros.

**The two `SEARCH` forms** (`LIMIT` is the *window*, not the answer size):

```cypher
MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR 'text' LIMIT 50) SCORE AS s
MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $vector LIMIT 50) SCORE AS s
```

Indexes: `msg_body` (full-text) and `msg_emb` (vector) on Message; `corr_profile_emb`,
`thread_profile_emb`, `place_profile_emb`, `org_profile_emb`, `product_profile_emb` on nodes.
**Vector search takes a pre-embedded `$vector` parameter — there is no `embed()` in Cypher.**
*(Hand-written `run_cypher` only; a template embeds its `topic` for you — see above.)*
Produce it with the **`embed_query` tool** (words in, the vector out); bind the returned `vector`
list as `$vec`. A bare list that is not a real embedding returns an empty result with **no
error** — use `embed_query`, never hand-built numbers.

**Rules that are silent when broken:**

1. One `SEARCH` per `MATCH`; two searches means two `CALL () { … UNION ALL … }` branches.
2. `LIMIT` inside `SEARCH` is the window and is **mandatory on both kinds** — `SEARCH m IN
   (FULLTEXT INDEX msg_body FOR 'text' LIMIT 50)`. Omit it and the statement is a parse
   error (`expected LIMIT, got ")"`); the fulltext form is not exempt. You still need a
   final `LIMIT` for the answer size.
3. `SCORE AS x`, or `score` is undefined.
4. Fuse on **rank**, never on score: `sum(1.0 / (60 + rank))`. BM25 and cosine are not
   comparable; a rank is. Summing scores returns a plausible ranking with no error.
5. **`rank` does not exist — build it**: `WITH collect(key) AS ks UNWIND range(0, size(ks)-1)
   AS i RETURN ks[i] AS key, i+1 AS rank`.
6. `WHERE` goes **after** `SEARCH`, never inside it; it also filters the window, so raise the
   window when you filter. (Verified 2026-12-07: a bare `WHERE m.body CONTAINS 'x'` after a
   vector `SEARCH` is a plain post-filter — it returns rows, it does **not** raise.)
   A predicate **inside** a vector `SEARCH` is narrower still: it is only legal for a property
   the index declared in `WITH [...]`, and it must be an exact or range comparison
   (`= 1`, `>= 1`, `> 1 AND < 100`) — **not** `CONTAINS`. Anything else raises
   `InvalidSearchFilterPredicate` (`A vector search filter must consist of one or more
   predicates joined by AND …`). A `WHERE` inside a *fulltext* search is not allowed at all
   (`InvalidUseOfCommand`).
7. Return the leg that found each row (`collect(leg)`) — the only evidence fusion did anything.
8. No Thread→Entity edge. Go `Message-[:IN]->Thread` and `Message-[:MENTIONS]->Entity`. Reach
   people via `Thread-[:WITH]->Correspondent`.
9. Aggregate over **one** `CALL () { A UNION ALL B }` block; a bare `count(*)` on two sibling
   blocks fails with a misleading "UNION requires same columns".
10. `Attachment` carries `key` and `filename_scrubbed` only — search `body` for an invoice.
11. **Fulltext has no stemming and splits on words, and terms are OR'd.** `clothing` does not
    match `clothes` (verified: both return 0 on this store). `europe travel trip` is three
    independent word-matches, not a phrase — so it returns a row for **any** one of them
    (`trip` hit on 2026-12-05), not only when all three appear. A zero-row BM25 leg is normal
    for a vocabulary the corpus does not use — that is what the vector leg is for.
12. **A fused query hides an empty fulltext leg.** Only a fulltext `SEARCH` can return 0 rows
    with a `note`; the vector branch always fills its `LIMIT`, so in a `UNION ALL` the empty
    branch simply disappears and the result looks like a normal vector-only answer. Decide
    relevance from the scores, never from `count`.
13. **Declare the vector dimension.** `vector(emb, N, FLOAT32)` stores a *typed* vector and
    fails the whole statement on a length mismatch, which is what you want. A plain list of
    the wrong length stores happily and every search then skips it silently. A query vector
    of the wrong length raises `VectorIndexDimensionalityMismatch`.

**The canonical hybrid skeleton:**

```cypher
CALL () {
  MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR $topic LIMIT $window)
  SCORE AS s WITH m ORDER BY s DESC WITH collect(m) AS ms
  UNWIND range(0, size(ms)-1) AS i RETURN ms[i] AS m, 'words' AS leg, i+1 AS rank
  UNION ALL
  MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $vec LIMIT $window)
  SCORE AS s WHERE s >= $floor WITH m ORDER BY s DESC WITH collect(m) AS ms
  UNWIND range(0, size(ms)-1) AS i RETURN ms[i] AS m, 'meaning' AS leg, i+1 AS rank
}
WITH m, sum(1.0 / (60 + rank)) AS rrf, collect(leg) AS legs
ORDER BY rrf DESC, m.key LIMIT $limit
RETURN m.key AS key, m.body AS body, legs, rrf
```

---

## 7. Verification status

**All claims in §6 were exercised through the MCP read set against `store/graph.rl`.** The
outcomes — what held, what was overstated, and the `VECTOR_FLOOR` retirement — are recorded with
the measurements in [`more_docs/EmbedQueryResearch.md`](more_docs/EmbedQueryResearch.md) §8/§9.
The two rules worth remembering here because they bite silently:

- A fulltext `SEARCH` **requires** `LIMIT` inside its parens; without it the statement is a parse
  error (rule 2).
- A bare `WHERE m.body CONTAINS 'x'` **after** a vector `SEARCH` is a plain post-filter (returns
  rows); a predicate **inside** `SEARCH` is narrower and must be a range/equality (rule 6).

**Open, tracked in the research doc:** a semantic-only topic returns weak evidence — the real
fix is a cross-encoder reranker, not a threshold.
