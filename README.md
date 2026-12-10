# Social Comms GraphRAG

**relate-comms-graph** — your own message archives, across seven platforms, as one local,
privacy-scrubbed **graph** you can search, traverse, and question with an AI agent.

> Working prototype. Seven adapters, live IMAP email, identity resolution across platforms, a
> scrub gate that runs *before* the write, a local-only UI, an AI chat, and an MCP server that
> lets your IDE's agent read the graph. **Everything runs locally; the two outbound paths (a
> loopback Ollama, an opt-in Aura demo) are documented below.**

---

## What it solves

Your messages across **Gmail, Outlook, Telegram, WhatsApp, Messenger, LinkedIn and SMS** live in
seven apps that each show you one silo and none of which offers an API for your own history.
They already *are* a graph — sender → message → thread → reply — just a scattered one.

So nobody can answer:

> **"Who did I talk to about the trip to Madrid on more than one platform, and when did it
> stop?"** — or *the Meta Dev Group*, or *a Lexus RX 350*.

One graph on your own disk, queryable in Cypher, makes that visible.

---

## Use case

Seven platforms folded into one walkable structure:

| Node | What it is |
|---|---|
| **Thread** | one conversation |
| **Correspondent** | the other party — folded across platforms by name, phone and email |
| **Message** | one message |
| **Place / Organization / Product** | an entity named in a message body |
| **Attachment** | a file a message mentions (metadata only — bytes are never read) |

![The canvas: platform bags on a ring, merged nodes at the centre](screenshot-canvas.png)

## How it uses Relate

**Mode: single file.** The whole graph is `store/graph.rl` — no server, no port, no Bolt.
[`Relate`](https://relatedb.ai/) is Neo4j's embedded engine: `relate.connect("store/graph.rl")`
takes a path.

**Why this mode.** The store *is* the deliverable — clone the repo and the graph is there: no
import step, no seed script, no credentials. It also matches the privacy claim: one file you can
inspect, copy and delete is not a server you did not start.

**What Relate gives this app that a table store cannot:**

- **Hybrid retrieval in one statement** — native `VECTOR INDEX` for meaning and `FULLTEXT INDEX`
  for words, in the same file, fused by reciprocal rank. No second service, no glue code.
- **Two-hop walks are native** — "talked to X about Y on two platforms" is one `MATCH`,
  not a join across seven tables.
- **Time windows compose** — `ts_utc` compares as text, so "who did I discuss X with, then
  stop" is two `MATCH` clauses on one node.
- **Queries are milliseconds.** Cypher on a few thousand nodes returns in **~2 ms** once the
  store is open (measured: `timings.cypher: 2.8`).
- **Cypher 25** — `MATCH`, `UNWIND`, `MERGE`, `CALL {}` subqueries.
- **Batched `UNWIND` writes** — thousands of messages a second; the cost is the round trip,
  not the row.

**It stays in the Neo4j ecosystem, one command away.** The same Cypher runs unchanged on Neo4j;
`relate push` copies a scoped subgraph to Neo4j or Aura over the HTTP Query API, and
`relate serve --bolt` / `--http` expose this store to any Neo4j driver — see
[`SETUP.md` §6](SETUP.md).

> **The Aura push is a demo, not a feature.** Not wired into the app, documented as "do not run
> this with your own data". It exists so the same graph can be seen answering Cypher in Neo4j's
> console.

### Honest eccentricities

- **Embeddings are a separate pass, not part of ingest.** A slow local embed must never sit in a
  path you are waiting on. Run `embed_messages` / `embed_profiles` when you want semantic search;
  `embed_status()` says what is left.
- **Embeddings are most of the file.** A 768-float vector is ~6 KB, so a graph with vectors is
  roughly 15× the same graph without them.
- **Opening the store costs a moment.** The whole file loads into memory on first query, like
  launching a local app — that is the ~400 ms, not the query.
- **The file is append-only**, so it holds dead history until `flush_embeddings` rewrites it.
- **One process at a time.** One thread, one open handle, one call to the store: the app, the
  MCP server and a CLI query do not share a `graph.rl` concurrently.
- **Social exports are manual today.** Each platform's download is a click-through; see
  [`SETUP.md` §2](SETUP.md) for each one. The step is automatable — n8n, OpenClaw, or an agent
  driving the browser — and delta ingest means a scheduled refresh only writes what is new.

## What it can answer

Every search returns one shape — nodes, then messages — so words, meaning and graph hops compose.
The seven templates in [`SEARCH.md` §3](SEARCH.md) are pre-written, tested Cypher a small local
model can *pick* and *fill* without writing a query. Semantic legs sit behind a relevance floor,
so a nonsense topic returns nothing rather than ten junk rows.

| question | what it takes |
|---|---|
| "who did I talk to about the invoice?" | words + hop |
| "who did I talk to about *money*?" (word not in the text) | meaning + hop |
| "who do I reach on more than one platform?" | hop + aggregate |
| "who did I talk to about money and then stop?" | two time windows |

> **The templates are scaffolding, not the ceiling.** They exist so a 4B local model can drive
> the graph today. Point a **32B-class model** at the same toolset (or straight `run_cypher`) and
> the agent writes its own hops — the demo shows the MCP agent doing exactly that.

### The two-hop, explicitly

People talk through threads, so **a person reaches a message through their thread**:

```
(Correspondent)-[:WITH]-(Thread)-[:IN]-(Message)
```

`Message` nodes are real, stored, and fully queryable — the canvas simply omits them because a
thousand bodies are not drawable. Every message is reachable in Cypher:

```cypher
// one person's most recent messages
MATCH (c:Correspondent {key: 'person:mary oliver'})-[:WITH]-(t:Thread)-[:IN]-(m:Message)
RETURN m.ts_utc, m.body
ORDER BY m.ts_utc DESC LIMIT 10
```

```cypher
// an entity and the people who mentioned it, across platforms
MATCH (p:Product {display_name: 'DJI Mavic'})<-[:MENTIONS]-(m:Message)-[:IN]->(t:Thread)
MATCH (c:Correspondent)-[:WITH]->(t)
RETURN c.display_name, m.platform, m.ts_utc
ORDER BY m.ts_utc DESC LIMIT 10
```

```cypher
// two hops through a thread: Detroit, in a chat that also discusses a contract
MATCH (t:Thread)-[:IN]-(:Message)-[:MENTIONS]->(:Place {display_name: 'Detroit'})
MATCH (t)-[:IN]-(:Message)-[:MENTIONS]->(:Organization)
RETURN t.title, collect(DISTINCT t.title)
```

## Demo

[![Social Comms GraphRAG — demo](https://img.youtube.com/vi/l966w06ogRA/0.jpg)](https://youtu.be/l966w06ogRA)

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

![The Ingest modal: drop zone, IMAP mailbox, gates, and the log](screenshot-ingest.png)

**Search, the canvas and ingest all work without a model.** The chat box hides itself when no
Ollama is reachable. Per-platform export walkthroughs, the AI-chat model choice, MCP keys, and
the routine weekly refresh are all in **[`SETUP.md`](SETUP.md)**.

**First result in one line** — the committed sample store already answers:

```bash
python -c "from relate_comms.tools import run_cypher; print(run_cypher('MATCH (t:Thread) RETURN t.title AS title LIMIT 3')['rows'])"
```

> **Your data is not this sample.** Entity extraction — which words in a message body become
> a `Place`, `Organization` or `Product` node — is an spaCy NER model plus two shipped
> dictionaries. It is tuned for a general English professional corpus, and **your own world
> will not be identical to it**: a name your messages use daily may not be recognised, and
> some spans it does recognise will be junk. Expect to look at what it produced and adjust
> for your own data — add names to `relate_comms/extract.py`'s `ORG_DICTIONARY` /
> `PLACE_DICTIONARY`, or `relate_comms/products.py`'s `_PLAIN`, and re-ingest. This is
> intended, not a defect. See [`SETUP.md` §2](SETUP.md).

## Where the data lives

`store/graph.rl` — one file, committed to this repo so a clone opens a real graph immediately.
**It is a synthetic sample world**, generated by `sample_writer`: fake people, fake
conversations, zero real history. Your own data never leaves your machine and is never
committed; the real store is local-only by design.

The committed file is whatever the last `sample_writer` run produced; ingest your own export to
see a real graph.

```bash
python -m app                    # opens the committed store
python -m sample_writer          # or build a fresh world into sample_writer/out/
```

---

## Privacy — the whole point

These are the most sensitive files a person owns. Three things follow:

- **Local by default.** No cloud, no telemetry. The only outbound calls are a loopback Ollama
  on `127.0.0.1:11434` and the opt-in Aura push below; both are off unless you start them.
- **The scrub gate runs before the write.** Phone numbers, addresses and card numbers become
  stable aliases (`PHONE-1`) *before* a row reaches the graph. The alias map is memory-only.
- **Refusals are visible.** Nothing is silently dropped; every ingest ends with a verdict per file.

The MCP server is the one feature that lets *another* agent read the store, so it is gated by two
keys and refuses to start without one.

---

## Four ways in, one tool registry

Every capability is a plain function in `relate_comms/tools.py` (**18 tools**). The surfaces bind
the same functions and differ only in policy:

| surface | sees | for |
|---|---|---|
| **Search box** (UI) | `search_fulltext`, `search_vector`, `run_cypher_template`, the canvas and Viewer | a person typing a question in the app |
| **AI chat** (UI) | 4 read tools (`kb`, `search_vector`, `search_fulltext`, `run_cypher_template`) | a local model answering with a shown tool trace |
| **MCP** (optional) | 16 tools with the read key, 23 with the write key | your IDE's agent reading the graph |
| **Neo4j** (optional) | the same graph, pushed to Neo4j or Aura | Cypher in Neo4j's own console |

The registry is 18 tools; MCP adds three surface-only helpers (`job_status`, `job_list`,
`activity`) and exposes 16 under the read key (registry read tools + those three), 23 in all
under the write key.

**MCP is the agent surface, and it is opt-in.** `relate-comms-mcp` speaks MCP over stdio; your
IDE launches it and it dies with the session. Two keys live in `store/profile/mcp.json` — a
`read_key` (full read, zero write) and a `write_key` (can delete the graph). Point Zed, Claude
Code or Cursor at it:

```json
"relate-comms-graph": {
  "command": "relate-comms-mcp",
  "env": { "RELATE_MCP_KEY": "r_…" }
}
```

Full config for each client, and the key-generation order, is in [`SETUP.md` §4](SETUP.md).
The Neo4j leg is `relate push` plus `scripts/neo4j_push.py` — demo only, see
[`SETUP.md` §6](SETUP.md).

---

## Limitations

- **A working prototype, not a product.**
- **The graph lives in RAM** — Relate's documented limit; the file is the durable copy.
- **The AI chat needs a model that calls tools.** The app does not ship one; a larger model does
  better, and that is the intended deployment — see [`SETUP.md` §3](SETUP.md).
- **The seven templates are scaffolding for weak local models**, not the ceiling.
- **One mailbox at a time** — switching mailboxes replaces the email leg.
- **English extraction only.**

---

## Status

`pytest tests -q -m ""` — 848 passed, 1 pre-existing failure
(`test_outlook_ingest::test_inbox_and_sent_copies_collapse_to_one_row`), on relate-db 1.5.0.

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
