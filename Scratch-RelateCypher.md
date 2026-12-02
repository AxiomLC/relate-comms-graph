# Scratch — Relate upgrade, hybrid search, template streamline

Working notes. Decisions already taken are marked **DECIDED**; the rest is evidence.
Opened 2026-12-02 from a chat turn (07:24) where a pinned template turn (`run_query`, now
`run_cypher_template`) could not answer
"which merged nodes near Eric McLaughlin" and the 4B model leaked its reasoning into the reply.

---

## DECIDED — what this repo is doing next

1. **Upgrade the engine to `relate-db>=1.5,<2`** (we ship 1.0.1). Step 1 is done and clean — §4.
2. **Pin `mcp<2`** in the same edit: mcp 2.x renamed `FastMCP` → `MCPServer`, and our MCP
   server fails to import on it. Unrelated to the engine, but it breaks a fresh install.
3. **Embed more than messages** — Correspondents and Threads first, as a new property beside the
   existing one. §2.
4. **Streamline the Cypher tools**: one resolver for name/title/key, one `hybrid_messages`
   template, no rename of keys or titles. §3.
5. **Then** comment, `gh push`, and run the edits above.

Deferred, not dropped: entity-profile embeddings (L3), the extraction noise fixes (owned by
another thread), and anything depending on `COMBINE … USING WRRF` (absent in 1.5.0).

---

## 1. What the engine can do vs what we use

| capability | in this repo | where / note |
|---|---|---|
| `FULLTEXT INDEX` + `SEARCH … SCORE` | **used**, `Message.body` only | `tools.ensure_fulltext_index` (`msg_body`) |
| `VECTOR INDEX` + `SEARCH … SCORE` | **used**, `Message.emb` only | `tools.ensure_vector_index` (`msg_emb`) |
| fuzzy term (`dubli~1`), wildcard (`test*`), boost (`wal^3`) | **not used** | works on 1.0.1 *and* 1.5.0 (probed) |
| `AND/OR/NOT` in a full-text query | not used | lowercase `and` is a term, not an operator |
| **two indexes fused in one statement (RRF)** | **not built** | §3 — the whole point of the upgrade |
| `COMBINE … USING WRRF` | absent | syntax error on 1.5.0 too; do not build on it |
| index on a non-Message label | possible, unused | probed: `CREATE VECTOR INDEX` on `Correspondent` works |

Sources: https://relatedb.ai/docs/guides/cypher/full-text-and-hybrid-search.md (1.5.0),
https://relatedb.ai/docs/reference/changelog/ .

**Correction to an earlier note.** HANDOVER said "Relate 1.5.0 ships no string-distance function,
so no template could match a typo". True for `CONTAINS` templates, false for full-text: `~1` is a
fuzzy term and works. Typo tolerance is a *search-mode* feature we never turned on, not a gap.

---

## 2. Embeddings — what to embed, and how safely

Today only `Message` carries a vector, so a node can be found by its **name** but never ranked by
its **meaning**. In plain terms: the graph answers "is there a person called Keiran?" but not
"who do I talk to about guitar repairs?".

| layer | what gets a vector | buys | cost |
|---|---|---|---|
| **L1** Messages (today) | `body` | nothing new | done |
| **L2** Correspondents + Threads | a composed profile string: `"Keiran Armstrong · messenger, whatsapp · 34 threads · last 2026-08-24"` | "who do I talk to about X"; the hybrid demo starts somewhere other than a message | medium — new embed pass, one index per label |
| **L3** Places/Orgs/Products | `display_name` + the first ~30 mention bodies | separates `AI` from real products; the junk ranking in HANDOVER "Extraction noise" is a *meaning* problem, not a keyword one | medium-high — big string per node, changes every ingest |
| **L4** raw keys | **nothing** | a key is a handle; embedding it is noise | rejected |

**Not storing vectors on every node blindly.** L2/L3 should be an opt-in pass over nodes worth
ranking (Correspondents with ≥1 thread; entities with ≥3 mentions), because the 96-place store is
mostly single-mention noise.

**Safe by construction:**
- a **new property** (`emb_profile`) beside the existing `emb`; nothing overwritten, old index
  keeps serving until the new one is measured; drop it to undo.
- **no re-ingest** — one pass reads existing nodes and writes one property, using the same
  batching and the same read-only guard as `embed_messages`.
- **disk is the real cost** — vectors took this store from 3.6 MB to 64.7 MB once
  (`flush_embeddings`). ~2k extra nodes at 768 floats ≈ 12 MB; L3 profile strings are where it
  grows.
- **privacy** — a profile vector is a summary of a person on disk. Built from already-scrubbed
  text, stored locally, and documented beside `identity.json`, not assumed.
- **reversible** — `flush_embeddings` proves the store rewrites cleanly (64.7 → 3.6 MB, 1.9 s).

Open questions: one vector per node, or one per (name, platform) pair for Correspondents; and
whether a merged node's vector is a fresh embed of the folded name or the mean of its parts.
The current `screen_body()` rule (needs a noun and a verb) would drop a bare name — profiles are
composed strings with verbs, so they pass.

---

## 3. Streamlining the Cypher tools

### Why a pinned turn fails (the 07:24 turn)

A pin means **one tool call**. Every traversal template starts at a key; the first two (`person`,
`entity`) have a by-name template that *returns* the key as a column, and a pinned turn cannot
chain it. The `thread` slot is worse: the only route to a thread key is opening the thread. So a
pinned "merged nodes near Eric" had to guess a title, and guessed wrong.

### What to change

| change | fixes | cost |
|---|---|---|
| **One resolver** — a name slot takes the text the Viewer shows and **refuses a key** | the model stops pasting `organization:abc` (which is not a substring of `ABC Corp`, so it was 0 rows by construction); `AI` living as both a Place and an Organization is reported as two, not silently ranked | ~1 day; built 2026-12-02 — `query._require_name` |
| **`hybrid_messages(query)` template** — the RRF statement as template id 21 | the 4B reaches hybrid by *choosing*, not by writing Cypher | half a day; one statement, already probed |
| **route "start from a name" to `person_entities` / `entities_alongside`** (they already take a name) | most traversal questions never need a key at all | a prompt line + a bench run |
| **one sentence in `CYPHER_INSTRUCTION`** for `run_cypher` (only when a capable model is offered it) | a strong local model knows hybrid exists | trivial |
| **keep `run_cypher` pure** | MCP and GPU-model forks keep the full surface | none — unchanged |

Rejected: renaming display names to keys (breaks merged-node labels and the documented thread
title contract `Name; MM-DD-YYYY->`); giving a pinned turn two calls (the pin exists because the
model cannot choose); a prompt paragraph describing hybrid (a merely-adequate model writes it
wrong and gets 0 rows with no error).

### What was built, 2026-12-02

**`run_query` → `run_cypher_template`, clean break, no alias.** Six files: `tools.py` (registry
name, wrapper), `query.py` (function), `chat.py` (`_CHAT_TOOLS`, prompt), `chat_viewer.py`
(`ROW_TOOLS`), `ChatPanel.jsx` (`TOOL_PINS`, `ROW_TOOLS`), `CommandBar.jsx`, `App.jsx`,
`api.js`, `search_bench.py`, tests, `SCHEMA.md`. Reason: `run_query` vs `run_cypher` are one word
apart, which is why the pin dropdown broke on 2026-11-30 and why `ROW_TOOLS` missed the tool.

**`query._require_name` — the resolver, on `person` and `entity` slots only:**

| input | result |
|---|---|
| `organization:abc` | refused, quotes the real name: `Pass the name you see: 'ABC Corp'` |
| `ABC Corp` | passes through, `CONTAINS` matches |
| `ai` | refused as ambiguous: "'AI' as a Place (54 mentions); 'AI' as an Organization (57)" |
| `• Federal` | refused: a symbol-led fragment of an email signature |
| a fragment (`dubl` → `Dublin`) | passes through, unchanged |

**Deliberately not applied to `run_cypher` or MCP.** Raw Cypher is a *program*, not a value:
`WHERE e.key = 'organization:abc'` is a legitimate query, and refusing it would be us telling
a strong model how to query its own database. The raw path keeps `_zero_row_note()`, which
appends the real labels and relationship types after a 0-row result. The rule for both: **the
template validates, the raw path documents.**

**Cost:** the prompt hit 1,947 chars against a 1,900 budget, because `run_cypher_template` is
14 chars longer than `run_query` × four mentions. Paid by cutting clauses, not by raising the
ceiling a third time — now **1,894**.

### The demo query that makes this worth filming

Fused BM25 + vector → follow `MENTIONS` → the subject, in one statement.

```
CALL () { vector SEARCH … UNION ALL fulltext SEARCH … }
WITH m, sum(1.0/(60+rank)) AS rrf ORDER BY rrf DESC LIMIT 5
MATCH (m)-[:MENTIONS]->(e)
RETURN m.key, e.display_name AS subject, rrf
```

Probed end to end on 1.5.0: returns `Sea-Doo`. On camera: same question in BM25 only (misses the
paraphrase), vector only (misses the exact product name), then fused — with the two rank columns
visible, because the fusion is only legible when you can see which list each row came from.

**Data is ready** — `msg_body`, `msg_emb`, and 1,142 `MENTIONS` edges to 332 entities. The one
thin leg is that only messages carry vectors, which is exactly what L2 fixes.

---

## 4. Upgrade 1.0.1 → 1.5.0 — step 1 RUN, clean

Done in a throwaway env (`%TEMP%\rl15`, `relate-db==1.5.0`) against a **copy** of the store
(`%TEMP%\rlcopy\graph15.rl`). `store/graph.rl` was never opened by the new engine.

**Full suite on the copy: 490 passed, 3 skipped, 0 failed** — same counts as on 1.0.1.

| probe | 1.0.1 | 1.5.0 |
|---|---|---|
| store reads (2,034 messages) | ✅ | ✅ |
| vector as `$v` parameter | ✅ | ✅ |
| fuzzy term | ✅ | ✅ |
| fused two-list statement | ✅ | ✅ |
| fused search → `MENTIONS` hop | untried | ✅ `Sea-Doo` |
| `COMBINE … USING WRRF` | ❌ | ❌ |
| `WITH ANALYZER` inside `SEARCH(…)` | — | ❌ (it is an index option) |
| 1.0.1 re-opens the 1.5.0-touched store | — | ✅ 2,034 messages |

**Breaking changes to watch, none hit in the suite:** JSON rows ordered by column (1.3.0);
space-separated datetime strings rejected (1.3.0); `SEARCH` shape changes (1.3.0); a statement
timeout on `relate serve` (1.4.0, which we do not run).

### What the upgrade buys, for the video

1. `relate import` — a CSV becomes a store in one pass, no ingest code (1.5.0).
2. Vectors use ~45% less memory, vector search ~2× faster (1.5.0) — a number our small store hides.
3. A statement timeout for raw Cypher (1.4.0) — a bad query cannot hang the pane.
4. `GRAPH COUNTS` served by the engine (1.4.0).
5. `PROFILE` of a vector `SEARCH` with its own counters (1.5.0) — "what the engine did".

---

## 5. Open questions

- Which 4B prompt line makes it route "start from a name" to `person_entities` instead of
  `find_person` + a thread? Needs the search bench, not a guess.
- Should the same title tolerance apply where a thread is passed to a non-thread slot? (It takes
  a person, so no — but `thread_detail` from a chat reply is worth a test.)
- Is `Message.emb` present on *every* message? A half-embedded store fuses two lists of different
  coverage; worth measuring before the demo.
- Entity full-text on `display_name` — worth it, or is `CONTAINS` enough until L3 exists?
