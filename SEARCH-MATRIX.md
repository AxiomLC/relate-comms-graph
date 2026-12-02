# SEARCH-MATRIX — vocabulary, schema, tools, templates, and the search combinations Relate allows here

**Every “ran?” below was executed against `store/graph.rl` on relate-db 1.5.0.** Nothing here is
copied from the docs; the docs' examples use a different graph.

---

## 0. Vocabulary

| term | meaning | where it lives |
|---|---|---|
| **single-mention** | mentioned once, on one platform | `mention_count = 1` |
| **multi-mention** | mentioned 2+ times, still on **one** platform | `mention_count > 1`, `size(platforms) = 1` |
| **multi-platform** | mentioned on **2+ platforms** → **is a merged node** | `size(platforms) > 1` |
| **merged node** | a Correspondent or Entity that is multi-platform | `:Merged` label + `platforms` list |
| **Thread** | one conversation, one platform — **never merged** | not mention-bearing |

Nested: **merged node ⊂ multi-mention ⊃ single-mention.** A merged node is a multi-mention that
went cross-platform.

---

## 1. Schema

### Why the name property differs per node — answering the question

**A node's "name" is whatever the thing is called, and those are genuinely different things.**

| label | name property | why *this* property |
|---|---|---|
| **Message** | `body` | a message has no name — its text **is** its content |
| **Thread** | `title` | a conversation's name is composed, not given: `Eric McLaughlin; 09-01-2026->` — a counterparty **plus a date range**. That is not a person's name, so reusing `display_name` would lie about what it holds. `writer.py` builds it: a group's stated name wins, else the counterparty, else the id |
| **Correspondent** | `display_name` | the spelling the person uses, **from the earliest platform's export** so the label does not depend on ingest order |
| **Place / Organization / Product** | `display_name` | same field, same reason — the entity's written form |

The two schemas that matter:

- **`key`** — the identity. Stable, `canon`-generated, *not* human-readable:
  `person:callum martinez`, `product:linked in`, `telegram:9004711236`.
- **`display_name` / `title`** — the label. Human-readable, whatever the source wrote.

**They are not derivable from each other.** `ABC Corp` ↔ `organization:abc` share no substring;
`linked in` has a space; `person:bernard williams (441)` has brackets. This is why a template slot
refuses a key and the resolver quotes the real name back.

| label | name property | key shape | merged possible | node embed |
|---|---|---|---|---|
| **Message** | `body` | `platform:chatid:msgid` | n/a | ✅ `emb` |
| **Thread** | `title` | `platform:chatid` | ❌ never | ✅ `emb_profile` |
| **Correspondent** | `display_name` | `person:<name>` | ✅ | ✅ `emb_profile` |
| **Place** | `display_name` | `place:<name>` | ✅ | ✅ `emb_profile` |
| **Organization** | `display_name` | `organization:<name>` | ✅ | ✅ `emb_profile` |
| **Product** | `display_name` | `product:<name>` | ✅ | ✅ `emb_profile` |
| **Attachment** | `filename` | `attachment:<…>` | n/a | ❌ |

**There is no `Person` label.** The other party is `:Correspondent`.
**There is no `name` property anywhere.** That is the single most common Cypher mistake here.

### Edges

| edge | direction | says |
|---|---|---|
| `IN` | `(Message)-[:IN]->(Thread)` | which conversation |
| `WITH` | `(Thread)-[:WITH]->(Correspondent)` | **note the direction** — Thread → Correspondent |
| `MENTIONS` | `(Message)-[:MENTIONS]->(Entity)` | what the message is about |
| `HAS_ATTACHMENT` | `(Message)-[:HAS_ATTACHMENT]->(Attachment)` | files |

**No Thread→Entity edge.** To go from a conversation to its subjects you pass through `Message`.

---

## 2. The nodes in this store, by mention class

| label | total | single-mention | multi-mention | multi-platform (= merged) |
|---|---:|---:|---:|---:|
| **Correspondent** | 168 | — | — | **17** |
| **Product** | 116 | 58 | 50 | **9** |
| **Organization** | 109 | 69 | 30 | **14** |
| **Place** | 96 | 67 | 24 | **8** |
| **Thread** | 191 | *never merged* | | |
| **Message** | 2,372 | *the mentions themselves* | | |

**680 nodes carry a node embed.** **1,571 messages carry a message embed** (801 screened out as
greetings).

---

## 3. Tools, by access

**22 tools.** MCP exposes a subset behind two keys.

| access | tools |
|---|---|
| **READ** | `graph_slice` `thread_arc` `search_messages` `search_fulltext` `search_vector` `embed_status` `screen_body` `message_view` `types_present` `evidence_counts` `kb` `run_cypher` `run_cypher_template` `preview_ingest` `verify_ingest` |
| **WRITE** | `embed_messages` `embed_profiles` `ingest` |
| **DESTRUCTIVE** | `flush_embeddings` `truncate_store` `prune_spool` `delete_spool` |

| key | exposes | can it write? |
|---|---|---|
| `read_key` | 18 tools | ❌ `run_cypher` refuses a write before it reaches the engine |
| `write_key` | 25 tools | ✅ effectively god mode on the graph |

---

## 4. The 20 templates — with what each returns

`run_cypher_template` returns `{rows: [...], count: n, template: id, slots: {...}}`.
**`rows` is always a list of flat dicts**, one per result row. The columns below are the exact keys
in that dict.

| id | slots | what it answers | returns (row keys) |
|---|---|---|---|
| `find_person` | person | person by name | `name, key, platforms` |
| `find_entity` | entity | entity by name | `name, kind, key, platforms, mentions` |
| `threads_with_person` | person | conversations with a person | `key, title, platform, messages, last` |
| `messages_with_person` | person | recent messages with a person | `key, platform, ts, mine, sender, body` |
| `messages_between` | person, from, to | messages with a person, dated | `key, ts, mine, sender, body` |
| `thread_detail` | thread | messages in one conversation | `key, ts, mine, sender, body` |
| `thread_entities` | thread | subjects in one conversation | `entity, kind, mentions` |
| `person_entities` | person | subjects a person talks about | `entity, kind, mentions` |
| `unanswered_threads` | — | conversations awaiting my reply | `key, title, last, awaiting` |
| `entity_mentions` | entity | messages mentioning an entity | `key, platform, ts, entity, body` |
| `entities_alongside` | entity | entities mentioned beside one | `alongside, kind, times` |
| `bridge_entities` | platform_a, platform_b | entities on two given platforms | `entity, kind, on_first, on_second` |
| `hybrid_messages` | query | messages, words **+** meaning | `key, platform, ts, thread_key, thread, sender, body, vector_rank, fulltext_rank` |
| **`hybrid_entities`** | query | entities, words **+** meaning | `name, kind, platforms, mentions, legs` |
| **`hybrid_with_subject`** | query | messages fused **+** subject each names | `key, platform, ts, thread_key, thread, sender, body, subjects, legs` |
| **`merged_nodes_near_entity`** | name | merged nodes sharing a subject | `merged, kind, platforms, shared` |
| `search_body` | words | messages containing exact words | `key, platform, ts, sender, body` |
| `attachment_threads` | — | conversations with attachments | `key, title, files` |

**`legs` matters.** On the three fused templates it lists which search lists found the row —
`['meaning','words']` is the strong case, `['meaning']` means only the vector leg saw it.

**Status of the hybrid templates: driven by `qwen3.5:4b`, 5 of 6 trials usable.**

| template | called | slot filled | rows | usable |
|---|---:|---:|---:|---:|
| `hybrid_entities` | 2/2 | 2/2 | 2/2 | **2/2** |
| `hybrid_messages` | 1/1 | 1/1 | 1/1 | **1/1** |
| `hybrid_with_subject` | 2/2 | 2/2 | 2/2 | **2/2** |
| `merged_nodes_near_entity` | 1/1 | 0/1 | 0/1 | 0/1 |
| `merged_correspondents` | person | people reached on 2+ platforms | `person, key, platforms, platform_count, threads, messages, last` |
| **`drifted_contacts`** | query, since | people I no longer discuss a topic with | `person, key, platforms, older, last, best_legs` |

Measured 2026-12-02 with `python -m tools.llm_template_bench`. Getting there needed **flat
arguments** — the model could not emit `{"template":…, "params":{…}}` but sends
`{"query": "vehicles"}` reliably. `merged_nodes_near_entity` is the one hold-out: the model calls
it and leaves `name` empty, likely because "which merged nodes show up near Coke?" reads as a
question about the state of the graph rather than a lookup.

---

| # | question | key line | returns per row |
|---|---|---|---|
| R1 | merged nodes, most messages | `WHERE size(platforms)>1 MATCH (m)-[:MENTIONS]->(e) … ORDER BY count(m) DESC` | `name, kind, platforms_n, messages` |
| R2 | …newest activity first | same, `ORDER BY max(m.ts_utc) DESC` | `+ last` |
| R3 | …longest silence first | same, `ORDER BY min(m.ts_utc) ASC` | `name, last` |
| R4 | Thread on P1 ↔ merged node ↔ Thread on P2 | `MATCH (t:Thread {platform:$p1})<-[:IN]-(m)-[:MENTIONS]->(e)<-[:MENTIONS]-(m2)-[:IN]->(t2:Thread {platform:$p2})` | `t1, via, t2` |
| R5 | multi-mention **non-merged** subjects | `WHERE size(platforms)=1 AND mention_count>1` | `name, kind, messages` |
| R6 | top subject in a date range | `WHERE m.ts_utc>=$a AND m.ts_utc<$b` | `name, kind, messages` |
| R7 | **complex** — subject → its Crr → their Threads | see below | `subject, person, threads, messages` |
| R8 | one statement, both indexes, two labels | 3× `CALL (){}` + `sum(1.0/(60+rank))` | `name, kind, legs` |
| R9 | fuzzy subject name | `FOR 'Gol*~1'` on `name_ft_product` | `name, score` |
| R10 | filter **after** the search, not inside | `SEARCH … SCORE AS s WHERE m.platform='email'` | `key, score` |
## 5. Where vector search is genuinely required
| # | question | why vector is the only way |
|---|---|---|
| V1 | “what do I talk about with my mechanic?” | no message says “mechanic”; the meaning links `serviced`, `fixed`, `garage` |
| V2 | “which merged nodes are about the same thing?” | similarity between two embeddings has no keyword form |
| V3 | “find the conversation where someone was annoyed about a delay” | sentiment/intent is never a literal word |
| V4 | “what products do I mention but never by name?” | by definition, no term to match |
| V5 | “which of my correspondents are similar?” | compares two node vectors to each other |
| V6 | “messages like this one” (V1 of a returned message) | seeding a search from a vector, not a string |
**Where vector is NOT needed, and using it adds noise:** counts (`how many`), dates (`when`),
| your question | shape | template? |
|---|---|---|
| (a) merged nodes by message count / newest / silence | R1–R3 | `merged_nodes_by_volume` |
| (b) Thread on P1 ↔ merged node ↔ Thread on P2 | R4 | `threads_linked_across_platforms` |
| (c) top multi-mention non-merged subjects | R5 | `single_platform_subjects` |
| (d) top subject in a date range → its Crr → their Threads | R7 | `subject_discussants` |
| vector-required ones | V1–V6 | `hybrid_*` (partly built) |
| R# | needs a search at all? | what it really needs |
|---|---|---|
| R1 merged by message count | ❌ | `count()` + `ORDER BY` |
| R2 merged by newest | ❌ | `max(ts_utc)` |
| R3 merged by silence | ❌ | `min(ts_utc)` |
| R4 thread P1 ↔ merged ↔ P2 | ❌ | **graph hop** — the hop is the point |
| R5 non-merged multi-mention | ❌ | `count()` |
| R6 top subject in a date range | ❌ | date filter |
| R7 subject → Crr → threads | ❌ | joins |
| R8 three lists fused | ✅ | BM25 + vector |
| R9 fuzzy name | ✅ | BM25 `~1` |
| R10 filter after search | ✅ | BM25 |
| question | probe | top hit | verdict |
|---|---|---|---|
| H1 *money* — platform most discussed | `"money and payments"` | `did the payment go through?` (0.824) | ✅ **works** — no message says "money" |
| H4 *furniture* with longest silence | `"household furnishings"` | `the Ikea Kallax is at my parents' place.` (0.753) | ✅ **works** |
| H6 *annoyed about a delay* | `"someone annoyed about a delay"` | `been flat out with t…` (0.777) | ✅ **works** — sentiment has no word |
| H7 *similar correspondents* | `"car mechanic"` | 3 people at 0.65 (`Charles Zimmerman`, `Shawn Higgins`, `Stephen Hunter`) | ⚠️ **ranks, but flat** — 0.652 vs 0.651 is not a distinction |
| H8 *bought but never named* | `"things I bought but never named"` | three **identical** rows at 0.734 | ❌ **fails** — nothing to cling to; needs the `MENTIONS` hop instead |
| H9 *messages like this one* | seeded from a vector, not a string | untested | ⚠️ plausible, unmeasured |
| question | verdict |
|---|---|
| H2 threads by how many merged nodes they touch | ✅ 10 merged entities in one thread |
| H5 subject across most platforms | ✅ `ABC` on **6 platforms** |
| H10 entity linking two platform worlds | ✅ `ABC` bridges 570 message pairs — but `collect()` duplicates the platform list, so it needs `DISTINCT` |

---

## 6. The combinations only Relate can do — **the target for every template we build**

**This table is the spec.** The app exists to show what a single in-process graph with both
indexes can do; every new `cypher_template` should be an instance of one of these eight rows, and
a question that fits none of them is probably a `count()` dressed up as a search (§8).

B = BM25 · V = vector · H = hop · A = aggregate.

| # | combo | the question it uniquely answers | why nothing else does it |
|---|---|---|---|
| 1 | **V+H** | *“which people are connected by something I only said in passing?”* | a vector DB returns text with no edges; a graph DB cannot fuzz the text |
| 2 | **B+H** | *“who first mentioned X, and who was in that conversation?”* | needs a literal match **and** traversal in one pass |
| 3 | **B+V+H** | *“find the conversation where we were annoyed about a delay, and who else was there”* | words + meaning + edges |
| 4 | **V+A** | *“which contact do I talk to about money the most?”* | relevance and **volume** are different questions; one pass |
| 5 | **V+H+A** | *“which merged node best explains two people knowing each other?”* | the bridge question — needs both sides’ context |
| 6 | **B+V+H+A** | *“who did I used to talk to about work, and now don’t?”* | two time windows + meaning + hops + counts |
| 7 | **V+H(silence)** | *“what went quiet after I mentioned X?”* | the gap is a graph fact; the topic is meaning |
| 8 | **V × labels** | *“is this a product, a company or a place?”* | three indexes fused by score in one statement |

### Which of the eight are reachable today

| # | combo | template | status |
|---|---|---|---|
| 1 | V+H | — | **to build** |
| 2 | B+H | `entity_mentions`, `hybrid_with_subject` | ✅ |
| 3 | B+V+H | `hybrid_with_subject` | ✅ |
| 4 | V+A | `hybrid_entities` (ranks, does not count) | ⚠️ partial — needs a volume column |
| 5 | V+H+A | — | **to build** |
| 6 | B+V+H+A | — | **to build** |
| 7 | V+H(silence) | — | **to build** |
| 8 | V × labels | `hybrid_entities` (3 labels, one list) | ✅ |

Three of eight exist. **The gap is rows 1, 5, 6, 7** — and 6 is the one that wins a demo.

### #6 written out — the shape worth building first

```
MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $vec LIMIT 50) SCORE AS score
MATCH (m)-[:IN]->(t:Thread)-[:WITH]->(c:Correspondent)
WITH c,
     count(CASE WHEN m.ts_utc >= $recent THEN 1 END) AS recent,
     count(CASE WHEN m.ts_utc <  $recent THEN 1 END) AS older
WHERE older > $floor AND recent = 0
RETURN c.display_name AS person, older, recent
ORDER BY older DESC
```

**“Who did I used to talk to about work and now don’t.”** There is no word for it, no edge for it,
and no count that finds it. Meaning picks the messages, the hop finds the people, and two counts
compare two windows — all in one statement.

### Nicknames — landed 2026-12-02

`canon.NICKNAMES` has carried `larry → lawrence` (and ~90 more) since ingest existed, but
`query.py` never imported it: it folded names **into keys at write time** and was never consulted
**at query time**. A user typing `Larry` found nothing.

`query._by_nickname` now expands a person slot in both directions before the fuzzy pass:

| typed | store holds | result |
|---|---|---|
| `Larry` | `Lawrence Gibbs` | ✅ bound `lawrence gibbs`, 1 row |
| `Robert` | `Bob Marley` | ✅ bound `bob marley`, 1 row |
| `Larry` | nothing similar | falls through to `~1`, then a refusal |

**Nicknames first, typos second** — a nickname is a known mapping, a typo is a guess.

---

## 7. Raw Cypher — the brief any agent must be given

`run_cypher` is the escape hatch for MCP and for a capable model. The template cannot be wrong;
**raw Cypher can**, and the failure is silent (0 rows, no error). This section is the text to put
in front of any agent before it writes hybrid Cypher here.

### The 12 rules

1. **One `SEARCH` per `MATCH`.** Two searches means two `CALL () {}` branches.
2. **`LIMIT` is mandatory** inside `SEARCH`, and it is the *window*, not the answer size.
3. **`SCORE AS x`** — without it `score` is undefined.
4. **Reciprocal rank, not the score.** Fuse with `sum(1.0 / (60 + rank))`. BM25 and cosine scores
   are not comparable; a rank is.
5. **Number each list explicitly**: `WITH collect(m) AS ms UNWIND range(0, size(ms)-1) AS i`.
   `row_number()` does not exist here.
6. **`CALL () { … UNION ALL … }`** for independent lists; `CALL { WITH m … }` only inside one scope.
7. **A branch may name a different label.** This is how messages and Products end up in one
   ranked list — the thing no other stack does.
8. **`WHERE` goes after `SEARCH`, never inside it** for full-text. A vector `SEARCH … WHERE` needs
   `WITH [prop]` on the index; ours have no `WITH`, so it fails.
9. **Names are `display_name`; a Thread's is `title`.** Never `name`. Never match a key you guessed.
10. **`platforms` is the list; `platform` is one string.** Filter merged nodes on `platforms`.
11. **No Thread→Entity edge.** Go `Message → IN → Thread` and `Message → MENTIONS → Entity`.
12. **`count: 0` is a success and usually a mistake.** Read the `note` field before concluding.

### The canonical hybrid skeleton

```cypher
CALL () {
  MATCH (m:Message)
  SEARCH m IN (FULLTEXT INDEX msg_body FOR $q LIMIT $k) SCORE AS s
  WITH m ORDER BY s DESC, m.key
  WITH collect(m) AS ms UNWIND range(0, size(ms)-1) AS i
  RETURN ms[i] AS n, 'words' AS leg, i + 1 AS rank
  UNION ALL
  MATCH (m:Message)
  SEARCH m IN (VECTOR INDEX msg_emb FOR $vec LIMIT $k) SCORE AS s
  WITH m ORDER BY s DESC, m.key
  WITH collect(m) AS ms UNWIND range(0, size(ms)-1) AS i
  RETURN ms[i] AS n, 'meaning' AS leg, i + 1 AS rank
}
WITH n, sum(1.0 / (60 + rank)) AS rrf, collect(leg) AS legs
ORDER BY rrf DESC, n.key LIMIT $limit
MATCH (n)-[:IN]->(t:Thread)
RETURN n.key, t.title, legs, rrf
```

**Return `legs`.** It is the only evidence that fusion did anything: `['words','meaning']` means
both lists found it, and a single leg means one list missed.

### The demo statement — three searches, one call

```cypher
CALL () { MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR $q LIMIT 8) SCORE AS s
          WITH m ORDER BY s DESC WITH collect(m) AS xs UNWIND range(0,size(xs)-1) AS i
          RETURN 'Message' AS kind, xs[i].key AS key, coalesce(xs[i].body,'') AS label, i+1 AS rank, 'bm25' AS leg
  UNION ALL MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $vec LIMIT 8) SCORE AS s
          WITH m ORDER BY s DESC WITH collect(m) AS xs UNWIND range(0,size(xs)-1) AS i
          RETURN 'Message' AS kind, xs[i].key AS key, coalesce(xs[i].body,'') AS label, i+1 AS rank, 'vector' AS leg
  UNION ALL MATCH (p:Product) SEARCH p IN (VECTOR INDEX product_profile_emb FOR $vec LIMIT 8) SCORE AS s
          WITH p ORDER BY s DESC WITH collect(p) AS xs UNWIND range(0,size(xs)-1) AS i
          RETURN 'Product' AS kind, xs[i].key AS key, xs[i].display_name AS label, i+1 AS rank, 'node' AS leg }
WITH key, kind, label, collect(leg) AS legs, sum(1.0/(60+rank)) AS rrf
RETURN kind, label, legs, round(rrf,4) AS rrf ORDER BY rrf DESC LIMIT 10
```

**This returns messages *and* Products in one ranked list.** Verified on this store: a `Product`
row (`Tesla Model 3`) appears beside message rows, each carrying the `legs` that found it.

### What the agent must be told, in one paragraph

> You have a graph of the user's messages. Two indexes exist: `msg_body` (full-text) and
> `msg_emb` (vector) on `Message`, plus per-label node indexes (`corr_profile_emb`,
> `thread_profile_emb`, `place_profile_emb`, `org_profile_emb`, `product_profile_emb`). You may
> fuse **any number** of ranked lists in one statement with `CALL () { … UNION ALL … }` and
> `sum(1.0/(60+rank))`, including lists over **different labels**. Always return which list found
> each row. Entities use `display_name`, not `name`. A merged node is `size(platforms) > 1`.
> If a query returns 0 rows, it is usually a mistake, not missing data — read the `note`.