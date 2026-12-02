# VIDEO_SCRIPTS.md — scratchpad

Points to review, not scripts. Film and talk, cut it together later. Order is a flow, not a
structure — skip anything that doesn't earn its place on camera.

---

## 1. How Relate got here

- It's a Python package on PyPI called **`relate-db`**. The import name is `relate` — the
  PyPI name `relate` was already taken by an unrelated project, so the package name and the
  import name differ. That trips people up.
  → https://pypi.org/project/relate-db/
- Installed with pip, as a dependency of this app: `pip install -e ".[app]"` pulls it in.
  `pyproject.toml` lists it as a plain `dependencies = ["relate"]`.
- It's a **compiled Rust extension**, not pure Python. pip downloads a prebuilt wheel — no
  Rust toolchain, no compiler, nothing to build.
- **Binary vs wheel** — two different things, worth not blurring on camera:
  - **Binary** = the compiled machine-code file inside the package (`relate/_relate.pyd`).
    That's the engine. CPU instructions.
  - **Wheel** = the `.whl` zip that carries it, plus a thin Python wrapper and metadata.
    The crate the engine ships in.
- **A wheel contains only its own package.** Dependencies are *listed* in its metadata, not
  bundled. Relate happens to need nothing, which is why 10 MB really is the whole thing.
- Installed version here: **1.0.1**. Latest on PyPI: **1.5.0**. Worth showing both — the app
  works on 1.0.1 and the engine is moving fast.
- Wheel is ~10 MB. That's the whole database engine.

## 2. Where it lives on disk

- `C:\Users\q1fre\AppData\Local\Programs\Python\Python311\Lib\site-packages\relate\`
- That's it. It's a folder in site-packages like any other library. No service, no install
  directory, no config file, no data directory.
- The wheel tag is `cp39-abi3-win_amd64` — one binary, Python 3.9 and up.

## 3. What actually starts, and what doesn't

**There is no Relate server.** This is the thing to get right on camera.

- `start.bat` starts **the app**: `python -m app --port 8100`. That's uvicorn serving the UI
  on `127.0.0.1:8100`.
- Relate is a **library inside that same process**. When the app needs the graph, it calls
  `relate.connect("store/graph.rl")` — a function call, not a network connection.
- So the process tree is one Python process. Not two. Nothing on port 7687.
- `netstat -ano | findstr 7687` returns nothing. **Say what would normally be there:** 7687
  is Neo4j's Bolt port — the port a Neo4j driver connects to. Memgraph uses it too. The
  command only proves something if the viewer knows that. (For contrast: FalkorDB would be
  6379, Redis's port, since it's a Redis module.)
  → https://neo4j.com/docs/operations-manual/current/configuration/ports/

**The files that matter:**

| File | What it does |
|---|---|
| `start.bat` | starts the app (self-check → UI build → uvicorn on 8100) |
| `app/main.py` | the FastAPI app; imports the routers |
| `relate_comms/writer.py` → `connect()` | the one place that opens the store for writing |
| `relate_comms/tools.py` → `_connect()` | opens it read-only for every query, with a retry loop |
| `relate_comms/paths.py` → `store_path()` | resolves `store/graph.rl` |

- `writer.connect()` does three things: makes the parent folder, calls `relate.connect(path)`,
  then runs the schema DDL (`CREATE` constraints/indexes) on first open.
- `tools._connect()` opens `read_only=True`. It retries for ~2.75 s because **a reader also
  takes a lock** — an ingest holds the store for its whole duration.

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
- **`app.js` is ~70% React.** Of ~20,000 lines, roughly 14,000 are React itself (lines 34–481
  and 966–14505), plus lucide icons and cytoscape. That's what a bundle *is* — your code plus
  every dependency, concatenated into one file the browser loads with a single `<script>` tag.
  A better explanation than any definition.
- The chain in one line: **`app.js` draws and asks → uvicorn answers → Relate stores.**

## 4. The file and the RAM — two different things

This is the bit that got muddled last time. Both statements are true.

- **The file is the durable record.** `store/graph.rl`, 44.4 MB right now. Write-ahead log
  plus Parquet checkpoints inside it. Close the app, the graph is still there.
- **The graph is in memory while it's open.** Relate is an in-process engine — it loads the
  graph to traverse it. RAM use is a multiple of the file size, not the file size.
- So: the file is the backup, the RAM is the working set.
- The real limit is the ceiling, not safety: a graph that won't fit in available RAM can't be
  opened. At 44 MB that's not a concern. At 50 million messages it would be.
  → https://relatedb.ai/docs/reference/limitations.md ("Whole graph held in memory")
  → https://relatedb.ai/docs/guides/operate/sizing-and-memory.md
- `relate.connect(":memory:")` also exists — a store that's gone when the process exits. This
  app doesn't use it.

**What's actually in those 44 MB:**

- 2,034 messages, 1,407 embedded with `embeddinggemma`.
- The vectors are most of the file. The graph itself is small.
- The file also grows with re-ingests — append-only, no compaction. `flush_embeddings`
  rewrites it clean: 64.7 MB → 3.6 MB in 1.9 s, node and edge counts unchanged.

## 5. Windows, Mac, Linux

- **Yes to all three.** PyPI publishes wheels for:
  - Windows x86-64
  - macOS x86_64 and arm64 (Apple Silicon)
  - Linux x86_64 and aarch64
- Python 3.9+ on every platform. One `abi3` wheel per platform, so it doesn't need rebuilding
  per Python version.
- The **engine** is portable. The **app's launcher** is not: `start.bat` is Windows batch.
  On Mac/Linux you'd run `python -m app` directly, and the self-check + UI build would need a
  shell script instead. That's a small piece of work, not a port.
- Everything else — the adapters, the pipeline, the tools, the MCP server — is plain Python
  and OS-independent.

## 6. What the app does with it

- Seven adapters read export files → normalised `Message` objects.
- Resolve → scrub → write. The write is batched `UNWIND`, 500 rows at a time, every statement
  a `MERGE` on a stable key.
- Then `link.py` runs once: union-find over phone / email / name / fuzzy, folding the same
  person across platforms.
- Then verify, then optionally prune the spool.
- **No LLM in that path.** The graph builds with zero model calls. Enrichment is a separate
  opt-in pass.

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

## 7. Why Relate and not a Neo4j server

- The obvious build is Neo4j: JVM, server, port, password, container — to query 2,000 of your
  own messages on a laptop.
- Relate is the same engine family, embedded. `relate.connect(path)` and you're querying.
- **Cypher 25**, the real dialect — `MATCH`, `UNWIND`, `MERGE`, `CALL {}`, subqueries.
- **Vector and fulltext indexes are native.** `CREATE VECTOR INDEX`, `CREATE FULLTEXT INDEX`.
  Both used here.
- The important one: **graph traversal and semantic search are the same query, same store.**
  No second database to sync, no glue code merging two result sets.
  → https://relatedb.ai/docs/reference/cypher/search.md
  → https://relatedb.ai/docs/guides/cypher/full-text-and-hybrid-search.md
- Measured here: ~7,000 messages/sec on batched `UNWIND`; ~1,500 bytes per message on disk.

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
  real trap in this schema.

## 10. Portability — what moves and what doesn't

- **Data moves.** The triple model is what every property-graph engine accepts. Neo4j,
  Memgraph, Kùzu, FalkorDB all read it.
- **The writer doesn't.** It's Cypher 25 against Relate's embedded API.
- The whole database surface is ~10 call sites in `writer.py` and `tools.py`:
  `connect()`, `cursor()`, `execute()`, `fetchall()`.
- The only genuinely Relate-specific pieces are the two index functions:
  - `CREATE FULLTEXT INDEX` + `SEARCH ... SCORE` → Neo4j uses full-text procedures
  - `CREATE VECTOR INDEX` + `queryNodes` → Neo4j's signature differs
- Everything else is `MATCH ... WHERE ... RETURN` and `UNWIND`, which Neo4j accepts as written.
  → https://relatedb.ai/docs/reference/cypher/differences-from-neo4j.md
  → https://relatedb.ai/docs/guides/migrate/from-neo4j.md
  → https://neo4j.com/docs/cypher-manual/current/indexes/semantic-indexes/vector-indexes/
- So: a weekend, not a rewrite. And the cost of being wrong is one file and one module.

## 11. FalkorDB, specifically

- The other obvious target. Speaks openCypher and Bolt, so existing Neo4j drivers work.
- **It is not embedded.** It's a Redis module — you load it into a Redis server. FalkorDBLite
  spawns and manages that server for you, but there's still a server process.
- Different bet: it stores adjacency as sparse matrices and runs traversals as GraphBLAS
  linear algebra. Very good at wide, batched traversals.
  → https://docs.falkordb.com/design
- Worse at being a file you can copy. That's the tradeoff, stated plainly.
  → https://docs.falkordb.com/operations/falkordblite/falkordblite-py ("embedded Redis
  server ... automatically installed, configured, and managed" — a managed server, not a
  library call)
- Relate can also pull a subgraph from Neo4j or Aura and push results back — so the migration
  path runs both ways.
  → https://relatedb.ai/docs/guides/neo4j/pull-from-neo4j.md
  → https://relatedb.ai/docs/guides/neo4j/push-to-neo4j.md

## 12. Numbers worth putting on screen

- `store/graph.rl` — 44.4 MB, 2,034 messages, 1,407 embedded.
- ~7,000 msg/s on batched `UNWIND` writes.
- ~1,500 bytes per message on disk (before vectors).
- `flush_embeddings` — 64.7 MB → 3.6 MB in 1.9 s.
- Delta ingest — 3,049 written on run 1, then 146 written / 2,749 skipped on run 2.
- Weekly refresh — 25.7 s full re-process vs 2.6 s for only new mail.
- Test suite — 690 passed, 10 skipped.
- `netstat -ano | findstr 7687` — nothing.

## 13. Things to check before filming

- **Say "no server" carefully.** There is no Relate server. There *is* an app server on 8100.
  Don't let the two blur.
- **Don't call FalkorDB embedded.** It's a Redis module.
- **Don't say "scales to millions."** The graph has to fit in RAM.
- **Don't say "AI-powered."** The graph builds with zero LLM calls — that's the selling point.
- **Don't say "production ready."** Working prototype, and the README says so.
- **The AI chat is the least proven part.** Works on `qwen3.5:4b` here, not reliably elsewhere.
- **Relate is v1, Neo4j Labs, released Nov 2026.** Say the version you're actually running
  (1.0.1) and that 1.5.0 is out.
- **`relate` vs `relate-db`** — if you show the install, show the right package name.
- **Don't say the browser talks to the database.** It talks to uvicorn. uvicorn talks to
  Relate. Three layers, two hops.
- **Don't say `app.js` contains the endpoints.** It contains the *calls* to them.
- **Don't say "compiled" about `app.js`.** It's *bundled* — concatenated and packaged, no
  machine code. Compiling is what happened to Relate's Rust, on Neo4j's machines, not yours.

---

## 14. Sources — one URL per claim

Every claim above, with the page that says it. Relate's docs serve plain markdown: add `.md`
to any page URL, or read the index at https://relatedb.ai/docs/llms.txt.

### Relate — the engine

| Claim | Source |
|---|---|
| Package is `relate-db`, import is `relate` | https://pypi.org/project/relate-db/ |
| Repo, license (Apache-2.0), Rust, Cypher 25 | https://github.com/relatedb/relate |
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

### Relate — Cypher and search

| Claim | Source |
|---|---|
| Cypher 25 dialect, openCypher floor | https://relatedb.ai/docs/concepts/cypher-dialect.md |
| Where Relate's Cypher differs from Neo4j | https://relatedb.ai/docs/reference/cypher/differences-from-neo4j.md |
| Vector + fulltext index DDL, `SEARCH` clause | https://relatedb.ai/docs/reference/cypher/search.md |
| Vector search guide | https://relatedb.ai/docs/guides/cypher/vector-search.md |
| Full-text and hybrid search in one query | https://relatedb.ai/docs/guides/cypher/full-text-and-hybrid-search.md |

### Relate — portability

| Claim | Source |
|---|---|
| Migrating a Neo4j workload to Relate | https://relatedb.ai/docs/guides/migrate/from-neo4j.md |
| `relate pull` — Neo4j/Aura → local | https://relatedb.ai/docs/guides/neo4j/pull-from-neo4j.md |
| `relate push` — local → Neo4j/Aura | https://relatedb.ai/docs/guides/neo4j/push-to-neo4j.md |
| `relate serve --bolt 7687` (the server you don't run) | https://relatedb.ai/docs/guides/serve/bolt.md |

### Neo4j

| Claim | Source |
|---|---|
| **7687 is the Bolt port** (7474 HTTP, 7473 HTTPS) | https://neo4j.com/docs/operations-manual/current/configuration/ports/ |
| `CREATE VECTOR INDEX` + `SEARCH` clause | https://neo4j.com/docs/cypher-manual/current/indexes/semantic-indexes/vector-indexes/ |
| Full-text index procedures | https://neo4j.com/docs/cypher-manual/current/indexes/semantic-indexes/full-text-indexes/ |
| Neo4j's own announcement of Relate | https://neo4j.com/blog/news/meet-relate-by-neo4j-an-embedded-database-for-ai-agents |

### FalkorDB

| Claim | Source |
|---|---|
| Sparse matrices + GraphBLAS traversal | https://docs.falkordb.com/design |
| It's a Redis module | https://github.com/FalkorDB/FalkorDB |
| FalkorDBLite manages a Redis server for you | https://docs.falkordb.com/operations/falkordblite/falkordblite-py |

### This repo

| Claim | Source |
|---|---|
| Pipeline, invariants, Relate API surface | `TECHREADME.md` §9 |
| Porting table, the two index functions | `SETUP.md` §6 |
| Schema, `display_name` vs `name` trap | `SCHEMA.md` §1 |
| Store counts, embed status | `embed_status` tool, or `kb("stats")` |
