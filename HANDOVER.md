# HANDOVER.md

**What is next.** Not an app guide — that is `README.md` (human), `SETUP.md` (operational),
`TECHREADME.md` (machine) and `SCHEMA.md` (the data model). This file holds only the work
queued up, and a one-line record of what just landed.

---

## Next

### 1. Test the UI chat again — the main job

The chat is the least proven part of the app, and it has changed a lot since it was last
exercised end to end. What needs a real turn-by-turn run:

| axis | values |
|---|---|
| model | **`qwen3.5:4b`** — now the default, and the only one that completes a turn here |
| tool | `-auto-`, Search, Vector, Cypher template, KB |
| question | app ("how do I export LinkedIn"), data ("who talked about Dublin"), structural ("which merged nodes") |

**What to watch for, and where to look:** `store/profile/chat.activity.jsonl`, one JSON line
per turn. `calls[].n` says whether the tool found rows; `viewer.openable` says whether they
reached the pane; `shown` says whether a node was opened. `turns_with_hits` vs
`turns_with_viewer_rows` separates "the tool found nothing" from "the model ignored it".

**Known-bad, do not re-diagnose:** `lfm2.5:8b` cannot finish a turn — it reasons ~60 s, calls
the tool correctly, then gets cut off mid-thought and returns an empty reply. `qwen3:8b`
stalls on template selection.

### 2. Attack the MCP surface again

Attacked once (2026-11-28) with the finding that **the write key is god mode** — it can run
Cypher that deletes the graph. The docs say so now. Not retested since:

- the tool registry grew (`run_query` added), so the read/write split is worth re-verifying
- `run_query` takes a template id and slots — confirm a slot value cannot reach the graph as
  anything but a parameter
- confirm `read_key` still cannot write through any tool, including the new ones

### 3. Run the new search benchmark

`python -m tools.search_bench --seed 7 --per-kind 2` samples names from the real store,
applies systematic typos, and reports **what the Viewer would show** through the same
`viewer_rows()` the chat trace uses.

Already found once: **`find_entity` returns 0 rows on a single dropped letter**, where BM25
finds 6 of 8 on the same names. Re-run after any search change.

### 4. The embedding problem — not started

Only `Message` carries a vector. Thread, Correspondent and every entity kind have **zero**,
so a node can be found by its name but never ranked by meaning.

That shows up as noise in every vector result: `have a good one` and `got it, thanks.` score
0.74 against any query, because a four-word acknowledgement embeds near the middle of the
space. `screen_body()` was meant to catch those and does not — it requires a noun and a verb,
and those bodies have both.

Two candidate fixes, neither built: a stricter screen at embed time, or a score band relative
to each query's own top hit. A fixed threshold does not work — measured, genuine hits score
0.733 on one query and noise scores 0.751 on another.

---

## Just landed — one line each

- **Chat opens nodes for every model.** The `SHOW:<key>` marker was gated to `qwen3:8b`; the
  4B could copy keys correctly and was never told. Gate removed; the key's shape is checked.
- **A bad pin no longer locks the panel.** It was a 400 raised before any model call, so no
  reply came and the UI stayed busy until a browser refresh. Now falls back to `-auto-`.
- **Cypher templates replaced model-written Cypher**, 20 of them, with typed slots.
- **A name routes to `run_query`/`find_person`, not fulltext** — BM25 needs the literal string,
  so a typo returned nothing and the model reported "no records of anyone named Larry".
- **A wrong thread key is refused with the real key**, instead of returning 0 rows that the
  model then explained with an invented schema claim.
- **Search returns node rows first, in both modes**, and the Viewer opens the right pane for
  an entity instead of asking for `place:x` as a message.
- **Vector search returns one message per thread**, capped at 10 — a 440-message thread is
  21.6% of the store and used to fill every result list.
- **The search bar has a template picker in Cypher mode**, plus a spinner while searching.
- **`qwen3.5:4b` is the default model**, and a hosted-model fork is documented in `SETUP.md`
  §3 with the security trade-off stated.
- **Personal data scrubbed from the repo** — the owner's real name, phone and email were
  fixtures across 21 files.
- **Docs restructured to six root files**; `PARAMS.md` and `SCRATCH-chat-testing.md` deleted,
  their live content folded into `SCHEMA.md` and `TECHREADME.md`.

---

## Open decisions

- **Should `run_cypher` be pinnable?** Currently under `-auto-` only, for a model
  `models.cypher_capable` says can write it. A pin freezes a weak model onto the one tool it
  cannot use, which is why it is not in the dropdown — but a dev with a strong model may want
  it back.
- **`CYPHER_MODELS` is a caution, not a rule.** It was calibrated on one CPU-only box. A fork
  should re-measure and edit it.
- **The 440-message thread is realistic, not a fixture.** Long WhatsApp and SMS conversations
  are real; the search should keep handling them, not the sample writer pretending they are
  small.
