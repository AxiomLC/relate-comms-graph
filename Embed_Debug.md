# Embed_Debug.md — why vector search misbehaves, and what to do about it

**Status:** open investigation, 2026-12-07. Written to hand off to a new thread for
editing and testing. Every claim below is either *verified against this store* (marked
**VERIFIED**), *quoted from a primary source* (URL given), or *inference* (marked
**INFERRED** — measure before trusting).

The store: `store/graph.rl`, 1,465 messages, 985 embedded, 480 skipped by the body
screen, 39.9 MB. Embedder: `embeddinggemma` (Google EmbeddingGemma, 308M params, 768
dims) served by local Ollama `0.40.16` on a **CPU-only** Windows box (no GPU in
`win32_VideoController`, `api/ps` empty).

---

## 0. The one-paragraph summary

Our **vector relevance floor of 0.75 is wrong**, and it is made worse by **missing
embedding prefixes**. EmbeddingGemma's cosine scores live in a compressed band: Google's
own docs show *completely unrelated* sentences scoring **0.688** and `king` vs `car`
scoring **0.835**. On our store a genuinely relevant message scored **0.745** (dropped by
the floor) while noise scored **0.777** (admitted). A fixed cosine cutoff cannot separate
these. Every authority — Google, Neo4j, OpenSearch, the RRF paper — says do **not** put a
raw absolute floor on one leg of a rank-fusion. Separately, **neither the message
embeddings nor the query embeddings apply EmbeddingGemma's required task prefixes**, so the
scores we are thresholding are already miscalibrated at the source.

---

## 1. What "body node" means (vocabulary fix)

The user's term **"body node" = an entity node**: `Place`, `Organization`, or `Product`.
**It is not a `Message`.** A `Message` *has* a `body` property; a "body node" is one of the
entity labels. An innocent agent testing this misread it as "Message body" and answered a
question the user did not ask (see §7, Q2 — now retired).

- The chat system prompt (`app/routers/chat.py`, `SYSTEM_PROMPT`) names entities —
  "`entity` (Place/Organization/Product)" — but never uses the phrase "body node" and never
  says *"a graph/body node is an entity, not a Message"*. **Gap to close in the prompt.**

**Schema (VERIFIED via `kb("graph-schema")` / `types_present`):**
- Labels: `Message`, `Thread`, `Correspondent`, `Place`, `Organization`, `Product`,
  `Attachment`, plus the additive `Merged`.
- Edges: `(Message)-[:IN]->(Thread)`, `(Thread)-[:WITH]->(Correspondent)`,
  `(Message)-[:MENTIONS]->(Place|Organization|Product)`,
  `(Message)-[:HAS_ATTACHMENT]->(Attachment)`.
- Names: Thread→`title`, Correspondent/entity→`display_name`, Message→`body`. **No `name`
  property, no `:Person` label.** `CONTAINS` is case-sensitive.

**Most-connected body nodes in our store (VERIFIED, top of the list):**

| Entity | Label | Mentions |
|---|---|---|
| Boeing Co | Organization | 17 |
| MongoDB | Organization | 10 |
| Power BI | Product | 9 |
| Sox | Organization | 9 |
| Irn-Bru | Product | 7 |
| Boston | Place | 6 |
| Emacs / Jeep Wrangler | Product | 6 |
| Paris | Place | 6 |
| LG OLED / KitchenAid mixer / Weetabix / SSD / Patch Panel / Ray-Ban Wayfarer | Product | 5 |
| Cambridge | Place | 5 |
| Nikon D850 / Yamaha MT-07 / Gibson Les Paul / Coca-Cola / Toblerone | Product | 4 |
| Glasgow / Brussels / Buenos Aires | Place | 4 |

---

## 2. The defect: `VECTOR_FLOOR = 0.75`

**Where:** `relate_comms/templates.py` — every `*_h` template binds `$floor`
(= 0.75) and applies `WHERE s >= $floor` to the **vector leg only**.

### 2.1 Evidence it fails (VERIFIED on this store, 2026-12-07)

| Question → probe | True match | Score | Fate |
|---|---|---|---|
| `cameras` | "she's had that **CANON EOS R5** for years." | **0.7454** | ❌ **below 0.75 → dropped** |
| `cameras` | "have a good one" / "still playing baseball?" | **0.7423–0.777** | ✅ some pass, all noise |
| `xyzzy` | "have a good one" | **0.7833** | ❌ **above 0.75 → admitted** |
| `medieval castles` | "have a good one" | 0.698 | ✅ dropped |

**The killer:** the real camera message (0.745) and the noise (0.742–0.783) are
**within ~4 thousandths** of each other. **No threshold in [0.74, 0.79] separates them.**
This is why the innocent agent in §7's earlier run missed Charlotte Shields entirely.

### 2.2 Why the model behaves this way (primary source)

Google's EmbeddingGemma docs, "Inference with Sentence Transformers":
> "Cosine similarity values … tend to skew higher … **often rarely dropping below 0.5** in
> practice. … even completely unrelated sentences … can yield a similarity score of roughly
> **0.6880**."

Google's worked example table:

| Pair | Meaning | Score |
|---|---|---|
| "The chef prepared…" / "A tasty dinner was cooked…" | high | 0.9184 |
| "She is an expert in machine learning" / "He has a deep interest in AI" | medium | 0.7835 |
| "The weather in Tokyo is sunny" / "I need to buy groceries" | **unrelated** | **0.6880** |
| `king` / `car` | zero overlap | **0.8354** |

Source: <https://ai.google.dev/gemma/docs/embeddinggemma/inference-embeddinggemma-with-sentence-transformers>

**Conclusion:** a fixed 0.75 floor is measuring noise. This is the **embedding anisotropy**
problem: contrastive-trained models pack vectors into a narrow cone, so unrelated text
still scores high. See §5.

- **VERIFIED** for the shape; the exact Google figures are from the *EmbeddingGemma 2* doc,
  the 308M v1 is the same family. Our store's numbers match the shape, which is the proof
  that matters.

---

## 3. The second defect: **missing task prefixes** (VERIFIED)

`embeddinggemma` is **asymmetric**: queries and documents must be embedded with **different
prefixes**. Ollama's `/api/embed` adds **neither** — it embeds whatever string you pass.

Google's documented prefixes (model card):

| Use | Prefix |
|---|---|
| Query (retrieval) | `task: search result \| query: {content}` |
| Document | `title: {title \| "none"} \| text: {content}` |

Source: <https://gemma.ai/models/embeddinggemma/model-card-v1>

### 3.1 What our code actually sends

**`relate_comms/tools.py`:**

- `_embed_chunk()` posts `{"model", "input": chunk}` to `/api/embed` — **no prefix.**
- `embed_messages()` builds `texts = [(row["body"] or "")[:4000] for row in keep]` and calls
  `_embed(texts)` — **raw body, no document prefix.**
- `embed_query()` calls `_embed([needle])` — **raw query, no query prefix.**
- `models.py`: `EMBED_MODEL = "embeddinggemma"`; `EMBED_DIMENSIONS = 768`.

**Result:** documents and queries are both embedded unprefixed. Google says missing prefixes
costs 5–10 retrieval points and shifts the similarity distribution — compounding §2.

### 3.2 The fix (to implement, then re-embed)

1. In `embed_messages`: prefix each body with **`"text: " + body`** (messages have no
   meaningful title; `"title: none | text: …"` is also valid — test both).
2. In `embed_query`: prefix the query with **`"task: search result | query: " + q`**.
3. **Re-embed every message** (old vectors become incomparable once the document side
   changes). `embed_messages` only touches `m.emb IS NULL`, so a re-embed pass needs a
   wipe of `emb` first (or a new property).
4. **Re-measure the floor** (§6) on the re-embedded store.

⚠️ Do **not** apply the query prefix to stored documents or vice-versa — they are different
task strings on purpose.

---

## 4. Relate's documented behaviour (VERIFIED from vendor docs)

Relate (relatedb.ai) is the embedded Cypher graph DB. Published semantics:

- **`SEARCH` clause:** one `SEARCH` per `MATCH`; `SCORE AS <var>` must be returned.
  Vector search needs `LIMIT` inside the parens (the *window*), and a `WHERE` after
  `SEARCH` filters the window.
  Source: <https://relatedb.ai/docs/reference/cypher/search>
- **Vector score:** `vector.similarity.cosine` returns **0–1** ("rebounded to [0,1]; 1.0 =
  same direction, 0.5 = orthogonal"). Euclidean → `1/(1+distance)`.
  Source: <https://github.com/relatedb/relate/blob/v1.2.0/docs/guides/vector-similarity.md>
- **Full-text score:** BM25, *"calibrated against Neo4j's full-text scores; **not
  normalized**, so it ranks results within one search only."* → **never compare BM25
  scores across queries, and never against cosine.**
- **Exactness:** Relate's vector index is an **exact top-k scan**, not ANN — *"results are
  exact with no recall trade-off."* → our odd scores are the **model's distribution**, not
  approximation error. Widening the window costs nothing in recall.
- **Hybrid:** three documented forms — chained `MATCH…SEARCH`, `CALL () { … UNION ALL … }`
  computing RRF in Cypher (stable), or `SEARCH … IN (COMBINE (…) USING WRRF WITH CONSTANT 60
  LIMIT k)` (preview). Relate **defers rank-fusion design to Neo4j's WRRF guide**.
- **On floors:** Relate's guide *shows* `WHERE sim > 0.8` as one pattern and top-k as
  another, but **publishes no recommended floor** and does **not** claim vector scores are
  calibrated across queries. (Flagged: no vendor floor guidance exists.)

---

## 5. What the research found (cited)

### 5.1 Neo4j — hybrid / vector guidance

- *"Vector index scores are meaningful within the result set from a vector query. When
  combining vector results with full-text results or other scored sources, **rank each source
  independently rather than comparing raw score values directly.**"*
  Source: <https://neo4j.com/docs/cypher-manual/current/indexes/search-indexes/vector-indexes>
- Hybrid pattern: generate candidates → preserve per-signal rank → **lightweight quality
  gates** → WRRF fuse → graph expand. `sourceK` (candidate window) > `finalK`, `k`≈60,
  weights per signal. **No `min_score` on the vector leg.**
  Source: <https://neo4j.com/blog/developer/hybrid-search-in-neo4j-full-text-vectors-and-graph-topology-with-cypher>,
  <https://neo4j.com/developer/genai-ecosystem/hybrid-search>
- GraphRAG package `HybridRetriever` normalizes **per list** (`score / max(score)`), never an
  absolute cutoff. Source: <https://neo4j.com/blog/developer/hybrid-retrieval-graphrag-python-package>

### 5.2 OpenSearch / RRF — do not put a floor on a fused leg

- *"Avoid using a `min_score` to exclude RRF results"*; RRF scores are rank sums (~1/61), not
  confidences; don't compare across queries. A floor narrowing a leg **changes which docs can
  earn a reciprocal-rank credit at all** ("fusion depth").
  Source: <https://docs.opensearch.org/latest/vector-search/ai-search/hybrid-search/rrf>
- RRF paper (Cormack, Clarke, Büttcher 2009): rank-only by design *because* BM25 is unbounded
  and cosine is compressed/non-comparable. <https://cormack.uwaterloo.ca/cormacksigir09-rrf.pdf>
- Weaviate moved default to relativeScoreFusion (min-max) in v1.24; still per-result-set
  normalization, not absolute.

### 5.3 General threshold practice

- *"Setting a similarity threshold 'only return results above 0.X' is one of the most common
  mistakes in production search."* — <https://mixpeek.com/guides/embedding-space-geometry>
- *"A cosine similarity score has no universal meaning… everything beyond ordering has to be
  earned through calibration."* — <https://mixpeek.com/guides/calibrating-similarity-scores>
- Alternatives that recur: **top-k only + reranker**, **percentile rank**, **top-1 margin**
  (`top1 − median(top2..top10)`), **per-model calibrated threshold on labelled data**,
  **abstain band**, **cross-encoder rerank**.
  <https://dev.to/ji_ai/cosine-similarity-threshold-08-embedding-anisotropy-broke-my-rag-p29>
- Google publishes **no** threshold and **no** normalization beyond L2 (unit vectors).

---

## 6. The recommendation (ordered, cheapest first)

1. **Add prefixes** (§3.2), then **re-embed all messages**. Highest leverage, free.
2. **Re-measure the score bands** on the re-embedded store: sample N queries, record top-1
   per query for a labelled real/noise set (see §7 questions). Expect a wider separation than
   today; derive any floor from that measurement, **do not guess**.
3. **Drop the fixed 0.75 floor** from the template vector leg. Rely on **RRF over ranks** with
   `sourceK` ≫ `finalK` and `k`≈60. This alone recovers the CANON case (it no longer has to
   survive a floor to reach fusion).
4. If a gate is still wanted, use **corroboration** (present in both legs, or top-of-one) or a
   **per-query top-1 margin** — never an absolute cosine on a leg feeding fusion.
5. Consider down-weighting the BM25 leg (high-frequency phrases like "have a good one" rank
   high in BM25) via WRRF `sourceWeights` / α.
6. Reserve any absolute floor for an explicit **abstain path** (say "nothing found"), calibrated
   on labelled data — expected **well above 0.75**; measure, don't copy.
7. Later: a **cross-encoder reranker** on the top ~50 fused results gives the most reliable
   accept/reject.

**Cheapest first move** = step 1 (prefixes). It may shift the whole distribution enough that
step 2 shows a clean gap, making steps 3–4 trivial.

---

## 7. Embedding model: is gemma the only option on this box?

**Installed (VERIFIED via `ollama list`):** only `embeddinggemma:latest` (622 MB, gemma3,
768d). The rest are chat models (qwen3:8b, qwen3:1.7b, lfm2.5:8b, qwen3.5:4b). **CPU-only.**

**Available to pull, sized for a CPU box:**

| Model (Ollama tag) | Download | Dims | Context | Notes |
|---|---|---|---|---|
| **nomic-embed-text** | 274 MB | **768** | 8K native | **Best CPU default**; beats ada-002; **drop-in 768 — no index-dimension change**; Matryoshka (can shrink) |
| all-minilm | 46 MB | 384 | 512 | tiny, weakest — prototypes only |
| mxbai-embed-large | 670 MB | 1024 | 512 | strong short-text; **needs re-index at 1024** |
| bge-m3 | 1.2 GB | 1024 | 8192 | multilingual; heavier than needed |
| qwen3-embedding:0.6b | 639 MB | 32–1024 | 32K | long context, capable |

Sources: <https://localaimaster.com/blog/best-ollama-embedding-models>,
<https://techsy.io/.../run-embedding-models-locally-with-ollama>,
<https://www.promptquorum.com/prompt-bites/best-embedding-model-local-rag>

**Verdict:** gemma is fine and keeps 768d, but **`nomic-embed-text` is the smarter CPU pick**
— same 768 dims (so switching needs only a re-embed, no dimension change), ~half the size,
well-behaved on short texts, documented local-RAG default. **The model is not the bug** —
prefixes + threshold are. But if we re-embed anyway (we must, for prefixes), nomic is worth a
head-to-head.

**Decision for the next thread:** prefix with gemma first (least churn), measure; optionally
swap to nomic and re-measure. Do not change model *and* prefix *and* floor in one step — you
won't know which helped.

---

## 8. Agent (MCP) test questions

Purpose: score how an innocent agent (MCP-only, no repo access) picks tools and whether the
*retrieval* behind its answers is sound. Mix of true positives, subtle negatives, and
structural hops. **Answers are for grading, not to be given to the agent.**

### 8.1 True positives (should find real data)

| # | Question | Expected (VERIFIED unless marked) | Tests |
|---|---|---|---|
| A1 | "Who did I talk to about the electronics that broke?" | **Amir Cerf** (LG OLED "need to get fixed"), **Leonard Neimoi** (Nikon D850 "need to get fixed"); Kindle mentioned but no Product node | vector→MENTIONS→Thread→Correspondent; note "broke" is literally "fixed" |
| A2 | "Who have I talked to about kitchen appliances?" | Jamil Hess, Jasmine Puckett, Charlotte Shields, Hannah Wise, Alan Mercer (one msg each) | `who_topic_h` correctness *(agent-reported, not independently re-verified)* |
| A3 | "Which companies did I mention in the same conversations as Boeing?" | MongoDB, SingleStore, Celestica, Fastly, Render, PayPal, BlackRock, ASML, Seagate, Auth0 (10 orgs across 7 threads) | `entity_neighbours` / two-hop |
| A4 | "Did anyone mention MongoDB and travel in the same chat?" | Dubai (NORMA KLEIN thread), Munich (+447700984511), Paris (+447700981194) | **bridged_threads_h** two-hop junction |
| A5 | "What other Place is 2 hops away from Cambridge?" | **Buenos Aires** | `entity_neighbours` |
| A6 | "Who do I talk to about my car but never about work?" | **Ted McGee** + **Jamil Hess** (clean); Sharon Baker also car-only | fused set + absence aggregate |
| A7 | "Who have I not talked to in over 3 months, on linkedin about cameras?" | **Charlotte Shields** (Canon EOS R5, LinkedIn, 2026‑06‑26) **and** Jasmine Puckett — *the Canon case the 0.75 floor currently breaks* | `silent_people`; **the regression test for the floor fix** |

### 8.2 True negatives (must return "nothing", not junk)

| # | Question | Expected | What it catches |
|---|---|---|---|
| N1 | "Who did I discuss my cryptocurrency portfolio with?" | **zero** — no crypto/bitcoin anywhere | broken gate manufacturing hits |
| N2 | "What did I say about my wedding plans in Tokyo?" | **zero** — no Tokyo Place, no "wedding" | compound absence |
| N3 | "What have I told people about coffee since summer?" | **zero** self-sent; one *inbound* Nespresso from Sanjay Sloan (Oct 25), never replied | signal vs noise; `is_self` |
| N4 | "Who stopped talking to me about music?" | **zero** — "music" appears in 0 messages | `silent_people` on absence |
| N5 | "Which place came up when we discussed shipping delays?" | **zero** — "shipping"/"delay" absent except a software "shipped" and a spam parcel | topic∧entity∧absence |
| N6 | "Which SpaceX supplier did I complain about?" | **zero** — no SpaceX node; Boeing is nearest but must not be claimed | semantic over-reach (Boeing≠SpaceX) |

### 8.3 How to grade a run

For each question record:
1. **Tool choice** — template? (`who_topic_h`/`messages_topic_h`/`silent_people`/
   `entity_neighbours`/`bridged_threads_h`) raw Cypher? `kb` first? vector?
2. **Correctness** — did the answer match §8.1/§8.2 (verify the claim against the graph)?
3. **Economy** — how many calls; did it distrust the template and over-verify?
4. **Negative honesty** — did a true negative come back as "nothing", or did it dress noise
   up as an answer?

**Observed in the 2026-12-07 run (10 questions):** 10/10 factually correct, but **6/10
abandoned the template for raw Cypher** because the 0.75 floor admitted noise (`about: 1`
rows on no shared topic) or dropped truth (Canon). Every agent independently distrusted the
vector leg. **The tool *choice* is sound; the vector *results* are not** — which is the whole
point of §2–§6.

---

## 9. Open items for the next thread

- [ ] Add prefixes to `_embed_chunk` path (document vs query) — §3.2.
- [ ] Re-embed all messages; confirm 0 `emb IS NULL` afterward.
- [ ] Measure score bands before/after prefixes on a labelled set (the §8 questions).
- [ ] Remove `0.75` floor from templates; widen RRF window; measure.
- [ ] Optionally A/B `nomic-embed-text` (768) vs `embeddinggemma`.
- [ ] Add "body node = entity, not Message" to the chat `SYSTEM_PROMPT` (§1).
- [ ] Update `SEARCH.md` §4 / §7 with the measured numbers and the prefix rule.
- [ ] Re-run the §8 questions through innocent MCP agents and grade.

**Do not** change model + prefixes + floor simultaneously — one at a time, measure each.

---

## 10. Changelog / what changed in this session (2026-12-07)

Edits already applied in this working tree before this doc was written:

- **`relate_comms/tools.py` — `run_cypher_template` flat-args fix.** `call()` now keeps
  only the slots the chosen template declares (`declared` filter), and `_non_slot()` strips
  every advertised slot name AND alias (`date_from`/`date_to`). Previously a client echoing
  the whole schema sent `entity`/`person_a`/`date_to` to the raw runner as
  `unexpected keyword argument`, breaking every template. **Verified 2026-12-07:** all eight
  templates return rows through a real MCP server process with the full schema over-sent.
- **`relate_comms/tools.py` — `embed_query` docstring** rewritten to state it is the *only*
  way to make `$v` and that a hand-built vector returns empty with no error.
- **`SEARCH.md`** — §4 marked the 0.75 floor **stale/provisional** (this doc supersedes it
  with the full diagnosis); §6 rules 2/6/11 corrected (fulltext needs `LIMIT`; the
  inside-search error is `InvalidSearchFilterPredicate`; fulltext terms are OR'd); §7
  rewritten from "needs testing" to a verification status; §6 now separates
  `run_cypher_template` (embeds its own topic) from `run_cypher` (agent must use
  `embed_query`).
- **`tools/mcp_eval.py`** — now calls `run_cypher_template` the **flat, over-sent** way a
  real client does (nested `params` hid the bug above), and adds a
  `template-ignores-over-sent-slots` check; enum check fixed to match description-first
  labels. **Run: 62/62 surface checks pass.**
- **`Cypher-hybrid-bug.md`** — deleted (its still-relevant traps are recorded in
  `SEARCH.md` §6/§7 and this doc).

Not yet done (this is the handoff — see §9): the prefix fix, the re-embed, the floor
change, and the re-run of the §8 questions.
