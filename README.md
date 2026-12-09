# Social Comms GraphRAG

**relate-comms-graph** — your own message archives, across seven platforms, as one local,
privacy-scrubbed **graph** you can search, traverse, and question with an AI agent.

> Working prototype. Seven adapters, live IMAP email, identity resolution across platforms, a
> scrub gate that runs *before* the write, a local-only UI, an AI chat, and an MCP server that
> lets your IDE's agent read the graph. **Nothing leaves the machine.**

---

## What it solves

**Your messages across Gmail, Outlook, Telegram, WhatsApp, Messenger, LinkedIn and SMS are
shredded across seven apps.** Each shows you one silo, and none offers an API for your own
history. Your messages already *are* a graph — sender → message → thread → reply — but it is
scattered, so nobody can answer:

> **"Who did I talk to about the trip to Madrid on more than one platform, and when did it
> stop?"** — or *the Meta Dev Group*, or *a Lexus RX 350*.

The answer is in your data today and invisible. No platform can tell you the person you emailed
in March is the one you messaged on Telegram in June, or that a thread went quiet the week after
a deal closed. **This makes that visible** — one graph on your own disk, queryable in Cypher.

**Getting the messages out is the hard part, and it is done.** Tools like PingCRM, Tapestry,
Orbit and oopz each solve part of it; what is still missing is **self-hosted, manual-control
 ingestion of your most-used messaging apps into one flexible in-RAM graph you can traverse.**
Delta ingest is wired, so a refresh only writes what is new. Schedule the export with n8n /
OpenClaw-style automation and it becomes a standing, self-updating graph of your whole history —
on your machine.

**And it builds the relationships, not just the messages.** Places, organizations and products
are extracted from message bodies deterministically — no LLM, no cloud call — then linked
(`(message)-[:MENTIONS]->(entity)`) and de-duplicated across platforms. Most tools stop at the
messages; this one makes the things *inside* them walkable.

---

## Use case

Your personal or business comms become **graph nodes** — seven platforms folded into one
walkable structure:

| Node | What it is |
|---|---|
| **Thread** | one conversation |
| **Correspondent** | the other party — folded across platforms by name, phone and email |
| **Message** | one message |
| **Place / Organization / Product** | an entity named in a message body |
| **Attachment** | a file a message mentions (metadata only — bytes are never read) |

![The canvas: platform bags on a ring, merged nodes at the centre](screenshot-canvas.webp)

Two question shapes only the graph answers:

- **Identity across silos** — one person, three platforms, one node (the grey glyph and orange
  halo are the visual claim that two spellings are one person).
- **Two hops through a thread** — *"did I mention Detroit in a chat that also covers a contract
  review?"* The two mentions are in different messages; only the thread joins them. One Cypher
  statement here, a join across seven tables anywhere else.

## How it uses Relate

**Mode: single file.** The whole graph is `store/graph.rl` — one file, no server, no port, no
Bolt. [`Relate`](https://relatedb.ai/) is Neo4j's embedded engine:
`relate.connect("store/graph.rl")` takes a filesystem path.

**Why this mode.** The store is the deliverable. A judge clones the repo and the graph is
*there* — no import step, no seed script, no credentials. It also matches the privacy claim:
one file on your disk is a thing you can inspect, copy and delete, and a server you did not
start is not.

**What the graph models.** Seven platforms folded into one structure — `Thread` (a
conversation), `Correspondent` (the other party, identity-folded across platforms), `Message`,
`Place` / `Organization` / `Product` (entities named in a body), `Attachment` (metadata only).
Edges: `(Message)-[:IN]->(Thread)`, `(Thread)-[:WITH]->(Correspondent)`,
`(Message)-[:MENTIONS]->(entity)`, `(Message)-[:HAS_ATTACHMENT]->(Attachment)`.

- **Cypher 25**, the real dialect — `MATCH`, `UNWIND`, `MERGE`, `CALL {}` subqueries.
- **Native vector and full-text indexes in the same file** — `CREATE VECTOR INDEX` for meaning,
  `CREATE FULLTEXT INDEX` for words. Both are used, and fused by reciprocal rank in one
  statement.
- **Batched `UNWIND` writes** — thousands of messages a second, because the cost is the round
  trip, not the row.

**Size, in the shape it takes rather than a number.** A store of a few thousand nodes runs to
tens of megabytes, and **the vectors are most of it** — a 768-float embedding is ~6 KB, so a
graph with embeddings is roughly 15× the same graph without them. The file is append-only, so
it also holds dead history until `flush_embeddings` rewrites it. In RAM the graph costs more
than its logical size (Relate's own tally of live nodes, edges and properties), and the whole
thing is loaded on every open — see [`SEARCH.md` §2](SEARCH.md).

**It stays in the Neo4j ecosystem, and that is a one-command bridge, not a rewrite.** The same
Cypher runs unchanged on Neo4j; `relate push` copies a scoped subgraph up to Neo4j or Aura over
the HTTP Query API, and `relate serve --bolt` / `--http` expose this store to any Neo4j driver.
The data model is the triple model every graph engine accepts — see [`SETUP.md` §6](SETUP.md)
for the port surface.

> **The Aura push is a proof, not a feature.** It is the one thing here that sends messages off
the machine, it is not wired into the app, and it is documented as "do not run this with your
own data". It exists so a judge can see the same graph answering Cypher in Neo4j's console —
the privacy claim is the product, and the push is how it is demonstrated rather than asserted.

## What it can answer

One result shape for every search — nodes, then messages — so the same seven tools answer
structural questions that pure vector or pure keyword search cannot. Each is a combination of
words, meaning, and a graph hop:

| question | what it takes |
|---|---|
| "who did I talk to about the invoice?" | words + hop |
| "who did I talk to about *money*?" (word not in the text) | meaning + hop |
| "what brands come up about cars?" | both, gated by relevance |
| "who do I reach on more than one platform?" | hop + aggregate |
| "did I mention Detroit in a chat that also covers a contract review?" | **two hops, thread as junction** |
| "who did I talk to about money and then stop?" | two time windows |

These are the seven templates in [`SEARCH.md` §3](SEARCH.md) — pre-written, tested Cypher that a
small local model can *pick* and *fill* without ever writing a query. Semantic legs are gated at
a tuned relevance floor so a nonsense topic returns nothing rather than ten junk rows
([`SEARCH.md` §4](SEARCH.md)).

> **The templates are scaffolding, not the ceiling.** They exist so a 4B local model can drive
> the graph today. The scaffold is the point: point a **32B-class model** at the same toolset (or
> straight `run_cypher`) and the agent writes its own hops. The demo shows the **MCP agent**
> doing exactly that.

---

## Setup and run

Requires **Python 3.11+**. Node 22+ only if you change the UI — `dist/app.js` is committed, so a
clone runs without npm.

```bash
pip install -e ".[resolve,app]"
python -m app          # http://127.0.0.1:8100
start.bat              # Windows: opens the browser and the server
```

Then press **Ingest** in the title bar and drop an export on the drop zone.

![The Ingest modal: drop zone, IMAP mailbox, gates, and the log](screenshot-ingest.webp)

**Search, the canvas and ingest all work without a model.** The chat box hides itself when no
Ollama is reachable. Per-platform export walkthroughs, the AI-chat model choice, MCP keys, and
the routine weekly refresh are all in **[`SETUP.md`](SETUP.md)**.

## Where the data lives

`store/graph.rl` — one file, committed to this repo so a clone opens a real graph immediately.
**It is a synthetic sample world**, generated by `sample_writer`: fake people, fake
conversations, zero real history. Your own data never leaves your machine and is never
committed; the real store is local-only by design.

**Its size is not a claim about anything.** The committed file is whatever the last
`sample_writer` run produced, and it changes whenever the sample world is regenerated — the
numbers in this README are deliberately about *shape*, not about that file.

```bash
python -m app                    # opens the committed store
python -m sample_writer          # or build a fresh world into sample_writer/out/
```

---

## Privacy — the whole point

These are the most sensitive files a person owns. Three things follow:

- **Everything is local.** No cloud, no telemetry, no outbound call except a loopback Ollama on
  `127.0.0.1:11434`.
- **The scrub gate runs before the write.** Phone numbers, addresses and card numbers become
  stable aliases (`PHONE-1`) *before* a row reaches the graph. The alias map is memory-only.
- **Refusals are visible.** Nothing is silently dropped; every ingest ends with a verdict per file.

The MCP server is the one feature that lets *another* agent read the store, so it is gated by two
keys and refuses to start without one.

---

## Three ways in, one tool registry

Every capability is a plain function in `relate_comms/tools.py` (**18 tools**). Three surfaces
bind the same functions and differ only in policy:

| surface | sees | for |
|---|---|---|
| **UI** | search, canvas, Viewer, ingest | a person browsing the graph |
| **AI chat** | 4 read tools (`kb`, `search_vector`, `search_fulltext`, `run_cypher_template`) | a local model answering with a shown tool trace |
| **MCP** | the read set (14 tools, read key) or all 21 (write key) | your IDE's agent reading the graph |

**MCP is the demo surface.** `relate-comms-mcp` speaks MCP over stdio; your IDE launches it and
it dies with the session. Two keys live in `store/profile/mcp.json` — a `read_key` (full read,
zero write) and a `write_key` (can delete the graph). Point Zed, Claude Code or Cursor at it:

```json
"relate-comms-graph": {
  "command": "relate-comms-mcp",
  "env": { "RELATE_MCP_KEY": "r_…" }
}
```

Full config for each client, and the key-generation order, is in [`SETUP.md` §4](SETUP.md).

---

## Why a graph, and why Relate

| | |
|---|---|
| **Native edges** | sender, thread and reply are fields in the export, not inferred. |
| **Identity resolution** | the same person on three platforms folds to one Correspondent — a real problem, and the demo's money shot. |
| **Cross-platform traversal** | "on more than one platform" is a two-hop walk, not a join across seven tables. |
| **Indexes in one file** | words and meaning in the same embedded store, fused by rank in one statement. |

**Honest limitations.** A working prototype, not a product. The graph lives in RAM (Relate's
documented limit). The AI chat needs a model that calls tools; the app does not ship one, and
**a larger model does better — that is the intended deployment.** The seven-template set is
scaffolding for weak local models, not the ceiling. See
[`SETUP.md` §3](SETUP.md) to point it at your own model.

---

## Status

`pytest tests -q -m ""` → **554 passed, 1 skipped, 0 failures**, on relate-db 1.5.0.

**Built:** seven adapters + live IMAP, parallel parse → resolve → scrub → serialised write →
verify → prune, body-entity extraction, delta ingest, BM25 + gated vector search, seven hybrid
templates, the job registry, the MCP surface, the AI chat, and the UI.

**Not built:** multi-mailbox support (one mailbox at a time) and non-English extraction.

The Neo4j bridge is **not** ours to build — `relate push`, `relate pull` and `relate serve`
ship with the engine. `scripts/neo4j_push.py` is the wiring: this store has plain `key`
indexes and no uniqueness constraints, so `relate push` would report every label `(unkeyed)`
and send nothing until those constraints exist. The script adds them on a temp copy and
pushes — **for the demo only**; see [`SETUP.md` §6](SETUP.md).

## Docs

| Doc | What is in it |
|---|---|
| [`SETUP.md`](SETUP.md) | install, one section per platform's export, the AI chat and its model, MCP keys, the weekly refresh, porting off Relate |
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | the pipeline, the modules, the invariants — written for an AI |
| [`SEARCH.md`](SEARCH.md) | the schema, the 18 tools, the seven templates, the vector gate, the raw-Cypher brief |
| [`UIREADME.md`](UIREADME.md) | the UI app, and every renderer trap |

## Design principles

- **Deterministic before LLM.** Parsing, normalisation, matching and scrubbing never need a
  model. The graph builds with zero LLM calls.
- **Never a silent drop.** Unknown types are counted and reported.
- **The store holds facts, not summaries** — anything derivable is computed at read time.
- **Alias maps are re-identification keys** — memory-only by default.

---

**Questions, or want to talk about it?** `dev@w57th.agency`

---

## License

**Personal and noncommercial use is welcome; commercial use is not granted.** This project is
released under the [PolyForm Noncommercial 1.0.0](LICENSE): you may use, modify and share it for
any noncommercial purpose, **with attribution**. For commercial licensing, contact
`dev@w57th.agency`.
