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

**22 tools**, defined once in `relate_comms/tools.py` and reached from the UI, the chat, and
MCP. Each carries an access level, and the surface enforces it.

| access | tools |
|---|---|
| read | `search_fulltext`, `search_vector`, `search_messages`, `run_cypher`, `run_cypher_template`, `thread_arc`, `message_view`, `graph_slice`, `types_present`, `evidence_counts`, `kb`, `embed_status`, `screen_body`, `job_list`, `job_status` |
| write | the above + `ingest`, `preview_ingest`, `verify_ingest`, `embed_messages`, `embed_profiles` |
| destructive | the above + `truncate_store`, `prune_spool`, `delete_spool`, `flush_embeddings` |

The chat exposes four of them: `kb`, `search_vector`, `search_fulltext`, `run_cypher_template`.
MCP exposes the read set under a **read key** and everything under a **write key**.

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
| `search_messages` | a raw substring scan (agent/MCP helper, newest first) |
| `run_cypher_template` | a structural question — the model picks a **template**, never writes Cypher |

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

**A vector `SEARCH` always fills its `LIMIT` and returns a score with no relevance floor.**
Without a gate, a nonsense topic still yields ten "nearest" messages and every hybrid expands
junk seeds. Neo4j's own hybrid guidance is the same shape: *gated vector seeds → Cypher
traversal* — `queryNodes` without `WHERE score >= floor` "expand[s] subgraphs from irrelevant
seed nodes."

**`VECTOR_FLOOR = 0.75`**, tuned on this store. Top-1 score per topic, measured 2026-12-03:

| set | range |
|---|---|
| real topics | 0.7487 – 0.9097 (`invoice payment` 0.835, `baseball` 0.910) |
| noise topics | 0.6980 – 0.7545 (`medieval castles` 0.698, `xyzzy` 0.755) |

0.75 keeps 10/10 real and drops 8/10 noise. The gate applies to the **vector** branch only — a
BM25 score is not comparable to a cosine. **Corpus-tuned, not universal**: a different embedder
needs its own measurement.

Verified: `who_topic_h("sourdough baking")` returned 10 junk rows before the gate and **0**
after; `bridged_threads_h(Detroit, "contract review")` bridges two real threads.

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

**Rules that are silent when broken:**

1. One `SEARCH` per `MATCH`; two searches means two `CALL () { … UNION ALL … }` branches.
2. `LIMIT` inside `SEARCH` is the window — you still need a final `LIMIT`.
3. `SCORE AS x`, or `score` is undefined.
4. Fuse on **rank**, never on score: `sum(1.0 / (60 + rank))`. BM25 and cosine are not
   comparable; a rank is. Summing scores returns a plausible ranking with no error.
5. **`rank` does not exist — build it**: `WITH collect(key) AS ks UNWIND range(0, size(ks)-1)
   AS i RETURN ks[i] AS key, i+1 AS rank`.
6. `WHERE` goes **after** `SEARCH`, never inside it; it also filters the window, so raise the
   window when you filter.
7. Return the leg that found each row (`collect(leg)`) — the only evidence fusion did anything.
8. No Thread→Entity edge. Go `Message-[:IN]->Thread` and `Message-[:MENTIONS]->Entity`. Reach
   people via `Thread-[:WITH]->Correspondent`.
9. Aggregate over **one** `CALL () { A UNION ALL B }` block; a bare `count(*)` on two sibling
   blocks fails with a misleading "UNION requires same columns".
10. `Attachment` carries `key` and `filename_scrubbed` only — search `body` for an invoice.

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
