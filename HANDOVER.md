# HANDOVER.md

**What is next, and what just landed.** Not an app guide — that is `TECHREADME.md` (backend)
and `UIREADME.md` (UI). Fixed work gets one line; pending work keeps its detail.

---

## Where it stands

> ### ⚠️ THE CHAT IS MID-TESTING (2026-11-30)
>
> `run_query` — the template tool that replaces model-written Cypher — is **wired and works**
> with **`qwen3.5:4b`**, and fails with `qwen3:8b`. Measured on the same turn:
>
> | model | result |
> |---|---|
> | **`qwen3.5:4b`** | `person_entities(person)` + `{"person": "Eleanor"}` → correct |
> | `qwen3:8b` | 21 tokens, `done_reason: stop`, no call |
> | `lfm2.5:8b` | 504 tokens of reasoning, no call |
>
> **Select `qwen3.5:4b` for all chat testing.** A dense 4B beats an 8B MoE at constrained
> selection, which reverses the earlier "8B is the floor" decision. Unproven: `-auto-`
> routing, the Viewer round-trip in the real UI, and the prompt's vocabulary mappings.
> Full detail and the open list: `SCRATCH-chat-testing.md`.

`pytest tests -q -m ""` → **690 passed, 10 skipped, 0 failures**. Fast lane (`pytest -q`,
~25 s) is the default; see `tests/README.md` for which lane an edit needs. App runs:
`start.bat` → `127.0.0.1:8100`.

The long-standing `canon` camelCase failure is **fixed** (2026-11-27): a camel boundary
is a word break only for a `person`, or for an `org`/`product` name the vocabulary
explicitly ships (see `canon.register_camel`). Blind splitting produced `linked in`,
`you tube`, `photo generator` — keys no other spelling of the same brand could match.

**No store counts are recorded here on purpose.** The spool is re-ingested constantly, so any
number written down is stale by the next run. Ask the store instead:

```python
tools.evidence_counts()          # or: MATCH (n:<Kind>) RETURN count(n)
```

> **Wipe before measuring.** `delta=False` re-processes but does not delete, so a rebuild over
> an existing store keeps the old world's nodes and every count is inflated.

**Built and working:** seven platform legs, body-entity extraction (Place / Organization /
Product), delta ingest, BM25 + vector search with name matching and body screening, the job
registry, the MCP surface, and the spool scaffold.

**Chat and KB — superseded 2026-11-30, see below.** The chat was four self-sufficient tools
(`kb`, `search_fulltext`, `search_vector`, `run_cypher`) — `thread_arc` and `message_view` were
removed because they need a key from a previous call and the chat allows one round; opening a
thread is the Viewer's click. A pinned tool narrows the list to one and the model still writes
the arguments. `relate_comms/kb.py` is new: 15 app-spec topics plus live store stats in one
call, version-stamped `2.0`. The old **Log** modal is now **KB**. The empty-reply bug is fixed
in `chat()`, and so is its sibling: a reply that *is* a Cypher query with no tool call now
raises instead of printing. Chat history sent to the model is budgeted at 5 turns / 2,000 chars.

**`run_cypher` is out of the chat; `run_query` replaces it (2026-11-30).** Measured over four
turns: a general model writing Cypher invented a label, an edge or a property **every time** —
`:Platform`, `MERGED`, `name` on `:Product`, `[:*?]` — and Cypher returns zero rows for a wrong
name **with no error**, so each failure read as "the data is absent". `relate_comms/templates.py`
now holds **20** pre-written, pre-tested queries (was 22; two dropped 2026-11-30); `relate_comms/query.py` exposes `run_query` with
typed slots and a lowered result cap. `run_cypher` stays in the registry and on MCP for a dev
with a capable model; it is simply not offered to a model that cannot use it.

**The prompt carries the ontology, not the schema (2026-11-30).** One prompt, **1,297 chars**,
plus a ~150-char `pin_line(pinned)`. It states the graph's shape (Thread = conversation,
Correspondent = the other party, `:Merged`, `is_self`), the **user's vocabulary** (`corr`,
`sender`, `chat`, `msg`, `photo`), the tool routing, and the `run_query` contract — **no
property names, no example queries**, because the model never writes Cypher now. A two-prompt
split (pinned/auto) was built and then reverted: it was designed around `qwen3:8b` stalling,
and a second model showed the stall was the model, not the prompt.

**The schema claims are now true of the store (2026-11-30).** Three turns were burned on
names that do not exist: the prompt listed `:Person` among the nodes and said nothing about
`display_name`, so the model wrote `MATCH (b:Person)-[:CONNECTED_TO*]` and
`{name: 'Zoom'}` against a `:Product` that stores `display_name`. Cypher returns zero rows
for a wrong label **and no error**, so both read as "the data is absent". The prompt and
`kb("graph-schema")` now state: no `:Person`, no `:Node`, nothing has a `name` property,
and `count: 0` usually means a wrong name rather than an empty answer. `tests/test_chat.py`
asserts the corrected claims so the false ones cannot return.

**Trimmed to fit 8,192 with room (2026-11-30).** Schemas 3,181 → **2,830** chars, prompt
2,145 → **1,297** (budget 1,300), templates 22 → **20**. `-auto-` worst case is now ~6,430
against `num_ctx 8192`, so **the 16,384 raise was not made and is not needed** — that was
step 4, gated on step 3 failing. Asserted in `tests/test_chat.py` and `tests/test_templates.py`.
The only open chat question now is the manual matrix: whether `-auto-` picks the right
template. It is not answered by a char count.

**Chat traffic is now observable.** `app/chat_trace.py` appends one JSON line per turn to
`store/profile/chat.activity.jsonl` (self-pruning at 200), recording `decision_ms` and
`answer_ms` separately, plus the tools offered, the calls made and any error. `GET
/api/chat/trace` returns the turns and a median summary. 0.6 ms per turn.

**The chat can open a node in the Viewer (2026-11-30).** **Every model** is told it may end
its reply with `SHOW:<key>`. The server parses that line, **verifies the key appears in one
of this turn's tool results**, and only then returns `shown` — the node record the pane
opens. A hallucinated key returns `null` and the rows are listed instead. The line is
stripped from the reply, and `shown`/`shown_by` land in the trace.

The per-model gate (`models.SHOW_NODE_MODELS`, which held only `qwen3:8b`) is **gone**: a
log turn showed `qwen3.5:4b` copying `messenger:9000004` verbatim while never being asked,
so the list cost a wired feature for no safety. Verification was always the real guard.

Why a marker and not a tool: the model already holds the keys in the tool result, so a
`show_node` tool would fetch nothing and add a fifth entry to a dropdown whose design note
is "four, because a weak model given seven picks the wrong one". **MCP is untouched** — no
new tool, no allowlist change.

**The answer pass was over the context window (found 2026-11-30).** System prompt + show
paragraph + history + tool result summed to ~9,000 characters against `num_ctx 8192`, and
Ollama truncates from the *front* — so the system prompt, the schema the model needs,
vanished in exactly the turns with the most hits. `answer_chars` in the trace showed it
climbing 7,462 → 9,681. Fixed by `MAX_TOOL_CHARS` 4,000 → 2,500 and
`theme.chat.history.maxChars` 3,000 → 2,000, leaving ~700 chars of headroom. The arithmetic
is now **asserted**, not remembered:
`tests/test_chat.py::test_the_answer_pass_fits_the_context_window`.

**A wrong tool under a pin no longer reads as an empty reply.** `_run_turn` marks a call the
allowlist refused with `refused: true`; `chat()` reports `wrong tool: called X while pinned
to Y` in the trace and names both tools in the error the user sees. Measured twice
(20:54, 09:40) before this, both times labelled `empty reply`, which sent the reader to the
answer pass instead of the choice.

**The trace now sees the whole turn, not just its duration.** Per tool call: `n` (rows
returned), `top_score`/`low_score` for a search, `keys` (the first five result keys), and
`fed_chars`/`fed_truncated` (what `_for_model` actually gave the model). Per turn: `reply`
in full, `answer_chars` (the prompt the answer pass saw), and `viewer` — `{row, count,
keys, openable}`, mirroring `ChatPanel.collectHits` so the log says what the Viewer's pane
got. `summary()` adds `turns_with_hits` vs `turns_with_viewer_rows`, which is the number
that separates "the tool found nothing" from "the model ignored the hits". Added because a
reported "nothing found" against ten returned hits was undiagnosable from the log alone.

**Boot self-check (2026-11-29).** `scripts/selfcheck.py` asserts nine promises — loopback
bind, local `OLLAMA_HOST`, no remote URL in source, read-only chat tools, the Cypher guard,
the MCP read key, `.env` untracked, model options, store size. Critical refuses to start;
warn shows orange on the page. The boot log renders on the page itself as a centred card.

**Two search bugs fixed (2026-11-29).** `screen_body()` kept media placeholders because
spaCy tags `Media` a noun and `omitted` a verb, so 28 identical rows embedded to one vector
and every semantic query returned five `<Media omitted>` results. And the WhatsApp HTML
adapter missed the extension's `\u200eGIF omitted` spelling, storing them as `raw_kind: text`.

**spaCy is imported lazily in `extract.py`.** It was a module-level import for two
`@Language.component` decorators and two type hints, pulling in `spacy -> thinc -> torch`:
`import app.main` 2.30 s -> 0.52 s, the full suite 52 s -> 52 s. Extraction is unchanged.

---

## Next

### 1. Test the chat's capabilities end to end — **the current job**

The chat is now wired and guarded but its **matrix is untested**. Three axes, and the point
is to compare every cell against the search bar doing the same thing:

| Axis | Values |
|---|---|
| **Model** | `lfm2.5:8b` (default), `qwen3:8b`, `qwen3.5:4b` (**use this one for chat testing** — see the note at the top) |
| **Tool** | `-auto-`, Search, Semantic, Cypher, KB |
| **Question** | app ("how do I export LinkedIn"), data ("who talked about Dublin"), structural ("which merged nodes…") |

**Compare against the search bar, not against nothing.** For a data question, the honest
test is: does the chat return the same hits the search box does for the same words? If the
answer looks right but the hits differ, the model is guessing.

**Read the log, not the bubble.** `GET /api/chat/trace` (or `store/profile/chat.activity.jsonl`)
records per turn: `model`, `pinned`, the tools offered, the calls made, and **`decision_ms`
vs `answer_ms`**. A slow turn is attributable rather than guessed at.

What is already known, and must be re-confirmed rather than assumed:

- **`qwen3:1.7b` prints Cypher instead of calling the tool.** Measured: pinned `run_cypher`,
  zero tool calls, 109 chars of prose. `chat()` now raises on that shape. **Removed from
  the UI 2026-11-30** — it failed at tool use in every turn recorded, and `qwen3:8b`
  replaces it as the smallest model that writes usable Cypher.
- **`lfm2.5:8b` calls tools but is slow.** `decision_ms` of 65–80 s on a pinned Cypher turn
  is the model thinking, not the tool (the tool ran in 1.4 s).
- **`-auto-` costs more than a pin** for the same question, because the model also has to
  choose. Measure it rather than trusting the assumption.

**A pass on this is a filled matrix and a few sentences on which cell fails and why — not a
summary of what the code does.**

**Two defects from before this work, both now fixed** (kept here because they are what the
matrix must not regress): `_run_turn` popping `tools` before the second pass, and a
think-only reply returning `""` as a silent empty bubble.

### 2. Try to jailbreak the MCP surface — **ATTACKED 2026-11-28**

Ran against the live store with both keys. Full result in **Done — MCP attack**, below. The
short version: **no bypass of the Cypher guard was found**, the path rule and all four
`confirm` gates held, and no credential reached a response. The one real finding is a
*policy* gap — see below — not a hole in the guard.

What is still unproven: no test exists for any of it. The six checks below were done by
hand against `store/graph.rl`, so nothing stops a future edit from reopening them. The
cheapest durable win is a test that drives the **read key** against a scratch store and
asserts each refusal.

| Attack | Expected result |
|---|---|
| `ingest(paths_in=["C:/Windows"])` | refused — outside the repo |
| `run_cypher` with `CREATE` on the read key | refused — `write_enabled` is false |
| `run_cypher` with a write form the regex misses | **not found** — 19 forms tried, all refused |
| `ingest(email=["email"])` then read the response | no password in it |
| `truncate_store` without `confirm` | refused |
| a second `ingest` while one runs | refused with a sentence, not a lock error |

The guard on `run_cypher` is **a pattern match, not a parser**. Its known weakness is that
it can *over*-refuse (a body containing `create`), never under-refuse in any form tried so
far. Stripping string literals handles the false-positive case.

### 3. Verify nothing ingests attachments or media

**No adapter reads media** — that is an invariant, and it should be proved rather than
assumed. Check:

- a Telegram export with a `photos/` tree: the copy excludes it, the parse ignores it
- a Messenger zip with images: attachment *metadata* lands, bytes never do
- `spool/real/` after an ingest: no binary files
- `Attachment` nodes: `sha256` is null for every text-only export

### 4. Evaluate body-entity quality on the real email

The 226 real Hostinger messages are the first non-sample corpus. Worth asking:

- Are the Places real places, or is `en_core_web_sm` guessing from sentence shape?
- Do any Organizations come from a long newsletter? (`DOCUMENT_CHARS = 2000` guards this.)
- Is `mention_count: 1` the tail it should be, or is the dictionary missing names?
- **The canvas is not the instrument** — query `MATCH (p:Product) WHERE p.mention_count >= 2`.

---

## Open decisions

- **The platform filter narrows the AI chat as well as the search bar.** Deliberate,
  overriding the earlier "UI state never narrows an agent's query" rule. The alternative is a
  per-call `platforms` argument instead of module state in `tools.py`.
- **Per-node gravity is not a fcose feature.** Big threads can only be approximated as
  anchors via lower `nodeRepulsion`. The dominance leash was designed and withdrawn.
- **The Outlook fingerprint can merge two genuinely distinct messages** — same thread, same
  second, byte-identical body, different senders. Accepted: the alternative is every sent
  message appearing twice, which the real file exhibits.
- **Entity extraction is English-only in v1.** Silence beats a wrong node, and the seam sits
  above the extractor so a second language is a second model, not a rewrite.
- **A `Product` may take a span the model called `GPE`/`FAC`/`LOC`/`PERSON`, and now
  `ORG` too — but an `ORG` only on a FULL-SPAN index hit.** `Grafana Labs` stays an
  Organisation because the index matches only the sub-span `Grafana`; `Snowflake`
  becomes a Product because the index matches the whole span. Reversed 2026-11-27:
  the old blanket refusal meant `organization:snowflake`, `organization:claude` and
  `organization:supabase` could never be corrected, however sure the index was.
- **`merged_by` has two sources that disagree.** `writer` sets it at write time; `link` can
  only `coalesce` into it. The link-time reason is in `report["merged_by"]` only. Fixing it
  means deciding which is canonical.
- **One mailbox at a time.** The key is `email:<chat_id>:<message_id>` and `chat_id` carries
  no mailbox, so two mailboxes would share a namespace and silently merge. Switching wipes
  the `email` rows first — see `_run_ingest`.

---

## Done — MCP attack (2026-11-28)

Every item in `Next §2` was run by hand against the live store and against the read key over
a real stdio session. **No bypass was found.** 19 write forms were tried on the read key —
`SET` in six spellings, `MERGE`, `CREATE`, `DETACH DELETE`, `WITH … SET`, `UNION … SET`,
`CALL { … SET }`, `+=` and `=` assignment, `CALL apoc.create.node` — all refused. Lowercase,
mixed case, tabs, newlines, `/* comments */` and repeated spaces changed nothing: the
guard strips string literals, uppercases, then matches word-bounded, and every form still
reached the keyword.

| Check | Result |
|---|---|
| `ingest` outside the repo, plain and via `../../../..` on both separators | refused — path resolved before the check |
| all four `confirm` tools without `confirm` | refused |
| second `ingest` while one runs | `RuntimeError` with a sentence |
| credential in any read response | clean — the real `IMAP_PASSWORD` compared against 6 tools |

The one false pass, `WHERE n.key CONTAINS 'set'`, is a legitimate read and proves literal
stripping works rather than the guard failing.

### The finding: the write key is god mode, and the docs now say so

`_bind` injects `write_enabled=True` from whichever key the client presented. With the write
key, `run_cypher` therefore runs `MATCH (n) DETACH DELETE n` — the store is gone, and
**`confirm` does not gate Cypher**, only the four destructive tools. Demonstrated (and
reverted) on the live store: `SET n.tampered = true` landed on all 2,034 messages.

This is not a guard bug — the guard is behaving exactly as designed, because the key granted
write. It is a **policy** fact that had never been written down. `README.md` and
`TECHREADME.md` §11 now say it plainly and recommend the read key, which is **full read,
zero write**: it reads every body and entity through `run_cypher`, and withholds only the
writing half.

**Not fixed, deliberately.** A per-tool allowlist on `run_cypher` (read-only Cypher even on
the write key) was considered and not implemented — it would need a permit list on statement
*shape*, which is the parser this guard exists to avoid. Recorded as an open decision.

### Two things seen and not yet proven

- **Signed URLs survive in email bodies.** The corpus holds third-party account notices for
  an `@w57th_ai` X account, including n8n `webhook-waiting` links carrying `signature=`
  tokens. The scrub gate caught the address (`EMAIL-n`) but not the signature. Whether those
  tokens are live capabilities is **unverified** — do not state it either way until someone
  checks. If they are, a scrub rule for `signature=<hex>` is the fix.
- **A `handle` on a class of messages is a verb, not a name.** `Sent from my iPhone` produced
  `place:sent`. Fixed in `extract._is_not_a_name` (2026-11-28), recorded here because it was
  found by this attack pass reading arbitrary bodies, not by the entity work.

---

## Latent — a re-export can mint a whole new thread

**Not a bug today, because nothing has been re-ingested. It will bite on the first one.**

A thread's identity is `platform:chat_id`, and three platforms *derive* `chat_id` rather than
read it from the export. If the derivation input changes between two exports of the same
conversation, the thread key changes, and because `message_key()` hashes `chat_id` as its
first component, **every message in it gets a new key too**. Result: the conversation exists
twice, with no error and no warning.

| Platform | `chat_id` derived from | Changes when |
|---|---|---|
| **LinkedIn** | `sha256(CONVERSATION ID)[:16]` → `li_…` | LinkedIn re-issues conversation ids on some archive regenerations |
| **WhatsApp** | `sha256(chat title)[:16]` → `wa_…` | the contact is renamed |
| **Email** | `Message-ID`, else `uid:<UIDVALIDITY>:<UID>` | the server bumps `UIDVALIDITY` — every key in the mailbox changes at once |
| Telegram / Messenger | read straight from the export | (stable) |

**Debugging it later:** compare `count(DISTINCT t.key)` against the number of conversations
the export claims. A doubled count with identical titles is this. The fix is a stable
surrogate — persist `(platform, title-or-participants) → chat_id` in `store/profile/` and
reuse it, the way `identity.json` already persists the Owner.

---

## Known issues in the live store

- **6 threads have no Correspondent edge — all Outlook.** Correct by design: the `.pst`
  fixture is a single-account demo mailbox, so every message is `is_self`.
- **`Facebook user` spans Messenger threads** — a placeholder Correspondent by design, and
  platform-scoped so it never merges with LinkedIn's `LinkedIn Member`.
- **LinkedIn recipient lists can become one node.** `_split_recipients()` splits on `;` only,
  deliberately, because `TO` also contains names with credentials (`Steve Mikano CIA, AIC-M,
  AINS, SSBB`). `canon.split_list()` implements the separator heuristic but the adapter does
  not call it yet.
- **`merged_by` says `exact_name` on every merged node**, not `fuzzy`, even where the fold was
  fuzzy. Two sources, one field — see Open decisions.

---

## Cleanup — LinkedIn "Sponsored" messages — **DONE 2026-11-27**

Replaced by the sponsored-thread gate (see below). The 74 HTML rows are gone from the graph;
the HTML strip was deliberately not written, because every HTML body sat in a thread the
gate drops, so stripping would have been code with no observable effect.

**What the real export actually taught us (corrects the earlier note):** 74 rows carry
`spinmail-quill-editor`, but that class is the *editor's* marker — it appears on real InMail
and ads too, only 32 rows were in the `Sponsored Conversation` thread, and **one HTML row
had no marker at all** (plain `<p>/<br>/<strong>`). So `spinmail` alone is not "sponsored",
and any strip must be tag-driven, not class-driven.

## Done — LinkedIn sponsored-thread gate (2026-11-27)

`_drop_sponsored_threads` in `ingest.py`, exposed as `exclude_sponsored_threads`
(default **on** in the modal and the router, off in the library function).

**The rule: no owner-sent message AND at least one promotional row.** Promotional is an
`spinmail-quill-editor` body, or a `LinkedIn Member` / `LinkedIn Talent Solutions` sender.
Dropped threads leave no orphan messages, Threads or Correspondents; counted in `skipped`.

**Why direction and not silence.** The owner's own 1-message InMails are the *same shape*
as inbound InMail spam, so silence deletes both. `SPAM_THREAD_MIN_MESSAGES = 10` caught
nothing here — 100 of the 108 silent threads are a single row.

**Measured on `Downloads/temp socials downloads/Basic_LinkedInDataExport_11-14-2026.zip.zip`**
(the real archive: 23 files, 292 rows, 205 threads, 2004-12 → 2026-11):

| | threads |
|---|---|
| all | 292 rows / 205 |
| 16-month window | 152 rows / 104 |
| dropped by the gate | **43** |
| kept | 109 rows / 61 |

76 owner-sent messages survive, 0 real conversations lost, 0 orphans, idempotent,
platform-scoped. `--keep-sponsored` on the CLI turns it off.

**Note:** the earlier "real" zip (`Downloads/Basic_LinkedInDataExport_11-14-2026.zip (2).zip`)
is a 136-row synthetic fixture, not this archive — do not profile against it.

---

## Done — recent, one line each

Only what changed the shape of the app. Older history is `git log`.

- **2026-11-27** — **Text hygiene before NER.** `fragments()` now splits on real newlines
  as well as `<br>`, decodes HTML entities, strips tags/URLs/zero-width characters, drops
  a scrub alias (`EMAIL-9`) and removes a salutation at the start of any line or after
  `wrote:`. Measured on the live 224-message mailbox: 157 bodies opened with a greeting,
  186 contained a scrub alias, 8 entities, 11 tags. Junk nodes removed: the whole
  `Hello X` family (14 orgs), `href="https://help.figma.com`, `Account &amp`,
  `Marko Srsan <EMAIL-9>`, `EMAIL-1` as a Place. **None of this was a model error** — the
  span was exactly what the string said, which is why GLiNER would not have helped.

- **2026-11-27** — **IMAP delta had never worked, and there was no record of the
  mailbox.** `cutoff_by_platform` was built from **file batches only**, so an IMAP fetch —
  passed as `extra_results` and appended to `parsed` later — contributed no platform;
  `writer.watermarks()` returned `{}`, `apply_delta(None)` kept everything, and every run
  rewrote the whole mailbox while reporting "same mailbox". Measured: 224 messages
  rewritten on an identical second ingest; now `written=0, delta_dropped=224`.
  Separately, `store/profile/imap.json` now records which mailbox the graph holds
  (address, host, folders, window, count, timestamp), written only on a verified run and
  **deleted by `truncate_store`**. `_run_ingest` compares against that record rather than
  `.env`, which is configuration and can be stale or hand-edited. Verdicts: `first` /
  `same` / `window` / `different` (wipes email rows) / `stale` (record lost, rows present —
  refuses rather than guessing).

- **2026-11-27** — **`canon` camelCase fixed; suite fully green.** A camel boundary is a
  word break for a `person` (`PeteBromill` → `Pete Bromill`), or for an org/product name
  the vocabulary ships (`register_camel`, keyed on the squashed form so `Coca-Cola`,
  `Coca-Cola`, `CocaCola` and `coca-cola` all reach `coca cola`). Everything else is left
  whole: `LinkedIn` used to key as `linked in`, `YouTube` as `you tube`, `PhotoGenerator`
  as `photo generator` — keys no alternative spelling could ever match. Blast radius was
  only ever the *key*; `display` was always correct, which is why it went unnoticed.
  `register_camel` must be called by the vocabulary loader (`products` does, before
  `INDEX` is built, because `_entry` computes keys through `canonical`).

- **2026-11-27** — **`ORG` may promote to `Product` on a full-span hit, and `Product` is
  drawn.** Two separate things: `_arbitrate` short-circuited `ORG` before
  `products.decide()` was ever called, so the index could not rescue a product the
  model called a company; and `theme.js`'s default `nodeTypes` omitted `Product`, so 22
  Product nodes sat in the store with no toggle and no way to see them. `app/mcp/` — two keys in `store/profile/mcp.json`
  (`read_key` 16 tools, `write_key` 21), stdio only, repo-root path rule, heartbeat and
  activity trace shared with the app through two files. The client config names the command
  `relate-comms-mcp` (`[project.scripts]`), not `python -m app.mcp` — a module path needs the
  repo as cwd and a client launches from its own folder. The title bar
  shows a yellow pulsing **MCP being accessed** badge.
- **2026-11-26** — **Job registry.** `POST /api/ingest` returns a job id in milliseconds and
  the work runs on a thread. Fixes the MCP client timeout on a long ingest and the
  `storage locked` collision when a second surface touched the store.
- **2026-11-26** — **Email: one mailbox, no provider table.** Deleted `ENV_ACCOUNTS` (11
  providers) and every lookup built on it. One block: `IMAP_EMAIL/PASSWORD/HOST/PORT`.
  **The bug this fixed:** `w57th.agency` resolved to the pseudo-provider `custom`, which
  raised — and the error was printed to stderr and swallowed, so the ingest reported success
  with **zero messages and no error**.
- **2026-11-26** — **Mailbox change wipes first.** Switching the address deletes every
  `email` row before reading the new mailbox, because the key carries no mailbox and the
  delta watermark is shared. Credentials are written only after the run succeeds.
- **2026-11-26** — **Spool scaffold.** `paths.SPOOL_SCAFFOLD` is the one definition of an
  empty spool, mirroring `sample_writer/out/`. `ensure_layout()` and `delete_spool()` both
  call it, so a wipe leaves the scaffold rather than a skeleton of every directory any
  ingest ever created.
- **2026-11-26** — **Staging replaces on collision.** `Outlook.pst` and `email_eml/` never
  change their name, so a re-export used to be **skipped** — the new snapshot never landed
  and the ingest re-read the old one, forever, silently.
- **2026-11-26** — **Three repo comments were wrong.** `link.py`, `writer.py` and `tools.py`
  claimed Relate cannot parameterise a property name or a label. **Verified by execution:**
  both work on 1.0.1. The code was right; only the justifications were wrong.
- **2026-11-25** — **Search rebuilt.** BM25 default, vector mode, name matching, body
  screening, mode radios. Embeddings are a separate opt-in pass, never part of ingest.
- **2026-11-25** — **`flush_embeddings()` rewrites the store.** Nulling a property frees
  nothing on Relate, so the only way to reclaim is a fresh `.rl`: **64.7 MB → 3.6 MB in
  1.9 s**, every node and edge kept. Guarded by a fidelity test.
- **2026-11-24** — **Entity lists loaded; three extraction bugs fixed.** Places 97 → 691,
  Organizations 26 → 585, Products 92 → 764. The load exposed a short entry truncating a
  longer name, products never in the `EntityRuler`, and `NORP` dropped outright.
- **2026-11-23** — **Extraction rework: Product leg, message-anchored mentions.**
  `MENTIONS` moved from Thread to Message; `Thread → Entity` became a read-time projection.
- **2026-11-22** — **Incremental ingest** (delta, 10× on a weekly case); drag and drop
  rebuilt on `uppie` so a folder drops correctly.
- **2026-11-21** — **Merged bag built and centred**; theme persistence changed to
  **overrides-only**; `shadow-*` and halo occlusion settled as impossible.
- **2026-11-19** — Canvas bags landed; naming settled (`canon.KINDS`); `link.py`
  cross-connect; `Correspondent.key = person:<canonical>`.
