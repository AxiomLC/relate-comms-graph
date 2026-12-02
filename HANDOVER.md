# HANDOVER.md

**What is next.** Not an app guide — that is `README.md` (human), `SETUP.md` (operational),
`TECHREADME.md` (machine) and `SCHEMA.md` (the data model). This file holds only the work
queued up, and a one-line record of what just landed.

---

## Next

### 1. Ship the upgrade, then demonstrate the hybrid query

Pin `relate-db>=1.5,<2` and `mcp<2` in `pyproject.toml` (step 1 is already proved clean — §6),
then build the hybrid demo in §7. This is the priority the other items depend on.

### 2. Test the UI chat again — after the template changes land

The chat is the least proven part of the app. Re-test it **after** the template streamline
(`Scratch-RelateCypher.md` §3), not before — the resolver and `hybrid_messages` change its
routing.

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

### 3. Attack the MCP surface again

Attacked once (2026-11-28) with the finding that **the write key is god mode** — it can run
Cypher that deletes the graph. The docs say so now. Not retested since:

- the tool registry grew (`run_cypher_template`, formerly `run_query`), so the read/write split
  is worth re-verifying
- `run_cypher_template` takes a template id and slots — confirm a slot value cannot reach the graph as
  anything but a parameter
- confirm `read_key` still cannot write through any tool, including the new ones

### 4. Run the new search benchmark

`python -m tools.search_bench --seed 7 --per-kind 2` samples names from the real store,
applies systematic typos, and reports **what the Viewer would show** through the same
`viewer_rows()` the chat trace uses.

Already found once: **`find_entity` returns 0 rows on a single dropped letter**, where BM25
finds 6 of 8 on the same names. Re-run after any search change.

**That was the benchmark's error, not the search's — resolved 2026-12-01.** A template slot is a
literal `toLower(display_name) CONTAINS $value`, so an exact name or a fragment of one matches
and a misspelling returns 0 rows by design. Relate 1.5.0 ships **no string-distance function**
(`levenshtein` and `jaroWinkler` are FalkorDB's, not Relate's; APOC is absent), so no template
could match a typo. The bench now runs `find_entity` on the **exact** name; fuzzy spelling is
covered by the BM25 and vector modes, which do match it. `find_entity` now reads 3/3 on found,
rank-1 and openable. The contract is stated in `query.py`, in the chat prompt, and beside the
`CONTAINS` in `templates.py`.

**Three separate bugs sat behind that one 0/3, and only the first was the typo.** Worth knowing,
because each hid the next:

1. The bench fed `drop_letter` into a `CONTAINS` slot — 0 rows by construction.
2. `_trial` looked for a `match == "node"` row in `result["hits"]`, which is the **fulltext
   shape**; `run_cypher_template` returns `rows`. So an exact `Sofia` came back with `count: 1` and still
   scored 0/1.
3. **`run_query` (now `run_cypher_template`) was missing from `ROW_TOOLS` in `chat_viewer.py`.** This was a real app bug, not
   a harness one: a template result with `key: place:sofia` never reached the Viewer's pane, in
   the bench *or* in real chat. A template turn looked like "the tool found nothing" when the
   tool had found the node.

**Still unexplained and worth a look: BM25 `found` < `openable` on every kind** (Product 5/7 vs
6/7, Organization 6/8 vs 8/8). The right row opens in the pane but is not top-ranked or not
recognised as the queried name — a ranking question, not a plumbing one, and it predates these
fixes.

**Entity noise found by the same bench, not yet fixed.** `top_entities` and `thread_entities`
rank junk to the top of a real store: 2026-12-02, `thread_entities` on `telegram:9004711236`
returned `ABC Corp`, `Home Office`, `Bose headphones`, `Qualcomm` (all correct) but
`top_entities` returns `SBIR/STTR`, `• Federal`, `SEC`, `AI` — a bullet from an email signature
and two abbreviations. `AI` exists twice, as a `Place` and an `Organization`. **Owned by the
extraction thread** — see "Extraction noise" below; fixing it there fixes both.

### 5. The embedding problem — decided, not started

Only `Message` carries a vector. Thread, Correspondent and every entity kind have **zero**,
so a node can be found by its name but never ranked by meaning.

**DECIDED** (`Scratch-RelateCypher.md` §2): embed **Correspondents and Threads first**, as a
composed profile string (`"Keiran Armstrong · messenger, whatsapp · 34 threads · last 2026-08-24"`)
in a **new property** beside `emb`. No re-ingest, no overwrite, droppable. Entity profiles
(L3) are deferred to a separate decision.

Two things this does not fix on its own:

- `have a good one` and `got it, thanks.` score 0.74 against any query. `screen_body()` requires a
  noun and a verb and those bodies have both.
- A fixed score threshold does not work — measured, genuine hits score 0.733 on one query and
  noise scores 0.751 on another. Fusing with BM25 by rank (the upgrade above) is the honest
  answer: a noisy vector hit that ranks badly in the keyword list stops winning.

### 6. Relate 1.5.0 — step 1 done, clean

Upgrade 1.0.1 → 1.5.0. **Step 1 is complete** (`Scratch-RelateCypher.md` §4): the full suite
passes on 1.5.0 against a copy of the store, and every probe (vector parameter, fuzzy term,
fused two-search statement, fused search → `MENTIONS` hop) works.

Remaining: pin `relate-db>=1.5,<2` **and `mcp<2`** in `pyproject.toml` (mcp 2.x renames
`FastMCP` → `MCPServer` and our MCP server stops importing). Re-check after the pin:

| Concern | Where | Why it breaks |
|---|---|---|
| `CREATE FULLTEXT INDEX` + `SEARCH ... SCORE` | `tools.ensure_fulltext_index` | Relate-specific DDL |
| `CREATE VECTOR INDEX` + `queryNodes` | `tools.ensure_vector_index` | signature differs from Neo4j |
| `connect()/cursor()/execute()/fetchall()` | `writer.py`, `tools.py` | ~10 call sites |
| `read_only=True` + the 2.75 s retry | `tools._connect()` | 1.5.0 refuses a write under a READ session |
| `flush_embeddings` rewrite | `tools.flush_embeddings` | depends on store layout internals |

### 7. Demonstrate the "three in one" query

The claim to prove on camera: **BM25 + vector + graph traversal in one Cypher statement,
against one store.** Relate's `SEARCH` clause makes this possible; a Neo4j + separate vector
database cannot do it without glue code.

**The query shape is proved on 1.5.0** (fused search → `MENTIONS` → subject returns `Sea-Doo`,
`Scratch-RelateCypher.md` §4). What is left is to make it reachable: one `hybrid_messages`
template so the chat model can choose it, and the search-bar mode to fire it.

- a hybrid query — fulltext for the literal term, vector for the paraphrase, fused by
  reciprocal rank, then a hop to the thread and its correspondent
- the same question answered the old way (two stores, merged in Python) for contrast
- a number: how long the fused query takes vs the two-store path

Docs: `relatedb.ai/docs/guides/cypher/full-text-and-hybrid-search.md` and
`.../reference/cypher/search.md`.

**Correction, 2026-12-02:** the note under §3 saying Relate ships no string-distance function is
only true for `CONTAINS` templates. Full-text fuzzy terms (`dubli~1`) work on both 1.0.1 and
1.5.0, so typo tolerance is a search mode we never turned on — not an engine gap.

### 8. Clarify the advanced queries for any MCP or UI LLM

Two audiences, one problem: a model writing Cypher against this schema gets it wrong in
ways that return **zero rows and no error**.

**Partly done 2026-12-02** (`Scratch-RelateCypher.md` §3): template slots now refuse a key and
report an ambiguous name, and the prompt says "the NAME the Viewer shows, never a key". Still
to do: one sentence in `CYPHER_INSTRUCTION` and the MCP tool description stating the same
convention for the *raw* path — where the template cannot validate, so it documents.

Known traps, all measured:

| Trap | What happens |
|---|---|
| `{name: 'Zoom'}` | entities use `display_name`; zero rows, no error |
| `filter on platform` | `platforms` is a list; filtering on `platform` hides merged nodes |
| `(Thread)-[:MENTIONS]->(e)` | no such edge — go through `Message` |
| a person's name in a body | no `MENTIONS` edge; go `:WITH` → Thread → Message |
| `MATCH (p:Person)` | no `Person` label; it is `:Correspondent` |
| `WHERE e.key = 'organization:abc'` for `ABC Corp` | the key is not a substring of the name; a template slot now refuses it, raw Cypher only reports 0 rows |

What to build: a short "advanced query" section in `kb("graph-schema")` covering the
hybrid-search pattern and the two-hop traversal, written for a model rather than a person.
The existing schema block is accurate but only covers the basics.

---

## Extraction noise — measured 2026-12-02 — **fixed, landed**

**Status: done.** The Place/Organization extraction fixes are in `relate_comms/extract.py` and
`tests/test_extract_places.py`, and the full suite is green (789 passed, 12 skipped). The files
are no longer mid-edit — a later agent may touch them normally.

What landed, in one place:

| Change | Where | Effect |
|---|---|---|
| `_ORG_ONLY` cross-check | `_arbitrate` | A `GPE` span the org list claims becomes an organisation |
| `ORG_DICTIONARY` +~90 names | `extract.py` | The data/infra/AI companies and public bodies `world.ORGS` already knew |
| `MIN_PLACE_CHARS = 3` | span loop | Kills `place:ai`; organisations keep the 2-char floor |
| `_MAIL_UI` | span loop, every kind | `Sent`, `Inbox`, `Drafts`, `Outbox`, `Trash`, `Subject`, `Reply` |
| `ABC Corp` | `ORG_DICTIONARY` | The sample world's fixed cast member, which had no model prior |

**Verified end-to-end:**

```
If you see this in Sent, the fix works   -> []
AI is changing everything                -> []
check your Inbox for the invite          -> []
Cloudera is hiring in Denver             -> [('Cloudera','organization'), ('Denver','place')]
We met in Cape Town about the Fivetran…  -> [('Cape Town','place'), ('Fivetran','organization')]
```

**The store still holds the old nodes.** These fixes apply to new ingests only. `place:cloudera`,
`place:ai`, `place:sent` and the rest are still in `store/graph.rl` until a truncate-and-re-ingest
(or a targeted cleanup pass, not written).

**What the fixes do NOT cover, and why:**

- **The sample world will not show most of this.** `Sent`, `Inbox` and `AI` are not in
  `sample_writer`'s pools — they came from the real mailbox. On a seed-9 ingest only the
  `_ORG_ONLY` path fires, and only when the model guesses `GPE` for a company name.
- **The dictionary is a fallback, not the primary path.** `en_core_web_sm` labels `IBM`, `Oracle`,
  `Zoom` as `ORG` from training data, and `LABEL_KINDS` maps `ORG` straight to organisation with
  no arbitration. `_ORG_ONLY` only fires when the model is *wrong*. That is why the fix is narrow.
- **42 org names in `world.ORGS` are still unclaimed** — `Zoom`, `Neo4j`, `IBM`, `Oracle`, `Redis`,
  `Supabase`, `r/dataisbeautiful` and others. Left deliberately: the model gets the common ones
  right, and adding every sample-world name would turn the dictionary into a fixture list.

---

### The original measurement, kept for reference

Found by querying the live store through MCP, not by reading code. 96 `Place` nodes; **at
least 12 are not places.**

### The signature

Every false positive is a **capitalised single token at the start of a sentence or line**,
labelled `GPE` by `en_core_web_sm`. `_arbitrate()` maps `GPE` → `place` unconditionally
(`LABEL_KINDS`), and `products.decide()` only rescues a name that is in `products.INDEX`.

Confirmed on `place:sent`:

> "If you see this in **Sent**, the fix works"
> "Testing that the fixed imaplib.SEEN constant works and this lands in **Sent** folder."

`Sent` is a mail folder. The model read it as a location because it opens a clause.

### The false positives

| Node | What it is | Why it slipped |
|---|---|---|
| `place:sent` | a mail folder | sentence-initial `GPE` |
| `place:ai` | an abbreviation | 2 chars, sentence-initial |
| `place:graphrag` | a technique | not in `products.INDEX` |
| `place:stardog` | a company | not in `products.INDEX` |
| `place:cloudera` | a company | in `world.ORGS`, not in `products.INDEX` |
| `place:fivetran` | a company | same |
| `place:informatica` | a company | same |
| `place:procore` | a company | same |
| `place:railway` | a company | same |
| `place:stability ai` | a company | same |
| `place:pioneer square labs` | a company | same |
| `place:bay area robotics meetup` | an event | multi-word, no dictionary hit |
| `place:edmonton` | display is `Edmonton 78701` | a city + a ZIP glued together |
| `place:nintenod switch` | a typo of a product | misspelling defeats the index |

Also worth noting: `AI` exists **twice**, as `place:ai` and `organization:ai`. Same word, two
labels, two nodes — the fold never sees them because the keys differ.

### Why the existing guards did not catch these

- **`products.INDEX` is a product catalogue, not an org list.** `Cloudera`, `Fivetran`,
  `Informatica` are in `sample_writer/world.py`'s `ORGS`, but nothing puts them in
  `products.INDEX`, so `decide()` returns no verdict and `GPE` wins by default.
- **`ORG_DICTIONARY` (585) is not consulted for a `GPE` span.** A name the model calls a
  place never gets checked against the org list.
- **`_arbitrate` has no length or shape rule.** A 2-character token and a 40-character
  phrase are treated identically.
- **Nothing checks sentence position.** The strongest signal here — capitalised and
  clause-initial — is exactly what makes the model guess `GPE`.

### Candidate fixes, cheapest first

**1, 2 and 3 are now built — see "Just landed" below.** What remains:

1. ~~**A shape screen at write time.**~~ Done: `MIN_PLACE_CHARS = 3` and `_MAIL_UI`.
2. ~~**Cross-check `GPE` against `ORG_DICTIONARY`.**~~ Done: `_ORG_ONLY` in `_arbitrate`.
3. ~~**A stop-list for mail and UI vocabulary.**~~ Done: `_MAIL_UI`, applied to every kind.
4. **Require a place to be seen twice, or on two platforms.** `Boise`, `Dublin`, `Manchester`
   and `Cape Town` already appear on 2 platforms; every false positive above appears on 1.
   A `min_platforms` gate would be a blunt but effective filter — and it is a decision, not a
   bug fix, because it would also drop a real place mentioned once. **Not built.**

**Still wrong after the fixes, and needing list maintenance rather than code:**

| Node | Why it survives |
|---|---|
| `place:graphrag` | a technique, in neither dictionary |
| `place:stardog` | a company not in `ORG_DICTIONARY` |
| `place:bay area robotics meetup` | an event — now in `ORG_DICTIONARY`, so fixed |
| `place:edmonton` | display is `Edmonton 78701`; the key is right, the display is glued |
| `place:nintenod switch` | a typo defeats every index |

**This is the same class of problem as the `top_entities` noise already recorded in §3** —
`SBIR/STTR`, `• Federal`, `AI`. Fixing it once at write time fixes both.

---

## Just landed — one line each

- **`run_query` is now `run_cypher_template`, clean break.** One word apart from `run_cypher` was
  the root of the pin-dropdown bug and the `ROW_TOOLS` miss; the name now says it runs a
  pre-written query. Wiring, prompt, UI, bench and tests follow.
- **A name slot refuses a key and reports ambiguity.** `organization:abc` is refused with
  `Pass the name you see: 'ABC Corp'`; `ai` is refused as "a Place (54) or an Organization (57)".
  Raw Cypher and MCP are untouched — a program is not a value. The prompt now says "the NAME the
  Viewer shows, never a key" and stays under budget at 1,894.
- **The engine upgrade is proved, not guessed.** Full suite passes on `relate-db` 1.5.0 against a
  copy of the store, and the fused two-search-then-hop statement returns real rows. Pinning is
  now the only remaining step — and `mcp<2` must be pinned with it.
- **A `GPE` the org list claims is now an organisation.** `_arbitrate` consults `_ORG_ONLY`
  before letting `GPE` become a place. Seven companies were sitting as Places — `Cloudera`,
  `Fivetran`, `Informatica`, `Procore`, `Railway`, `Stability AI`, `Pioneer Square Labs` — and
  all seven now resolve to `organization`. A name in BOTH dictionaries stays a place, matching
  the ruler's own precedence, so `London` is untouched.
- **`ORG_DICTIONARY` grew by ~90 names**, mostly the data/infra/AI companies and public bodies
  `sample_writer/world.py` already knew and the extractor did not — which is why the sample
  world produced them as Places in the first place.
- **A place must be 3 characters.** `MIN_PLACE_CHARS`; organisations keep the 2-character
  floor, so `BP`, `ING`, `SAP` survive. Kills `place:ai`, which also existed as
  `organization:ai` — the same two letters minted twice under two keys.
- **Mail-folder vocabulary is filtered, for every kind.** `_MAIL_UI` — `Sent`, `Inbox`,
  `Drafts`, `Outbox`, `Trash`, `Subject`, `Reply` and friends. `Sent` was already caught by
  `_is_not_a_name` on its verb tag; `Inbox` was not, and became `organization:inbox`.
- **A thread title now resolves to its key instead of being refused.** Measured 2026-12-02 07:24:
  the model passed `Eric McLaughlin; 09-01-2025` — the real title minus its `->` — and got a
  refusal, then answered with "I don't have the internal key". The whole title, or a prefix of
  one, is substituted before the query runs; only an ambiguous title is refused.
- **The template picker says what a slot wants.** `thread` needs a key (`telegram:9004711236`),
  which the form never said — the chat model learnt it from a refusal, a person had no refusal.
  Slot tooltips, and a refused template no longer reports itself as a BM25 failure.
- **Chat opens nodes for every model.** The `SHOW:<key>` marker was gated to `qwen3:8b`; the
  4B could copy keys correctly and was never told. Gate removed; the key's shape is checked.
- **Name slots are exact, and the app now says so.** `find_person`/`find_entity` match a real
  spelling or a literal fragment, never a typo — so the chat prompt stopped telling the model
  that typos were fine, and the search bench stopped measuring a dropped letter against a
  template that cannot match one.
- **Template results now reach the Viewer.** The tool (then `run_query`, now
  `run_cypher_template`) was absent from `ROW_TOOLS`, so a template
  returning `key: place:sofia` left the pane empty and read as "the tool found nothing". Found by
  the search bench, which reports through the same `viewer_rows()` the chat trace uses.
- **A bad pin no longer locks the panel.** It was a 400 raised before any model call, so no
  reply came and the UI stayed busy until a browser refresh. Now falls back to `-auto-`.
- **Cypher templates replaced model-written Cypher**, 20 of them, with typed slots.
- **A name routes to the template tool / `find_person`, not fulltext** — BM25 needs the literal string,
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

## HANDOVER Dec 2 2026 2:47pm localtime

Mostly yes — with three things to point at so a fresh agent doesn't re-litigate or get stuck:

1. **Engine version.** Pin `relate-db>=1.5,<2` **and `mcp<2`** in `pyproject.toml` — neither is applied yet. Step 1 is proved clean but nothing is committed to that fact except `Scratch-RelateCypher.md` §4.
2. **What's built vs planned.** The rename and resolver are *in the code and tested* (`Scratch §3`, `HANDOVER` just-landed). The `hybrid_messages` template, the embedding L2 pass, and the `CYPHER_INSTRUCTION`/MCP sentence are **not** — say so, or it'll assume they exist.
3. **The MCP eval has no design yet.** `HANDOVER` §3 says "attack it again" with three bullets, but no harness. The new agent should pick up `tools/search_bench.py` as the pattern — same `viewer_rows()` trick — rather than invent one.

Also flag one live collision: **resolved.** `relate_comms/extract.py` and
`tests/test_extract_places.py` are no longer mid-edit — the extraction fixes landed and the suite
is green. A later agent may touch them normally. See "Extraction noise" above for what changed.

Suggested prompt: *"Read `HANDOVER.md` and `Scratch-RelateCypher.md`. Continue: pin relate-db>=1.5,<2 + mcp<2; build `hybrid_messages`; the L2 embedding pass; then an MCP eval modelled on `tools/search_bench.py`. The rename to `run_cypher_template` and the name resolver are already done. The extraction fixes are also done — `extract.py` and `test_extract_places.py` are free to edit. Note the store still holds the pre-fix Place nodes until a re-ingest."*
