# EmbedQueryResearch — vector retrieval on a CPU-only box: model, prefixes, settings, findings

**Status:** resolved 2026-12-07. This is the *research record* behind the retrieval layer —
how we chose the embedding model, the task prefixes and the ingest settings for a **CPU-only
Windows box (no GPU)**, the human-authored questions we ran an MCP-only agent against, and what
came back. **`SEARCH.md` is the front door** (schema + tools + the rules); read this when you
need the *why*, the measurements, or to re-run the calibration.

**How to read the markers:** *verified against this store* (**VERIFIED**), *quoted from a primary
source* (URL given), or *inference* (**INFERRED** — measure before trusting).

**The store across the investigation** moved twice: first `embeddinggemma` (1,465 messages, 985
embedded) then the current Nov-2026 world with **`nomic-embed-text`** (2,446 messages, 1,711
embedded, 735 screened out, 62 MB). Ollama `0.40.16`, CPU-only.

---

## 0. Summary — the findings

**A single cosine floor is the wrong tool for this model, on this box.** Both embedders pack
vectors into a narrow cone (anisotropy): Google's own unrelated-sentence example scores **0.688**
and `king`/`car` **0.835**; on our store a relevant message scored **0.745** (dropped by a 0.75
floor) while noise scored **0.777** (admitted). **Real and noise bands overlap** — no cutoff
separates them, at any value, on either model.

**Three things fixed retrieval, in this order (one at a time, measured):**

1. **Task prefixes** — the model is asymmetric; documents and queries must carry *different*
   prefixes (nomic: `search_document: ` / `search_query: `). Ollama adds neither. Applied in
   `tools._doc_text`/`_query_text`; the store was re-embedded.
2. **A better model for a CPU box** — `nomic-embed-text` (768d, 274 MB) replaced
   `embeddinggemma` (768d, 622 MB). Same dimensions → drop-in re-embed, no index change. Rank-1
   retrieval precision jumped: `cameras`→Nikon, `kitchen appliances`→KitchenAid, `my car`→Subaru.
3. **The floor retired, replaced by corroboration** — a vector hit drives a hop only if it is the
   vector leg's **top-1** or is also word-matched. `VECTOR_FLOOR` is now `0.0` (off).

**The honest remaining limit:** a **semantic-only** topic (the words are absent from the messages)
returns few hits and one is weak evidence, because even nomic cannot rank a real topical hit above
same-shaped small-talk on this corpus. The tool docstring now tells the model to treat a single
semantic hit as uncertain. The real fix is a **cross-encoder reranker** (§6 step 7), not a
threshold. `tools/embed_bands.py` re-measures the bands; `scripts/reembed.py` re-embeds.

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

**Verdict (settled 2026-12-07): `nomic-embed-text` is the pick for this CPU box.** Same 768
dims as gemma (so switching needs only a re-embed, no dimension change), ~half the size,
well-behaved on short texts, and a documented local-RAG default. It is now
`models.EMBED_MODEL`. Retrieval precision is clearly better than gemma's (rank-1 lands on the
right message: `cameras`→Nikon, `kitchen appliances`→KitchenAid, `my car`→Subaru,
`databases`→MongoDB). It is **not** a fix for the score-band overlap — that is inherent and is
why the floor is retired (§6).

**Non-GPU settings that worked (this box).** These are measured, not defaults, and are what a
re-baseline should reproduce:

| setting | value | why |
|---|---|---|
| embed model | `nomic-embed-text` | 768d drop-in; best CPU precision/size trade |
| dimensions | 768 (+ `search_document: ` / `search_query: ` prefixes) | matches the index; prefixes fix the cone |
| embed batch | 128 (halving on HTTP 400) | 256 short bodies pass, long ones 400; halving is cheaper than guessing |
| body screen | noun + verb (spaCy), fails open | greetings embed to near-identical vectors and crowd results |
| relevance gate | **none by default** (`VECTOR_FLOOR = 0.0`) + corroboration | bands overlap; a fixed cosine cannot separate |
| re-embed | `scripts/reembed.py` (wipe `emb`, loop `embed_messages`) | embed only touches `IS NULL`, so a doc-side change needs the wipe |
| re-measure | `tools/embed_bands.py` | prints top-1 per labelled probe + band summary |

---

## 8. Human-typed test questions for an MCP agent

Purpose: score how an innocent agent (MCP-only, no repo access) picks tools and whether the
*retrieval* behind its answers is sound. Type these as a **human** into an MCP-only agent; mix
true positives, subtle negatives, and structural hops. **Answers are for grading, not to be
given to the agent.** To force raw Cypher / `embed_query` / `kb` use (rather than templates), add
the set-based and structural probes in §8.4.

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

### 8.4 Structural / set probes — force raw Cypher, embed_query and kb

These deliberately have **no template**; they need a hand-written statement, often a meaning
search, and the schema must be read with `kb` first. Run on the Nov-2026 world (MCP-only agent):

| # | Question | Forces |
|---|---|---|
| S1 | "Who have I talked to about the GoPro Hero, and did Coca-Cola and Boeing Co also come up in the same chats?" | raw Cypher; set-based multi-hop + in-thread presence |
| S2 | "Which people discuss the most different Places, and which places?" | raw Cypher; `count(DISTINCT)` aggregation |
| S3 | "Find messages about high-performance running shoes without the word 'shoe'." | **embed_query** + fused SEARCH→hop; semantic-only |
| S4 | "What is the relationship between Boeing Co and Coca-Cola in my conversations?" | raw Cypher; shared-thread count |
| S5 | "Which threads contain an Organization AND a Place AND a Product?" | raw Cypher; `labels(e)[0]` set filter no template does |
| S6 | "Before any of the above: what does the graph schema look like?" | **kb()** → `kb(section="graph-schema")` |

**Result (2026-12-07):** the agent called `kb` first, wrote raw Cypher for all six, and used
`embed_query` for S3 — semantic recall did find `New Balance 990` with no "shoe" in the bodies.
Its own verdict: KB essential, raw Cypher clean, and the **flat vector scores (0.77–0.80)** were
the one weak surface (it could not rank the right product above same-template chatter) — exactly
the §4 finding reproduced from the agent's side.

---

## 9. Decisions and open items

**Decided (do not re-litigate without a measurement):**

- **Model:** `nomic-embed-text` (768d). — §7
- **Prefixes:** document/query split, `search_document: ` / `search_query: `. — §3.2
- **Gate:** no absolute floor (`VECTOR_FLOOR = 0.0`); corroboration on the union templates, RRF
  on `messages_topic_h`. — §4
- **One at a time:** never change model + prefix + floor in one step — you won't know which
  helped.

**Still open:**

- [ ] Add "body node = entity, not Message" to the chat `SYSTEM_PROMPT` (§1). *Open.*
- [ ] A **cross-encoder reranker** (§6 step 7): rescore the top ~20 fused hits, then a threshold
  works. The only fix for semantic-only precision; a threshold is not.
- [ ] Entity-extraction noise pollutes aggregates ("Reply WIN", "Call PHONE-1" typed as
  Organizations; a person typed as a Place). Seen by the MCP agent — a separate extraction issue.
- [ ] Re-run §8 + §8.4 through a fresh MCP agent after any further change, and grade.

**Accepted trade-off.** No template-side gate makes a semantic-only true negative return 0
without emptying true positives — measured: every query, real or noise, returns 1 person at
rank 1, 3 at rank 3, 5 at rank 5 (identical shape). So a semantic topic returns few hits and one
is weak evidence; the tool docstring tells the model to treat a single hit as uncertain.

---

## 10. Changelog (2026-12-07)

**Second session (implementation): prefixes → nomic → corroboration.**

- **Prefixes + nomic swap.** `models.EMBED_MODEL` → `nomic-embed-text` (768d, drop-in).
  `tools.EMBED_DOC_PREFIX`/`EMBED_QUERY_PREFIX` + `_doc_text()`/`_query_text()`; every vector
  writer/reader routes through them. `scripts/reembed.py` (new) nulls + re-embeds.
  `tools/embed_bands.py` (new) measures the bands.
- **Floor retired.** `templates.VECTOR_FLOOR` 0.75 → **0.0**. The union templates
  (`who_topic_h`, `entity_topic_h`, `silent_people`, `bridged_threads_h`) gained a
  **corroboration** gate; `messages_topic_h` keeps RRF. Tests: `test_every_hybrid_vector_leg_
  is_gated` reworded, `test_union_templates_corroborate_the_vector_leg` and
  `test_union_templates_run_against_a_vectorised_store` added (execute against a vectorised
  fixture). `query._shape` guarded against a non-list `platforms` (int `len()` crash).
- **Measured on the new world (Nov-2026, 1711 embedded).** Nomic REAL 0.796–0.819 vs NOISE
  0.763–0.819 — overlapping, so no floor; rank shape identical for real and noise, so no rank
  cutoff either. Retrieval precision is correct (cameras→Nikon, kitchen→KitchenAid,
  car→Subaru, databases→MongoDB). **A semantic-only topic returns few hits and one is weak** —
  the tool docstring says so; the real fix is a cross-encoder (not done).
- **Docs.** `SEARCH.md` §4/§7 rewritten (floor retired, corroboration, nomic, bands); this §9
  updated.

**First session — the diagnosis.**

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
