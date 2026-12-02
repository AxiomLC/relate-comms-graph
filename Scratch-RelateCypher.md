# Scratch — Relate upgrade, hybrid search, template streamline

Working notes. **Decisions are in `HANDOVER.md`; the search spec is in `SEARCH-MATRIX.md`.**
This page keeps only the measurements that still govern a decision, and the failures worth not
repeating.

---

## Measurements that still matter

### Engine capability (relate-db 1.5.0, this store)

| capability | state |
|---|---|
| `FULLTEXT INDEX` + `SEARCH … SCORE` | used — `msg_body` |
| `VECTOR INDEX` + `SEARCH … SCORE` | used — `msg_emb` and five node indexes |
| fuzzy `~1`, wildcard `*`, boost `^n` | **used** — the name resolver |
| `CALL () { … UNION ALL … }` + RRF | **used** — every hybrid template |
| fusing **different labels** in one statement | **works** — messages + Products in one list |
| `COMBINE … USING WRRF` | ❌ preview flag only |
| `WHERE` inside vector `SEARCH` | ❌ needs `WITH [prop]` on the index |
| `row_number()` | ❌ absent |
| `CALL { WITH m … }` fused in one scope | ❌ fails to parse |

### Node embeds — the design that stuck

`emb_profile` on every node, one vector, no floor. **Text = name · kind · platforms.**
`mention_count` and `first_seen_utc` are *non-vector meta* — a number inside an embedding is a
poor number and no meaning. 680 nodes: Corr 168, Thread 191, Place 96, Org 109, Product 116.

### The 4B, measured correctly

`tools/llm_template_bench.py`, `temperature: 0`, schema as the only guidance: **5 of 6 trials
reach usable rows.** Four measurement bugs preceded that number — an empty `params` schema, no
tool-instruction in the prompt, no `temperature: 0`, and a bench that read only `params` while the
model correctly sent flat arguments. **Every one was the measurement, not the model.**

---

## Tried, not good

- **Nested `params` arguments** — a 4B cannot emit them; flat arguments fixed it.
- **≥3-mention floor for node embeds** — embedded 42 of 225; removed.
- **Vector "similar contacts"** — 0.652 / 0.651 / 0.651 is not a ranking.
- **"Bought but never named"** — identical rows; needs `:MENTIONS`.
- **`COUNT(DISTINCT …)` for merged-node detection** — pure `count()`, six templates deleted.
- **`collect(DISTINCT legs)` inside an aggregate** — silently returns 1 per row; use `max(size(legs))`.
- **Substring match on a nickname candidate** — `meg` matched `Megan Owen`; whole-word only.
- **Fuzzy distance 2** — mis-resolves short surnames.

---

## History worth one line each

- **07:24 turn:** a pinned template could not answer "merged nodes near Eric"; `run_query` became
  `run_cypher_template`. Answered 2026-12-02 by `merged_nodes_near_entity`.
- **The model could not see the Message:** search rows looked like Threads, so the LLM answered
  about conversations. Fixed by `_project_row` — `node`, `msg`, `thread`, `about`.
- **`ensure_vector_index` never worked:** two builders ended a plain string with `}}` (one brace)
  and swallowed the parse error. One `_vector_index_ddl` builder now.
- **The `:WITH` edge is `(Thread)→(Correspondent)`.** The reverse direction embedded 0 of 168 and
  raised nothing.
- **`embed_profiles` was never wired** to the Utilities button, and the modal broke before the node
  pass ran.
