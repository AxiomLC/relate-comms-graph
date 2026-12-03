# Scratch — beta goals, end of 2026-12-02

Not a guide. This is the frame to work to; fold into the proper MDs once the work is done,
then delete this file.

---

## The app is three things

Tools, Cypher, results. Everything else in the current MDs is explanation that can be cut.

The three descriptors, and who each one is written for:

| # | descriptor | lives in | audience | char budget |
|---|---|---|---|---|
| 1 | the four chat tools (`kb`, `search_vector`, `search_fulltext`, `run_cypher_template`) | `relate_comms/tools.py` — each is `fn.__doc__` via `_register_all` / `_schema_from_signature` | **smart**: local 32b, MCP cloud models | **no concern** |
| 2 | `run_cypher_template` — the template id enum + slot names | `relate_comms/query.py` — `TemplateId` Literal, `slot_catalogue()` | **dumb**: 4b | **THE ONLY ONE UNDER PRESSURE** |
| 3 | raw hybrid `run_cypher` — the 12 rules, skeleton, demo | `SEARCH-MATRIX.md` §7 exists; `chat.CYPHER_INSTRUCTION` is what ships | **smart**: same as #1, capability-gated in `-auto-` | **no concern** |

**"Smart" = local Ollama 32b class, or a cloud model over MCP (deepseek / openai / anthropic).**
Big context windows. A long descriptor costs nothing but tokens. Only #2 has a real ceiling,
because it shares the 8,192 window with everything else a 4b turn needs.

---

## The gaps, in order

1. **#1 is never tested for choice.** `tools/llm_template_bench.py` pins the template in the
   system prompt and passes a single schema — it measures *slot filling*, not *choice*.
   What actually offers a choice is `app/routers/chat.py::_run_turn(allowed=_CHAT_TOOLS)`.
   Nothing calls that with a real model. → **close by offering the enum, not a pin.**

2. **#3 reaches no model.** `chat.CYPHER_INSTRUCTION` (L517) is 5 lines: tool preference, 7
   labels, 4 edges, `display_name`/`title`, "0 means mistake". Of §7's 12 rules that is about
   one and a half. Missing: one SEARCH per MATCH, LIMIT is the window, SCORE AS, RRF over
   ranks not scores, collect+UNWIND range numbering, UNION ALL scoping, no WITH on the
   indexes, platforms plural, no Thread→Entity edge.
   A model with only L517 cannot write the §7 skeleton. This needs no test — the information
   is absent. → **wire §7's rules in.** No condensation needed; #3's audience has the window.

3. **#2's prose is deliberately excluded.** `query.py` L34: `about` (1,444 chars) is left out
   to protect the schema budget. The 4b matches on id + slot names alone. Known slot errors
   are already recorded in the docstring (`merged_nodes_near_entity` empty `name`,
   `cross_platform_entities` given `platform`). → **measure, then decide if `about` earns
   its chars for the worst offenders only.**

---

## Decisions this session

- §7 is **not** holding back for size. Earlier hesitation was wrong — see budget column.
- Wire #3 first (known-bad, cheap), then measure #1/#2 choice (empirical).
- **Nothing in the MDs is rewritten until these land.** They get streamlined afterwards,
  not during.

---

## Acceptance tests

**Measured 2026-12-02, `qwen3.5:4b`, unpinned, all four chat tools:**

| run | right tool | right template |
|---|---|---|
| before descriptor fix | 5/9 | 4/9 |
| after descriptor fix | **8/9** | **7/9** |

```
python -m tools.llm_template_bench --choose
```

Same model, same prompts, temperature 0. The only variable was the four tool descriptions in
`relate_comms/tools.py` + `relate_comms/query.py`. **So #1 was the bottleneck, not #2** — the
4b was reaching for `search_vector`/`search_fulltext` without ever considering a template,
because `run_cypher_template` opened with "Structural question", which does not read as
"who did I talk to about money". The fix was to claim the topic case explicitly in the
opener and to make both search tools state, in their own descriptions, that they return
messages and cannot count or join.

Residual misses (both defensible): "car fixed" → `search_vector`; "invoice needing chasing"
→ `hybrid_entities` (in-enum confusion, not a tool-boundary miss).

### The MCP raw-Cypher probe, 2026-12-02 — four rounds

Sub-agents were given **only** the brief and `run_cypher`'s description, no access to
`tools.py`/`query.py`/templates, and asked 8-9 human hybrid questions each round.

| round | outcome |
|---|---|
| 1 | 4/5 passed; Q1 cost 4 failed grammar attempts. Found: no literal SEARCH form, LIMIT placement, score-per-branch, vector needs a param, **no `Message-MENTIONS-Correspondent`** |
| 2 | 9 trials. Found: vector leg never returns 0 and never carries the `note` (verified). Two claims were **false** (`$vector` reserved, bare `UNION ALL` fails) — both re-verified by hand |
| 3 | Found: **`rank` does not exist** (SEARCH returns only a score), fusing hides the fulltext note (verified), sibling-block aggregation trap |
| 4 | **8/8 PASS, 1 attempt each.** Verdict: brief sufficient |

Every claim was re-verified against the live store before being written in. **Three agent
diagnoses were wrong** and were corrected, not adopted — a probe is a hypothesis generator,
the store is the authority.

Verified engine facts now in both strings:

- Vector `SEARCH` always fills its `LIMIT`, has no relevance floor, and never emits the
  zero-row `note`. **Fusing a fulltext leg with a vector leg hides that note** too.
- `rank` does not exist and neither does `row_number()`/`OVER ()`; number lists with
  `collect` + `UNWIND range`. `SEARCH` returns only a score.
- `WHERE` after `SEARCH` filters the **window**, not the store — raise the window.
- **A bare `count(*)` over two sibling `CALL ()` blocks fails** with the misleading
  `UNION requires same columns`; `collect` and plain `RETURN` are fine. One block avoids it.
  (Round 3 blamed `collect` too, round 4 blamed column collisions — both wrong; isolated by
  hand: `count(*)` alone is the trigger.)
- `CONTAINS` is case-sensitive; no `any()`, no `datetime()`, no `msg_key`.
- No `Message-[:MENTIONS]->Correspondent` (0 rows; 189 via `Thread-[:WITH]`).

A **fourth pause in the pattern**: each probe round cost more than the last to interpret,
and round 4's only job was to catch round 3's over-claim. That is worth doing once per
brief rewrite, not per edit.
