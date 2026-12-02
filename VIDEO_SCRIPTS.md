# VIDEO_SCRIPTS.md — scratchpad

Points to review, not scripts. Film and talk, cut it together later. Order is a flow, not a
structure — skip anything that doesn't earn its place on camera.

**Updated for ver 1.5.0 · 2026-12-02.** The big change since the last pass: the app now runs on
Relate **1.5.0**, and the headline demo changed from "graph + search in one database" to
**"three searches in one query, one call"**. §6c is the new centrepiece. Everything else was
re-checked against the live code; where a number moved, the new one is here.

---

## 1. How Relate got here

- It's a Python package on PyPI called **`relate-db`**. The import name is `relate` — the
  PyPI name `relate` was already taken by an unrelated project, so the package name and the
  import name differ. That trips people up.
  → https://pypi.org/project/relate-db/
- Installed with pip as a dependency of this app. `pyproject.toml` pins it: **`relate-db>=1.5,<2`**,
  so the app can't silently fall back to an old engine.
- It's a **compiled Rust extension**, not pure Python. pip downloads a prebuilt wheel — no
  Rust toolchain, no compiler, nothing to build.
- **Binary vs wheel** — two different things, worth not blurring on camera:
  - **Binary** = the compiled machine-code file inside the package. That's the engine. CPU
    instructions.
  - **Wheel** = the `.whl` zip that carries it, plus a thin Python wrapper and metadata.
- **A wheel contains only its own package.** Dependencies are *listed* in its metadata, not
  bundled. Relate happens to need nothing, which is why ~10 MB really is the whole thing.
- Installed version here: **1.5.0** — the latest, released **2026-12-01**. Say the date: a
  neo4j-branded engine that shipped last *week* is part of the story.
- Wheel is ~10 MB. That's the whole database engine.
- **One line to say:** *"This is Neo4j's new embedded engine. It's a library, not a database
  server."* Everything after this is the evidence for that sentence.

## 2. Where it lives on disk

- A folder in site-packages, like any other library:
  `C:\Users\q1fre\AppData\Local\Programs\Python\Python311\Lib\site-packages\relate\`
- That's it. No service, no install directory, no config file, no data directory.
- The wheel tag is `cp39-abi3-win_amd64` — one binary, Python 3.9 and up.

## 3. What actually starts, and what doesn't

**There is no Relate server.** This is the thing to get right on camera.

- `start.bat` starts **the app**: it opens the browser and serves the UI on `127.0.0.1:8100`.
- Relate is a **library inside that same process**. When the app needs the graph, it calls
  `relate.connect("store/graph.rl")` — a function call, not a network connection.
- So the process tree is one Python process. Not two. Nothing on port 7687.
- `netstat -ano | findstr 7687` returns nothing. **Say what would normally be there:** 7687
  is Neo4j's Bolt port — the port a Neo4j driver connects to. Memgraph uses it too. The
  command only proves something if the viewer knows that. (For contrast: FalkorDB would be
  6379, Redis's port, since it's a Redis module.)
  → https://neo4j.com/docs/operations-manual/current/configuration/ports/
- **A nice 1.5.0 line:** Relate *can* serve over Bolt — `relate serve --bolt 7687` — but this
  app doesn't. The port exists; we just don't open it. That's the difference between "can't"
  and "don't need to". (1.5.0 also started **refusing writes over a read-only Bolt session**,
  the way Neo4j does.)
  → https://relatedb.ai/docs/guides/serve/bolt.md

**The files that matter:**

| File | What it does |
|---|---|
| `start.bat` | starts the app (self-check → UI build → uvicorn on 8100) |
| `app/main.py` | the FastAPI app; imports the routers |
| `relate_comms/writer.py` → `connect()` | the one place that opens the store for writing |
| `relate_comms/tools.py` → `_session()` | opens it read-only for every query, with a retry loop |
| `relate_comms/paths.py` → `store_path()` | resolves `store/graph.rl` |

- `writer.connect()` does three things: makes the parent folder, calls `relate.connect(path)`,
  then runs the schema DDL (`CREATE` constraints/indexes) on first open.
- Query paths open `read_only=True` and retry for ~2.75 s because **a reader also takes a
  lock** — an ingest holds the store for its whole duration.

## 3.5. The three layers — who talks to whom

This is the thing a non-coder viewer will misread if you skip it. Three layers, three
languages, and each one only talks to the one next to it.

| Layer | Language | Job | Port |
|---|---|---|---|
| `app.js` | JavaScript, in the browser | draws the UI, sends HTTP requests | — |
| uvicorn + FastAPI | Python | receives those requests, calls the tools | 8100 |
| Relate | Rust, in-process | stores the graph, answers Cypher | none |

- **`app.js` calls endpoints — it does not define them.** The routes live in
  `app/routers/*.py`. The browser never sees a Python file; the two sides meet only over HTTP.
- The receptionist / filing cabinet split: uvicorn takes the request, Relate answers the
  query. Relate never touches the network.
- **`app.js` is mostly React.** It's one bundled file: your code plus React, lucide icons and
  cytoscape, concatenated. That's what a bundle *is* — a better explanation than any
  definition, and a good 10 seconds of camera time.
- The chain in one line: **`app.js` draws and asks → uvicorn answers → Relate stores.**

## 4. The file and the RAM — two different things

This is the bit that got muddled last time. Both statements are true.

- **The file is the durable record.** `store/graph.rl` — WAL plus Parquet checkpoints inside
  it. Close the app, the graph is still there.
- **The graph is in memory while it's open.** Relate is an in-process engine — it loads the
  graph to traverse it. RAM use is a multiple of the file size, not the file size.
- So: the file is the backup, the RAM is the working set.
- The real limit is the ceiling, not safety: a graph that won't fit in available RAM can't be
  opened. At this size that's not a concern. At 50 million messages it would be.
  → https://relatedb.ai/docs/reference/limitations.md ("Whole graph held in memory")
  → https://relatedb.ai/docs/guides/operate/sizing-and-memory.md
- `relate.connect(":memory:")` also exists — a store that's gone when the process exits. This
  app doesn't use it.

**What's actually in the file:**

- Messages, plus their vectors, plus the people and the threads.
- The vectors are most of the file. The graph itself is small.
- The file also grows with re-ingests — append-only, no compaction. `flush_embeddings` rewrites
  it clean: **64.7 MB → 3.6 MB in 1.9 s**, node and edge counts unchanged.
- **Say this in 1.5.0 terms:** the engine now stores vectors **packed**, which made vector
  workloads use **~45% less memory** and vector search **~2× faster** — with identical results.
  Our store is too small to show the number, so say it's the engine's, not ours.
  → https://relatedb.ai/docs/reference/changelog/#150

## 5. Windows, Mac, Linux

- **Yes to all three.** PyPI publishes wheels for:
  - Windows x86-64
  - macOS x86_64 and arm64 (Apple Silicon)
  - aarch64 Linux (64-bit ARM)
- Python 3.9+ on every platform. One `abi3` wheel per platform, so it doesn't need rebuilding
  per Python version.
- **The engine** is portable. **The app's launcher is not:** `start.bat` is Windows batch.
  On Mac/Linux you'd run `python -m app` directly, and the self-check + UI build would need a
  shell script instead. That's a small piece of work, not a port.
- Everything else — the adapters, the pipeline, the tools, the MCP server — is plain Python
  and OS-independent.
- **Version numbers you can say out loud, no hedging:** 1.5.0 is on PyPI; the version number
  only ever *rises*. Don't say "extremely new" and then quote a version from a week ago.

## 6. What the app does with it

- Seven adapters read export files → normalised `Message` objects.
- Resolve → scrub → write. The write is batched `UNWIND`, 500 rows at a time, every statement
  a `MERGE` on a stable key.
- Then `link.py` runs once: union-find over phone / email / name / fuzzy, folding the same
  person across platforms.
- Then verify, then optionally prune the spool.
- **No LLM in that path.** The graph builds with zero model calls. Enrichment is a separate
  opt-in pass. (Say it twice; it's the awkward-but-good bit.)

## 6b. Why Python, and why FastAPI followed

Every technical viewer will ask "why not just do it in JS?" Have the answer ready — it's
concrete, and it's about libraries, not taste.

- **`libpff-python` reads `.pst` files.** There is no serious JS equivalent. If Outlook
  support is a requirement, the language is already decided.
- spaCy for entity extraction, rapidfuzz for fuzzy name matching — both Python-first.
- `zipfile`, `email`, `imaplib`, `xml.etree` all ship with Python's standard library. A JS
  version needs a package for each, and each package is a supply-chain decision.
- **FastAPI followed from Python, not the other way round.** Once the ingest is Python, the
  web layer has to be Python too — otherwise two runtimes and a message queue for no benefit.
- FastAPI over Flask or Django: Pydantic models validate the ingest's own types for free;
  async handles the long-running job the UI polls; `/docs` comes free; Django's ORM, admin
  and migrations are all dead weight here.
- **The honest bit:** the choice was defensible but not inevitable. A Node ingest with a
  Python subprocess just for `.pst` would also work. What made Python win is that one
  language covers all seven formats *and* the web layer.

---

## 6c. THE 1.5.0 DEMO — three searches, one statement, one call

**This is the clip.** If the whole video is five minutes, this is ninety seconds of it. The
previous version of this doc said "graph traversal and semantic search are the same query".
True, but abstract. The new, harder, filmable claim is **recall**: two search methods, each
blind to what the other finds, merged *inside the engine* by rank.

### The one-sentence setup

- Keyword search finds the exact word and misses the paraphrase. Semantic search finds the
  meaning and misses the exact name. **Either alone is half-answering.** Fusing them gives
  you recall neither had — and in Relate 1.5.0, that fusion is **one Cypher statement against
  one store**, no glue code.
  → https://relatedb.ai/docs/guides/cypher/full-text-and-hybrid-search.md

### What to run on camera (this is scripted, don't improvise)

```bash
python -m tools.hybrid_demo                  # defaults to "car service"
python -m tools.hybrid_demo --query "payment run"
```

It prints three tables, side by side: **BM25 only**, **vector only**, and **fused (RRF) + a
graph hop**, then the counts that make the point. Read the bottom block aloud:

- `fused rows found by BOTH lists` — where the two searches agreed (the strong hits)
- `found by keywords alone` / `found by meaning alone` — the rows **one search would have
  missed entirely**
- `one statement: N ms` vs `two stores + merge: M ms of queries, plus the merge`

### Why `car service` and not `payment run` — say this, it's the honest bit

- Measured on the sample store: `car service` has **zero overlap** between the two lists.
  Keyword search finds the literal words; semantic search finds the message about
  *getting the car fixed* worded differently. Neither list knows about the other.
- `payment run` returns **the same rows from both lists** (5 of 5). Fusion then looks like a
  no-op on camera — a much weaker clip. **Don't use it as the hero query.**
- This is the difference between a demo that proves something and a demo that looks clever.

### What "RRF" means, in camera words

- Reciprocal Rank Fusion. Don't define the formula; say the *behaviour*:
  *"Each list hands out 1st, 2nd, 3rd… A message that ranks well on **both** lists scores
  higher than one that only one list loves. The `60` in the code is a damping constant that
  stops one noisy list from shouting over the other."*
- The payoff line: **"A message found by keywords *and* by meaning beats a message that only
  one search liked."**

### The graph hop is the third search

- The fused statement doesn't stop at the messages — it walks `(m)-[:IN]->(Thread)` and out
  to the person. So one statement answers: *which of my conversations are about this, who
  was it with, and what did it say*.
- This is the bit a Neo4j + Pinecone setup cannot do without a second round trip and a merge
  in Python. Show the hop, then say: **"Two databases and a script, or one statement."**

### The same thing through the model (proves a small model can use it)

- `hybrid_messages` is **template number 21** — the RRF statement, pre-written and probed,
  exposed as a template the model can *choose* by id.
- Why it exists: a 4B model asked to *write* this Cypher fused it wrong and returned 0 rows
  with **no error**. A template it picks can't be written wrong. **"The engine's clever bit
  is offered to the model as a checkbox, not as homework."**
- In the UI the search bar has **three modes — `search`, `vector`, `cypher`** — plus a
  template picker in Cypher mode. **Honest status:** hybrid is reached through the chat and
  the Cypher picker, not yet a fourth `hybrid` radio button. Film it from the chat's tool
  trace, or from `run_cypher`. Say "it's a template you can run" — don't point at a button
  that isn't there.

### Fuzzy names — the other half of "don't trust the model on camera"

- Each template's name slot is a literal match (`CONTAINS`), so a near-miss returns 0 rows
  and **no error** — the silent trap.
- 1.5.0 work: the resolver now runs a **full-text fuzzy term (`~1`)** when the literal match
  fails. `Callum Martnez` → finds `callum martinez`. Genuinely far off (`Sofya`) → **refuses
  and says what was close**, rather than guessing. A tie between two names → refuses, lists
  both.
- **"We'd rather refuse than confidently answer about the wrong person."** Great line for the
  trust section.
- Two traps: a name must be bound **lower-cased**; and *one index per label* because
  `FOR (n:Place|Organization|Product)` silently builds an index over nothing.

### What 1.5.0 gave us, in plain English (pick two or three)

1. **`relate import`** — a CSV or Parquet file becomes a store in one streaming pass, no
   ingest code. (Their demo: a 78-million-node dump in ~7 minutes.)
2. **Packed vectors** — ~45% less memory, vector search ~2× faster. Same answers.
3. **A statement timeout** — a bad raw query on a served store gets cut off, not hung.
4. **`GRAPH COUNTS`** served by the engine — cheap counts without traversing.
5. **`PROFILE` of a vector search** shows its own counters — "here's what the engine did".
6. **Fuzzy/wildcard/boost in full-text** (`test*`, `replay~`, `wal^3`) — typo tolerance we
   can now use.

---

## 7. Why Relate and not a Neo4j server

- The obvious build is Neo4j: JVM, server, port, password, container — to query a few
  thousand of your own messages on a laptop.
- Relate is **the same family of engine from the same company**, embedded. `relate.connect(path)`
  and you're querying. Neo4j Inc. launched it; the code is Apache-2.0, in Rust.
- **Cypher 25**, the real dialect — `MATCH`, `UNWIND`, `MERGE`, `CALL {}`, subqueries.
- **Vector and full-text indexes are native.** `CREATE VECTOR INDEX`, `CREATE FULLTEXT INDEX`.
  Both used here — and the `SEARCH … SCORE` clause is the same one Neo4j speaks, which is why
  the hybrid statement reads like Neo4j Cypher.
- The important one: **keyword search, semantic search and graph traversal are one statement,
  one store.** No second database to sync, no glue code merging result sets.
  → https://relatedb.ai/docs/reference/cypher/search.md
- Measured here: ~7,000 messages/sec on batched `UNWIND` writes; ~1,500 bytes per message
  on disk before vectors.

## 8. Why a graph and not SQL

- The structure is already in the export files: sender, recipient, reply-to, thread. It's
  explicit, not inferred.
- "Who did I discuss Madrid with, on more than one platform" is a two-hop traversal. In SQL
  it's seven tables, seven UNIONs, a self-join, and a GROUP BY you'll get wrong.
- In Cypher it's one pattern.
- The store holds **facts, not summaries**. `(message)-[:IN]->(thread)`,
  `(message)-[:MENTIONS]->(entity)`. "This thread is about the Meta Dev Group" is computed at
  read time, never stored.

## 9. Identity resolution — the demo

- Same person, three platforms, three spellings: a phone number on Telegram, an email address
  in mail, a shortened name on WhatsApp.
- Three `Correspondent` nodes as far as each app is concerned.
- `link.py` folds them. The node gets `:Merged` and a `platforms` list.
- On the canvas: grey glyph = merged, orange halo = folded across platforms.
- Query it: `MATCH (t:Thread)-[:WITH]->(c:Correspondent:Merged) RETURN c.display_name,
  c.platforms, count(DISTINCT t)`.
- `platforms` is a list, not a string. Filtering on `platform` hides a merged node — that's a
  real trap in this schema. (Show it; it's a good 20 seconds of "why bother".)

## 10. Portability — what moves and what doesn't

- **Data moves.** The triple model is what every property-graph engine accepts. Neo4j,
  Memgraph, Kùzu, FalkorDB all read it.
- **The writer doesn't, as written.** It's Cypher 25 against Relate's embedded API.
- The whole database surface is ~10 call sites in `writer.py` and `tools.py`:
  `connect()`, `cursor()`, `execute()`, `fetchall()`.
- The only genuinely Relate-specific pieces are the two index functions:
  - `CREATE FULLTEXT INDEX` + `SEARCH ... SCORE` (Neo4j reads the shape; procedures differ in
    places)
  - `CREATE VECTOR INDEX` + `SEARCH … VECTOR INDEX` (Neo4j's `queryNodes` signature differs)
- **The new honest answer:** the hybrid statement is **portable Cypher** — same `MATCH`,
  `SEARCH`, `UNWIND`, `UNION ALL`. A different engine would need different index DDL, but
  the fusion logic is the language, not the vendor.
  → https://relatedb.ai/docs/reference/cypher/differences-from-neo4j.md
  → https://relatedb.ai/docs/guides/migrate/from-neo4j.md
- And the direction runs both ways: **`relate pull`** brings a subgraph in from Neo4j/Aura,
  **`relate push`** sends results back — so "move off later" is a copy, not a rewrite.
- So: a weekend, not a rewrite. And the cost of being wrong is one file and one module.

## 11. FalkorDB, specifically

- The other obvious target. Speaks openCypher and Bolt, so existing Neo4j drivers work.
- **It is not embedded.** It's a Redis module — you load it into a Redis server. FalkorDBLite
  spawns and manages that server for you, but there's still a server process.
- Different bet: it stores adjacency as sparse matrices and runs traversals as GraphBLAS
  linear algebra. Very good at wide, batched traversals.
  → https://docs.falkordb.com/design
- Worse at being a file you can copy. That's the tradeoff, stated plainly.
  → https://docs.falkordb.com/operations/falkordblite/falkordblite-py
- Relate is the odd one out here, and that's the point: **a file, not a server.**

## 12. Numbers worth putting on screen

Current, verified on 1.5.0:

- **Engine: `relate-db` 1.5.0**, released 2026-12-01.
- **Test suite: 810 passed, 12 skipped, 0 failed** — the whole app, on 1.5.0.
- **Hybrid demo: 533 ms** for the fused statement vs **975 ms** for the two separate queries
  *plus* a merge to do after. Same store, same data.
- **`car service`**: 2 rows by keywords, 5 by meaning, **zero overlap** — 7 rows' worth of
  recall from a 5-row window.
- **~7,000 msg/s** on batched `UNWIND` writes; **~1,500 bytes per message** on disk (before
  vectors).
- **`flush_embeddings`** — 64.7 MB → 3.6 MB in 1.9 s, counts unchanged.
- **Delta ingest** — 3,049 written on run 1, then 146 written / 2,749 skipped on run 2.
- **Weekly refresh** — 25.7 s full re-process vs 2.6 s for only new mail.
- **Profile vectors**: 168 correspondents + 191 threads + 42 entities embedded by one pass,
  into their own property (`emb_profile`) beside the message vectors.
- **`netstat -ano | findstr 7687`** — nothing.

## 13. Things to check before filming

**Must not say (the corrections that matter):**

- **Say "no Relate server", not "no server".** There's no *database* server; there is an app
  server on 8100. Don't let the two blur.
- **Don't call FalkorDB embedded.** It's a Redis module.
- **Don't say "scales to millions."** The graph has to fit in RAM.
- **Don't say "AI-powered."** The graph builds with zero LLM calls — that's the selling
  point. The model is a *lens* over a deterministic graph, not its author.
- **Don't say "production ready."** Working prototype, and the README says so.
- **Don't say the browser talks to the database.** It talks to uvicorn; uvicorn talks to
  Relate. Three layers, two hops.
- **Don't say `app.js` contains the endpoints.** It contains the *calls* to them.
- **Don't say "compiled" about `app.js`.** It's *bundled* — concatenated and packaged, no
  machine code. Compiling is what happened to Relate's Rust, on Neo4j's machines, not yours.
- **`relate` vs `relate-db`** — if you show the install, show the right package name.
- **Don't point at a `hybrid` radio button.** The UI has search / vector / cypher. Hybrid is a
  template and a demo script.

**Run before you press record:**

- `python -m tools.hybrid_demo` — must print **non-zero "found by both lists"**; if it's
  zero, the query has no overlap and the clip is dead.
- `python -m tools.hybrid_demo --query "car service"` — the hero query, zero leg overlap.
- `python -m pytest -m ""` — say the suite number (810 passed / 12 skipped), not "the tests pass".
- `python tools/verify_relate.py` — prints the engine version and proves it opens a store on
  this box. Good 15 seconds of "it's installed, here's the version".
- `store/graph.rl` opens clean. **If it throws the `.cypherlite/schema` "differs from the
  checkpoint" error, delete the `.cypherlite/` engine folder and let the next checkpoint
  regenerate it** — a stale schema mirror left over from the 1.0.1 upgrade. (Seen on this
  machine; fix before, not on camera.)
- `GET /api/embed/status` (or `embed_status`) — message vectors present, or vector/hybrid
  can't run at all.

**The model, honestly:**

- **The AI chat is the least proven part.** Works on `qwen3.5:4b` here, not reliably elsewhere.
  The 07:24 test showed a small model leaking its reasoning into the reply. Don't show an
  open-ended chat answer as if it's polished — show the **tool trace** beside it. That's the
  honest demo and the more impressive one.
- **The chat's rows are per-thread, not per-message.** The model is told a hit is one Message
  and where its thread lives (`thread_key`, `chat_id`, `mentions`), but the Viewer still
  collapses to one row per thread. Expect the model to say *"one exchange with X"* — it is
  not hiding the rest, it's reading a summary view.

**The engineering, on camera:**

- **Two silent-wrong-answer traps are live and pinned by tests:**
  1. A `}}` outside an f-string is one `}` — the vector-index DDL was one brace short for the
     life of the feature, swallowed by a bare `except: pass`, so the profile indexes **never
     existed** and every search against them returned nothing while claiming success.
  2. `CREATE FULLTEXT INDEX … FOR (n:Place|Organization|Product)` is **accepted and builds an
     index over nothing** — it's one index per label.
  Both are good stories for "why does the code have so many comments" — a swallow hides the
  fix, not the fault.

**The honesty ledger — what's built but not yet wired:**

- **L3 entity profiles are embedded but not queried yet.** The `emb_profile` vectors on
  places/orgs/products exist (42 entities); no search reads that index today. So: **an entity
  is reachable by its *name*, not yet by its *meaning*.** Say "the vectors are staged; the
  query that uses them is next", or don't mention L3 on camera. Don't imply "what cars do I
  talk about" works.
- **Hybrid isn't a UI mode yet.** It's `hybrid_messages` (template 21) and
  `tools.hybrid_demo`. Fine — the template is the demonstration.

---

## 14. Sources — one URL per claim

Every claim above, with the page that says it. Relate's docs serve plain markdown: add `.md`
to any page URL, or read the index at https://relatedb.ai/docs/llms.txt.

### Relate — the engine

| Claim | Source |
|---|---|
| Package is `relate-db`, import is `relate` | https://pypi.org/project/relate-db/ |
| 1.5.0 released 2026-12-01; everything since 1.4.0 | https://relatedb.ai/docs/reference/changelog/#150 |
| Repo, license (Apache-2.0), Rust, Cypher 25 | https://github.com/relatedb/relate |
| Neo4j Inc. announces Relate | https://neo4j.com/blog/news/meet-relate-by-neo4j-an-embedded-database-for-ai-agents |
| Docs home | https://relatedb.ai/docs |
| Embedded, in-process, no server | https://relatedb.ai/docs/concepts/architecture.md |
| Store layouts: `:memory:`, directory, one `.rl` file | https://relatedb.ai/docs/guides/storage/choose-a-store-layout.md |
| WAL + Parquet checkpoints inside the file | https://relatedb.ai/docs/reference/storage/formats.md |
| **Whole graph held in memory** | https://relatedb.ai/docs/reference/limitations.md |
| Sizing a store and its memory | https://relatedb.ai/docs/guides/operate/sizing-and-memory.md |
| Backup is a file copy (`relate clone`) | https://relatedb.ai/docs/guides/storage/backup-and-restore.md |
| One writer per store; readers take a lock | https://relatedb.ai/docs/guides/operate/two-processes-one-store.md |
| Python API (`connect`, `cursor`, `execute`) | https://relatedb.ai/docs/reference/api/python.md |
| Python quickstart | https://relatedb.ai/docs/get-started/python.md |
| Platforms and artifacts | https://relatedb.ai/docs/reference/project.md |
| Where Relate fits, and where it doesn't | https://relatedb.ai/docs/concepts/where-relate-fits.md |

### Relate — 1.5.0 specifically

| Claim | Source |
|---|---|
| `relate import` — CSV/Parquet → store, one pass | https://relatedb.ai/docs/reference/changelog/#150 |
| Packed vectors: ~45% less memory, ~2× faster search | https://relatedb.ai/docs/reference/changelog/#150 |
| Statement timeout (1.4.0) | https://relatedb.ai/docs/reference/changelog/#140 |
| `GRAPH COUNTS` served by the engine (1.4.0) | https://relatedb.ai/docs/reference/changelog/#140 |
| `PROFILE` of a vector `SEARCH` reports its counters | https://relatedb.ai/docs/reference/changelog/#150 |
| A write under a Bolt READ session is refused | https://relatedb.ai/docs/reference/changelog/#150 |
| **Write a stream to the default port** — `relate serve --bolt` | https://relatedb.ai/docs/guides/serve/bolt.md |

### Relate — Cypher and search

| Claim | Source |
|---|---|
| Cypher 25 dialect, openCypher floor | https://relatedb.ai/docs/concepts/cypher-dialect.md |
| Where Relate's Cypher differs from Neo4j | https://relatedb.ai/docs/reference/cypher/differences-from-neo4j.md |
| Vector + fulltext index DDL, `SEARCH` clause | https://relatedb.ai/docs/reference/cypher/search.md |
| Vector search guide | https://relatedb.ai/docs/guides/cypher/vector-search.md |
| **Full-text + hybrid search in one query, with RRF** | https://relatedb.ai/docs/guides/cypher/full-text-and-hybrid-search.md |
| Fuzzy / wildcard / boost terms (`~1`, `test*`, `wal^3`) | https://relatedb.ai/docs/reference/cypher/search.md |
| `COMBINE … USING WRRF` (preview — do **not** build on it) | https://relatedb.ai/docs/reference/cypher/search.md |

### Relate — portability

| Claim | Source |
|---|---|
| Migrating a Neo4j workload to Relate | https://relatedb.ai/docs/guides/migrate/from-neo4j.md |
| `relate pull` — Neo4j/Aura → local | https://relatedb.ai/docs/guides/neo4j/pull-from-neo4j.md |
| `relate push` — local → Neo4j/Aura | https://relatedb.ai/docs/guides/neo4j/push-to-neo4j.md |
| `relate serve` over Bolt (the server you don't run) | https://relatedb.ai/docs/guides/serve/bolt.md |

### Neo4j

| Claim | Source |
|---|---|
| **7687 is the Bolt port** (7474 HTTP, 7473 HTTPS) | https://neo4j.com/docs/operations-manual/current/configuration/ports/ |
| `CREATE VECTOR INDEX` + `SEARCH` clause | https://neo4j.com/docs/cypher-manual/current/indexes/semantic-indexes/vector-indexes/ |
| Full-text index procedures | https://neo4j.com/docs/cypher-manual/current/indexes/semantic-indexes/full-text-indexes/ |

### FalkorDB

| Claim | Source |
|---|---|
| Sparse matrices + GraphBLAS traversal | https://docs.falkordb.com/design |
| It's a Redis module | https://github.com/FalkorDB/FalkorDB |
| FalkorDBLite manages a Redis server for you | https://docs.falkordb.com/operations/falkordblite/falkordblite-py |

### This repo

| Claim | Source |
|---|---|
| Status board, 810 tests on 1.5.0, the hybrid demo numbers | `HANDOVER.md` |
| Hybrid template (`hybrid_messages`, #21) and its shape | `relate_comms/templates.py` |
| Fuzzy resolver (`_nearest_name`, `~1`), key-vs-name refusal | `relate_comms/query.py` |
| `hybrid_demo`, and why `car service` has zero overlap | `tools/hybrid_demo.py` |
| Profile embeddings: one index per label, `emb_profile` | `relate_comms/tools.py` (`PROFILE_INDEXES`, `embed_profiles`) |
| Pipeline, invariants, Relate API surface | `TECHREADME.md` §9 |
| Porting table, the two index functions | `SETUP.md` §6 |
| Schema, `display_name` vs `name` trap | `SCHEMA.md` §1 |
