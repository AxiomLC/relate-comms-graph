# SETUP.md — getting data in, and getting the app running

`README.md` says what this is and why. This file says **how to make it work on your machine**,
in the order you actually need it. Read it top to bottom once; after that, §5 is the routine.

| § | you need this when |
|---|---|
| 1 | first run — install and start |
| 2 | you want your own data in — one section per platform |
| 3 | you want the AI chat working, or to swap the model |
| 4 | you want an IDE agent (Zed, Claude Code, Cursor) reading the store |
| 5 | routine refresh — you already set up |
| 6 | you want to move off Relate to another graph database |

---

## 1. Install and run

Requires **Python 3.11+**. Node 22+ only if you change the UI — `dist/app.js` is committed,
so a clone runs without npm.

```bash
pip install -e ".[resolve,app]"
python -m app          # http://127.0.0.1:8100
start.bat              # Windows: opens the browser and the server
```

Port **8100**, not 8000 — 8000 is held by another app on this machine.

Nothing else is required. Search, the canvas, the Viewer and ingest all work without Ollama;
the chat box hides itself when no model is reachable.

---

## 2. Getting your exports

No platform offers an API for your own message history, and that is deliberate on their part.
One section per platform, with the traps each one has.

### Before you start: what a good export looks like

- **`.zip` is fine.** The app looks inside it; do not unzip unless the platform tells you to.
- **Media is not read.** Attachments are stored as placeholder names — the graph records that
  a file was sent, never the file.
- **Re-ingesting is safe.** Every write is a keyed merge, so the same export twice is the
  same graph. This is what makes the weekly refresh in §5 work.

### Telegram

Desktop app → Settings → Advanced → **Export Telegram data** → pick **Machine-readable JSON**.
Drop the resulting `.zip` in. Grade A: documented schema, complete history.

### WhatsApp

**No official bulk export.** Two routes work:

1. **Per chat**, from the phone: open the chat → ⋮ → **More** → **Export chat** → *Without
   media*. Writes a `.txt` or `.zip`.
2. **The whole account**, via a third-party exporter that writes the same shapes.

Both dialects are read — the native `chat.txt` and the browser extension's HTML. The app
picks the parser per file, so you do not choose.

> A chat downloaded both ways is **one thread, not two**: the chat id hashes the title and the
> message key truncates to the minute.

### Facebook Messenger

Facebook → Settings → Your Facebook information → **Download your information**.
Deselect everything except **Messages**, choose **HTML** (not JSON), request.

> **Meta's link expires in about four days.** Fetch it promptly.
>
> **Drop the whole `.zip`.** Do not unzip and drop individual message files — each file
> re-parses the entire export.

### LinkedIn

Settings & Privacy → Data privacy → **Get a copy of your data** → **Basic** archive.

The Basic archive is enough: it holds `messages.csv` and `Connections.csv`, which is all this
reads. The full archive adds media and takes far longer to arrive for no benefit here.

### SMS (Android)

**No official bulk export.** Use *SMS Backup & Restore* (SyncTech): Backup → Messages → it
writes an `.xml` or `.xml.zip`.

Both the plain `.xml` and the compressed form are read. A JSON export from a different app is
reported as **unrecognised** — the app does not guess at a format it cannot verify.

### Email — live IMAP, nothing downloaded

Enter the address, password, host and port in the Ingest modal. Credentials are written to
`.env` **only after the ingest succeeds**, so a wrong password leaves nothing behind.

| provider | host | notes |
|---|---|---|
| Gmail | `imap.gmail.com:993` | needs an **App Password**: Google Account → Security → 2-Step Verification → App passwords |
| Hostinger / cPanel / Yahoo / iCloud / Zoho | provider's IMAP host, port 993 | normal password |

**Email is IMAP only.** Gmail Takeout `.mbox` and webmail `.eml` zips are not read, and show
up as `unrecognised`.

### Outlook — `.pst` only

Microsoft killed basic auth for Outlook/O365, so a live IMAP connection is not available.

File → Open & Export → Import/Export → Export to a file → **Outlook Data File (.pst)**. Choose
the mailbox, tick *Include subfolders*, save. Drop the `.pst` in.

**Outlook is its own platform (`outlook`), not a variant of Email.** A `.pst` is a file exported
at a point in time; IMAP is a live mailbox. Different provenance, different keys — merging them
would make "where did this come from" unanswerable.

### The two mail legs, and their one asymmetry

**Re-ingesting only adds new mail.** Both legs remember the newest message they stored and skip
everything at or before it.

> **It only moves forward.** Mail dated older than what is already stored — a backdated delivery,
> or a `.pst` re-exported from a fuller backup — is skipped as already-stored, with no error.

**Switching mailboxes overwrites the email leg.** The graph holds one mailbox's worth of email,
not two. Type a different address and the modal turns **red**, naming the mailbox it will
replace. Other platforms are untouched.

---

## 3. The AI chat

Install [Ollama](https://ollama.com) and pull a model that supports tool calling:

```bash
ollama pull qwen3.5:4b
```

**Read this before choosing a model.** The models in `MODELS` are the ones this box happened
to have, not a recommendation. Measured here:

| model | result on this machine |
|---|---|
| `qwen3.5:4b` | **the only one that completed a turn reasonably** — picks a template, fills its slots, answers |
| `lfm2.5:8b` | reasons for ~60 s, calls the tool correctly, then is cut off mid-thought and returns an empty reply |
| `qwen3:8b` | stalls on tool selection — a template pin produced 21 tokens and no call |

**A strong model will do better, and you should use one if you can.** This is a desktop app on
a CPU-only machine; that constraint is mine, not the app's. Tool calling and constrained
selection are exactly what larger dense models are good at.

**To change the model**, edit `MODELS` in [`relate_comms/models.py`](relate_comms/models.py).
The list also drives the chat dropdown. Two capability tuples sit beside it:

- `CYPHER_MODELS` — which models are offered the raw-Cypher tool under `-auto-`. **A caution
  calibrated on one machine, not a design rule.** Re-measure on your hardware and edit it.
- A model **not** in `MODELS` is trusted, so your own pull is never blocked.

**The chat is the least proven part of this app.** It works, but not on arbitrary models.
Expect to adjust the prompt in `app/routers/chat.py` for how yours behaves — the vocabulary
section is where a different model will need its own phrasing.

### Using a hosted model instead of Ollama

The chat calls an OpenAI-shaped `POST /api/chat` against `OLLAMA_HOST` (a loopback address).
Pointing it at a hosted provider is a **small** change — a different URL, an auth header, and
the request body the provider expects — and several forks will want it, because a hosted model
removes the biggest weakness in this app.

**It is not implemented, and doing it means relaxing the app's central promise.** The boot
self-check (`scripts/selfcheck.py`) asserts three things that a hosted provider breaks:

| check | why it fails with a cloud model |
|---|---|
| loopback bind | the app must not be reachable off-box |
| `OLLAMA_HOST` is local | it would no longer be |
| no remote URL in source | there would be one |

**So a hosted-model fork is a different product.** Your message text would leave the machine
to reach the model — including whatever the tools return, which is the scrubbed graph but
still your conversations. That is a decision to make deliberately, with the self-check
turned down and the README's privacy claim rewritten, not a setting to flip.

> **If you do it:** keep the local path as the default, make the remote one opt-in per run,
> and say plainly in the UI which model is answering and where it lives.

### Ollama environment

`think: false` is a **28× speedup where the model honours it** — it is load-bearing on the
models that support it. `tools/set_ollama_env.ps1` sets the two variables this app needs and
keeps `OLLAMA_CONTEXT_LENGTH` in step with `num_ctx` in `models.py`. Re-run it after changing
either.

---

## 4. MCP — your IDE's agent

The same tool registry, over stdio. Two keys are generated on first run into
`store/profile/mcp.json`:

| key | grants |
|---|---|
| `read_key` | full read, zero write |
| `write_key` | read + write, **including Cypher that can delete the graph** |

**Point your client at the console command, not the module path.** `relate-comms-mcp` is a
`[project.scripts]` entry point; `python -m app.mcp` needs the repo as the working directory
and a client launches from its own folder.

```jsonc
// Zed — settings.json
"context_servers": {
  "relate-comms": {
    "command": "relate-comms-mcp",
    "args": [],
    "env": { "RELATE_MCP_KEY": "<read_key from store/profile/mcp.json>" }
  }
}
```

The title bar shows a yellow pulsing **MCP being accessed** badge while a client is connected.

> **The write key is god mode.** It can delete the graph. Keep it out of any agent that takes
> instructions from text it reads from the store.

---

## 5. The routine refresh

Once configured, the loop is:

1. Request the export (or open the app for IMAP — nothing to download).
2. Drop it on **Ingest**.
3. Done. Only new messages are written.

Measured on a realistic weekly case — 10,000 stored + 500 new:

| run | time |
|---|---|
| full re-process | 25.7 s |
| only the new mail | 2.6 s |

**A savvy architect can automate this.** Most platforms email a download link on request, and
several can be scripted — a cron job that requests the export, polls for the link, and drops
the file into `spool/real/` turns this into a weekly refresh. The app does not do that for you;
it only reads what lands in the spool.

**Truncate and Delete spool are different buttons.** Truncate empties the graph (and its
`ingested.json`), keeping `identity.json` and the spool. Delete spool empties `spool/real/` and
keeps the graph. IMAP has no spool at all, so the spool button does nothing to it.

**To try the loop without real exports**, `sample_writer` can extend a world's clock: set `END`
in [`sample_writer/config.py`](sample_writer/config.py) to a past date, build and ingest, move
`END` forward, run `python -m sample_writer append`, ingest again — the second run should report
most messages dropped as already stored.

---

## 6. Porting off Relate

Relate is embedded and writes one `.rl` file. Nothing about the app's design depends on it
being Relate — the dependency is one module.

**What you would need to reimplement:**

| concern | where it lives | size |
|---|---|---|
| `connect()`, `cursor()`, `execute()`, `fetchall()` | `relate_comms/writer.py`, `tools.py` | the whole surface is ~10 call sites |
| `MATCH ... WHERE ... RETURN` with parameters | every tool and all 7 templates | Cypher; Neo4j reads it unchanged |
| `CREATE FULLTEXT INDEX` + `SEARCH ... SCORE` | `tools.ensure_fulltext_index` | **Relate-specific** — Neo4j uses full-text index procedures |
| `CREATE VECTOR INDEX` + `queryNodes` | `tools.ensure_vector_index` | **Relate-specific** — Neo4j has `db.index.vector.queryNodes` with a different signature |
| `UNWIND` batched writes | `writer.py` | portable |

**The two search indexes are the only real work.** Everything else is Cypher that Neo4j
accepts as written. See `ARCHITECTURE.md` §9 for the verified Relate API surface.

> **The store is one file.** Copy `store/graph.rl` to back up an entire graph; there is no
> server, no credentials, and nothing to export.
