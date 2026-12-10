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

### The tested payloads — and `sample_writer/out/`

The download shapes below are the ones this app is **verified against**, taken from real
per-platform exports. `sample_writer` reproduces them, so a fresh clone can exercise every
parser without holding anyone's history:

```
python -m sample_writer          # writes sample_writer/out/
```

**Ingest from `sample_writer/out/`, not from the folder's contents piecemeal** — each
`<platform>/<artifact>/` directory is one payload, shaped exactly like the real download for
that platform. Dropping `out/` in as a whole is the fastest way to see every parser run.

| platform | tested real shape | `out/` artifact |
|---|---|---|
| Telegram | `Telegram Desktop/{ChatExport,DataExport}_<date>/result.json` | same, in the same folder |
| WhatsApp | Contactdock bulk `chats/*.html` (**primary**); per-chat `chat.txt` (fallback) | `whatsapp_html/`, `whatsapp_web/` |
| Messenger | `your_facebook_activity/messages/…` in Meta's zip | `messenger_zip/`, `messenger_dir/` |
| LinkedIn | `Basic_LinkedInDataExport_<date>.zip.zip` | `linkedin_zip/`, `linkedin_dir/` |
| SMS | SyncTech `<smses>` with `<sms>` and `<mms>` | `sms_xml/`, `sms_xml_zip/` |
| Outlook | `.pst` (binary — only ever copied, see below) | `outlook_copy/` |
| Email | **live IMAP only** — no downloaded archive is read | `email_eml/` (**no real-world equivalent**) |

**Two rows are deliberately not like-for-like.** Outlook's `.pst` cannot be generated, so the
fixture is a public demo mailbox with a different owner. Email's `email_eml/` folder has no real
producer: it is the shape the app parses, built from what IMAP returns, and it exists so the
adapter has something to test against. Neither is a claim that the platform hands you that file.

### Telegram

Desktop app → Settings → Advanced → **Export Telegram data** → pick **Machine-readable JSON**.
Drop the resulting `.zip` in. Grade A: documented schema, complete history.

Tested payload: `Telegram Desktop/ChatExport_<date>/result.json` (one chat) and
`DataExport_<date>/result.json` (all chats, `chats:{about,list}`). The owner is the only sender
id with breadth — in a real export, 39 of 535 chats and nothing else appears twice.

### WhatsApp

**No official bulk export** — but one route is the right one and the other is a fallback.

#### The solution: a bulk HTML export from the browser extension

Install a WhatsApp chat exporter browser extension — **[Contactdock](https://chromewebstore.google.com/detail/contactdock-contacts-extr/cmbnmnfclolmdoienholojjecenpofhk)**
(free) — open `web.whatsapp.com`, choose **Chats → save multiple chats**, set the **account and
a date range**, and it writes **one `.zip` holding `chats/*.html` and `groups/*.html` pages plus
an `index.html`** — every chat, in one file, in one action. Everything is read inside the
browser and never uploaded.

**This is the only route that supports the weekly refresh in §5**, and it is what the delta
ingest is built for:

- **One request, whole account.** A date range is exactly the unit the delta wants — re-export
  last week's window and only the new messages are written.
- **Scriptable.** It is a browser download, not a phone interaction, so a scheduled job can
  request it, wait for the `.zip`, and drop it in `spool/real/whatsapp/`.
- **Every chat at once.** 500 threads in one ingest instead of 500 exports.

> **Per-chat export is a fallback, not a plan.** Phone → open chat → ⋮ → **More** → **Export
> chat** → *Without media* writes a single `chat.txt` zip. It works, and the app reads it — but
> it is one chat per interaction on a phone, and **it can never feed a cron-driven delta**: you
> cannot export an account's history that way, so the graph fills in one thread at a time and
> the weekly refresh has nothing to request. Use it for a one-off chat, not for the graph.

Both dialects are read and the app picks the parser per file:

| shape | owner marker | produced by |
|---|---|---|
| `chats/*.html` in one zip | `<div class="row out">` | **browser extension, date range** — the bulk route |
| flat `chat.txt` (+ `chat.md`) | literal `You:` | phone, per chat — the fallback |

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

Tested payload: `Basic_LinkedInDataExport_<date>.zip.zip` (note the double extension — that is
what LinkedIn sends). `messages.csv` carries the owner in its `FROM` column.

### SMS (Android)

**No official bulk export.** Use *SMS Backup & Restore* (SyncTech): Backup → Messages → it
writes an `.xml` or `.xml.zip`.

Both the plain `.xml` and the compressed form are read. A JSON export from a different app is
reported as **unrecognised** — the app does not guess at a format it cannot verify.

Tested payload: `sms-<timestamp>.xml` — `<smses count=…>` with `<sms>` rows (`type="1"`
received, `type="2"` sent) **and `<mms>` rows**. Direction is stated in the file, so `is_self`
is correct without ever needing the owner.

### Email — live IMAP, nothing downloaded

Enter the address, password, host and port in the Ingest modal. Credentials are written to
`.env` **only after the ingest succeeds**, so a wrong password leaves nothing behind.

| provider | host | notes |
|---|---|---|
| Gmail | `imap.gmail.com:993` | needs an **App Password**: Google Account → Security → 2-Step Verification → App passwords |
| Hostinger / cPanel / Yahoo / iCloud / Zoho | provider's IMAP host, port 993 | normal password |

**Email is IMAP only.** The app reads no downloaded mail archive at all.

> **Gmail Takeout is a no-go.** Google Takeout's Mail export is `Inbox.mbox` /
> `Sent.mbox`, and there is **no `.mbox` parser** in this app (`relate_comms/ingest.py:57`
> accepts `.eml` only). A Takeout zip lands as `unrecognised`. This is not a bug to work
> around — use IMAP.
>
> A folder of `.eml` files **is** read (`email_eml/`), because that is the shape `sample_writer`
> produces and the one the adapter is tested against. No real provider gives you that folder;
> live IMAP is how real mail gets in.

**If you only have a Takeout zip**, connect IMAP instead and let the delta ingest read the
mailbox directly — that is the supported path and the one with a tested payload.

### Outlook — `.pst` only

Microsoft killed basic auth for Outlook/O365, so a live IMAP connection is not available. **`.pst` is a desktop
Outlook format — Outlook web has no `.pst` export.**

File → Open & Export → Import/Export → Export to a file → **Outlook Data File (.pst)**.

**Do not pick the account root** — it grabs Calendar, Contacts, Notes, Tasks and Journal along
with the mail. Export **`Inbox` and `Sent Items` as two separate `.pst` files**, ticking *Include
subfolders* on each. Two smaller files, mail only, and the app merges the Sent copy onto the
same row (keyed on Message-ID) — no double-count.

**The date range is a manual field, not a dropdown.** On the folder step click **Filter →
Advanced**, set Field *Date/Time → Received*, Condition *on or after* your start, add it, then
repeat with *on or before* your end. There is no "last month / this month" picker in the export
dialog on 2019 or M365 — that belongs to AutoArchive.

**The trade-off:** two exports per refresh, but always **drop both `.pst` files in the same ingest** —
not one per run. The delta cutoff is per platform and by timestamp, so ingesting `inbox.pst`
alone and then `sent.pst` in a second run drops the Sent mail as "already in store".
For a fully automated delta, use **MailStore Home** (a desktop app, *not* an Outlook web
add-in) — connect once, filter by date and folder, one `.pst` out.

**A huge `.pst` is almost always media, not mail.** Every attached file — a PDF, a deck, a
photo, a video — is stored inside the PST at full size, so a mailbox with ordinary attachments
runs to hundreds of MB and a media-heavy one to several GB. This app only records an
attachment's **name, type and size** and never reads its bytes, so pruning large attachments
before export costs you nothing and makes the parse fast. If you cannot prune, ingest anyway —
a multi-GB `.pst` still parses, it just takes longer.

Tested payload: the Outlook `backup.pst` — Outlook desktop's default export name. **The
committed copy is a real account, not a synthesised demo** — a `.pst` is a paged binary
database and no pure-Python writer exists, so `sample_writer` can only copy it. Its owner
belongs to that mailbox and will not match your other platforms. That is expected; it
exists to exercise the parser.

Any `.pst` name works: the adapter detects a `.pst` by its file signature, not its
filename, so `backup (1).pst`, `Inbox.pst` or an `.ost` all ingest the same way.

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

### Tuning extraction to your world

**The entity extractor ships tuned for a general English professional corpus, and yours will
differ.** That is expected, and it is the one part of the pipeline you should expect to
adjust once you have your own data in.

What happens on ingest: spaCy's `en_core_web_sm` labels spans in a message body, then
`relate_comms/extract.py` decides what each label really is, then
`relate_comms/products.py` decides whether a span is a `Product`. Three things follow:

| symptom | cause | fix |
|---|---|---|
| a name you use constantly has **no node** | not in the model's vocabulary or the shipped dictionaries | add it to `PLACE_DICTIONARY` / `ORG_DICTIONARY` in `relate_comms/extract.py`, or `_PLAIN` in `relate_comms/products.py` |
| a junk node (`sent`, `Federal`) | a model error or a greeting prefix | already filtered as far as grammar allows; see `_is_not_a_name`'s known limits |
| a node exists but sits on one platform | ordinary — most things are said twice, on one app | nothing; only a name seen on 2+ platforms is `:Merged` |

**`lookup()` is an exact key match, never fuzzy.** `DJI Mavic 3` will not match the index
entry `DJI Mavic`. If you add a product, add the spelling your correspondents actually type.

Re-ingest after a list change. Extraction is deterministic, so the same export and the same
lists give the same graph.

---

## 3. The AI chat

Install [Ollama](https://ollama.com) and pull a model with native tool calling, then put its
tag in the app:

```python
# relate_comms/models.py
MODELS = ("your-model:latest",)
```

That tuple is the whole configuration — it drives the chat dropdown, the default model, and the
`/api/health` response. **The three entries shipped in it are just what one CPU-only machine had
installed.** Replace them; nothing in the app is tuned to them, and no UI control is greyed out
by model choice.

**Check your model before trusting it.** `tools/probe_chat.py` runs a live app through five
probes (load time, prompt comprehension, and each pinned tool) in a few minutes:

```bash
python -m tools.probe_chat --model your-model:latest
```

A model that cannot call tools, or that thinks until its budget runs out, will show up there
immediately.

### Raw Cypher is a separate opt-in — forks should consider it

`RAW_CYPHER_MODELS` decides which models are offered `run_cypher` under `-auto-`. **It is empty by
default**, because a small model writing Cypher fails *silently*: a wrong property returns zero
rows and raises nothing, so it reports "nothing found" over data that exists. The seven
templates exist so this is never necessary.

If your model can write this schema, add it — this is the entire change:

```python
RAW_CYPHER_MODELS = ("your-model:latest",)
```

It adds raw Cypher to `-auto-` alongside the templates. It is not MCP, which is a separate and
wider surface. Measure first: the failure mode looks like an empty store, not an error.

> A model **not** in `MODELS` is trusted, so an unknown model is never blocked from `run_cypher`
> either — it is assumed a deliberate pull.

**Expect to tune the prompt** in `app/routers/chat.py` for how your model behaves. The
vocabulary section is where a different model usually needs its own phrasing.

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

### Give the agent a skill, not just a tool list

A tool list says *what* exists. It does not say **which tool answers which question**, and
the difference is the whole cost of a bad session: an agent that guesses at Cypher
vocabulary burns a dozen calls proving a negative.

Relate publishes a skill for exactly this. Install it into your IDE's skills directory and
the agent reads the retrieval pattern before it queries:

- Template and install: <https://relatedb.ai/skills/relate-graphrag>
- The pattern it teaches (fuse vector + full-text on rank):
  <https://relatedb.ai/cookbook/hybrid-recall/index.md>

This repo's own version lives at `~/.agents/skills/cypher-hybrid-queries/SKILL.md` — the
upstream pattern in Part 1, and this store's six indexes and tool-choice table in Part 2.

**A skill is not a substitute for the read key.** It tells the agent how to ask; the key
decides what it may see.

> **The write key is god mode.** It can delete the graph. Keep it out of any agent that takes
> instructions from text it reads from the store.

---

## 5. The routine refresh

Once configured, the loop is:

1. Request the export (or open the app for IMAP — nothing to download).
2. Drop it on **Ingest**.
3. Done. Only new messages are written.

Measured on a realistic weekly case — a graph of ~10,000 stored messages plus 500 new:

| run | time |
|---|---|
| full re-process | 25.7 s |
| only the new mail | 2.6 s |

**The ratio is the point, not the seconds.** A delta run costs what the *new* messages cost,
not what the store holds — so the refresh time stays flat as the graph grows.

**A savvy architect can automate this.** Most platforms email a download link on request, and
several can be scripted — a cron job that requests the export, polls for the link, and drops
the file into `spool/real/` turns this into a weekly refresh. The app does not do that for you;
it only reads what lands in the spool.

**WhatsApp is the clearest case, and the reason the bulk export matters.** The browser extension
(§2) exports *an account over a date range* into one zip — so a weekly job re-exports the last
seven days and the delta writes only what is new. The phone's per-chat export cannot do this:
it is one chat per interaction, so it can never be scheduled and the graph only ever gains one
thread at a time. **Bulk export is what makes WhatsApp graphable at scale.**

**Truncate and Delete spool are different buttons.** Truncate empties the graph, its
`ingested.json` **and** its `identity.json`, keeping only the spool. Delete spool empties
`spool/real/` and keeps the graph. IMAP has no spool at all, so the spool button does nothing
to it.

> **The identity goes with the graph, and there is no flag to keep it.** `identity.json`
> records which owner each export resolved to; it is *written, never read back* to decide
> `is_self`, so re-deriving it on the next ingest is both cheap and correct. Keeping it across
> a wipe is how a name from a test world leaked into a real one.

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

### Pushing the graph to Neo4j / Aura — for the demo, not for users

**This is the one thing in the repo that sends your messages off the machine.** It exists to
prove the model is portable: the same nodes, edges and properties run unchanged on Neo4j. It
is **not** a feature, it is not wired into the app, and no UI control calls it. If you are
using this app for its actual purpose — your own comms, private — do not run it.

What leaves: every message body, sender name, and entity name, in the clear. The scrub gate
has already replaced phone numbers, addresses and card numbers with aliases (`PHONE-1`), so
the aliases travel, not the originals. Everything else is exactly as it was in the store.

**The committed store is synthetic**, so a push from a fresh clone exposes nothing real.

```bash
# .env already holds the four NEO4J_* lines (see below)
python scripts/neo4j_push.py --dry-run     # plan only, contacts nothing
python scripts/neo4j_push.py --apply       # pushes the whole graph
```

`relate push` takes each label's merge key from a **uniqueness constraint**, and
`writer._SCHEMA` creates only plain `key` indexes — so a first dry run reports every label
`(unkeyed)` and sends nothing. The script closes that gap on a **temp copy** of the store:
it drops each `key` index, creates the matching constraint, nulls `emb` / `emb_profile`
(768-float vectors Aura cannot use, and a third of the payload), then shells out.

**`--merge-key` is per label, and push groups by the whole label set.** A node labelled
`Correspondent:Merged` is a different entity from `Correspondent`, so `Merged` needs its own
key — without it, every merged node and every `MENTIONS` edge into one is skipped as `(unkeyed)`
even though every base label is keyed. A constraint cannot express this (`FOR (n:A:B)` is a parse
error, `A|B` is refused), so the flag is the only route. The script passes all seven.

**Credentials go in `.env`**, the same file the Ingest modal writes IMAP keys into:

```
NEO4J_URI=neo4j+s://<instance-id>.databases.neo4j.io
NEO4J_USERNAME=<instance-id>
NEO4J_PASSWORD=<shown once, at instance creation>
NEO4J_DATABASE=<instance-id>
```

**All three take the instance ID** — the subdomain of the Connection URI (`<id>` in
`neo4j+s://<id>.databases.neo4j.io`). Measured against a live AuraDB Free instance
(2026-12-09): `<id>`/`<id>` returns `RETURN 1`; `<id>`/`neo4j` is
`DatabaseNotFound`; `neo4j`/`<id>` is `Invalid credential`. Aura's docs and most
tutorials show `neo4j`/`neo4j`, which is the default for a self-managed instance — do not
assume it for Aura. Copy the three values from the console rather than guessing.

Sharing `.env` with the IMAP keys is safe: `app/routers/ingest.py::_write_dotenv` replaces
only the keys it is given and appends the ones that are missing, so a mailbox save from the
modal cannot drop the `NEO4J_*` lines. The file is git-ignored either way.

**The `relate` CLI is required** and is not part of the `relate-db` Python package:
`irm https://relatedb.ai/install.ps1 | iex` (PowerShell). The script looks in
`%LOCALAPPDATA%\Programs\relate\relate.exe` when it is not on PATH.

**What does not survive the push:** the vector and full-text indexes. Neo4j's DDL differs
(`db.index.vector.queryNodes`, full-text index procedures), so the Aura copy is the
*structure* — nodes, edges, properties — not the hybrid search. That stays local, which is
also why the push is a proof and not a deployment.

**AuraDB Free** allows one instance per account, caps at 200k nodes / 400k relationships,
pauses after 3 days without a write, and is **deleted after 30 days paused**. Treat the Aura
copy as a snapshot, not a mirror.
