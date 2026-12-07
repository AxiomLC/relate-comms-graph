# SCRATCH — final edits

Working notes for the PST ingest review and the fixes it surfaced. Facts below are
measured against `store/graph.rl` after the seed-3 ingest (1,557 msgs, 3.1 MB, unembedded).

---

## Tooling note — activity logging

`store/profile/ui.activity.jsonl` **is** the UI activity log. I read it through the
`activity` tool (source `ui`), not by `read_file` — same rows, no token waste, and it
does not drain the file. `mcp.activity.jsonl` is the other source (`mcp`). `activity`
merges both by timestamp by default.

Recent relevant rows:
```
ingest · 1557 msgs · email, linkedin, messenger, outlook, sms, telegram, whatsapp
```
Platform split: email 327, sms 292, telegram 251, messenger 248, linkedin 226,
whatsapp 151, outlook 62.

---

## #1 — `mention_count` is an ENTITY-ONLY (body-node) property

**Fact (verified in store):** `mention_count` exists on `Place`, `Organization`,
`Product` only (+ their `:Merged` variants). No `Person` label exists in the graph;
`Correspondent` and `Thread` never carry `mention_count`.

**"Body nodes" / "entities" = the kinds extracted from message bodies:**
- `Place`
- `Organization`
- `Product`
(These are the `_ENTITY_WRITE_KINDS` in `writer.py` L816. `person` is NOT one — a
Correspondent is a participant in a thread, not an entity named in a body.)

**Places `mention_count` is referenced — all should be understood as entity-only:**
| file | where | note |
|---|---|---|
| `relate_comms/writer.py` | `_entity_cypher`, `_write_one_kind`, `_ENTITY_WRITE_KINDS` | authored here; only entity labels |
| `relate_comms/link.py` | `_inherit` | additive fold on entity merge; correct (place only) |
| `relate_comms/query.py` | `_require_name` | reads `coalesce(e.mention_count,0)` on an entity label |
| `relate_comms/extract.py` | docstring | mentions it as a Place's own fact |
| `app/ui/src/config/nodeTypes.js` | `countKey: "mention_count"` on Place/Org/Product **and Person** | **BUG: `Person` entry claims `mention_count` but no `Person` label is ever written** |
| `app/ui/src/components/GraphCanvas.jsx` | `FALLBACK_META.countKey`, node `mentionCount` | OK but see Person caveat |
| `app/ui/src/components/Viewer.jsx` | `ENTITY_TYPES` derived by `countKey === "mention_count"` | picks up the phantom `Person` |
| `SEARCH.md` | schema table | lists correct set (Place/Org/Product) |

**ACTION (deferred, needs user go-ahead before code):** the `Person` entry in
`nodeTypes.js` is a phantom — no writer emits `Person`, and graphing it via
`countKey === "mention_count"` includes a kind that never exists. Either delete the
`Person` entry or document it as reserved. Also add a one-line comment at each
`mention_count` use: *entity/body-node only (Place, Organization, Product), never a
Correspondent or Thread.* (Comments/docs only for now — no logic change.)

---

## #2 — PST ingest issues (seed 3) — the real debugging work

### (a) "Orphaned nodes" — precise finding
- **No fully isolated nodes**: `MATCH (n) WHERE NOT (n)--() ` → **0**.
- **But 42 of 62 outlook threads have NO `WITH` correspondent** (self-to-self / owner-only
  threads after the owner is pruned). Query:
  `MATCH (t:Thread {platform:'outlook'}) WHERE NOT (t)-[:WITH]->(:Correspondent) RETURN count(t)` → 42.
- These "float" with only `IN`/`MENTIONS` edges and no counterparty. Root cause is
  downstream of (c): once messages fold per correspondent conversation, a thread links
  to the actual person instead of being one lone message with the owner pruned to nothing.

### (b) Owner / sender — CORRECTION to my earlier read
- **Owner IS correct**: `fred downing` = 34 `is_self` rows → `q1fred@outlook.com`. ✔
- **BUG: `Dave Sartori` is ALSO `is_self: true` (8 rows).** A second display name is being
  folded into the owner set. Cause to investigate in `_derive_owner` / `_owner_evidence` /
  `_apply_owner` (`outlook_pst.py` L220-260, L305-315, L583-640): the `owner_names` set is
  being matched too loosely, OR `_owner_evidence` returns a second mailbox and
  `sent_rows` is over-marking. Must end with exactly ONE owner (`q1fred@outlook.com`).
- `W57th AI` is just one of several normal non-self correspondents (AxiomLC, big Fraink,
  Dave S | Ltcc13). My earlier "all W57th AI" claim was a 3-row sample artefact — ignored.

### (c) Email/Outlook threading — THE core bug
- **Symptom:** 62 outlook messages → **62 threads**. Identical base subjects split:
  `cup final` → 6 threads, `alan - yo` → 4, etc. Each message is its own thread.
- **Root cause (measured):** `conversation_index` (`get_conversation_index()`) is
  **unique PER MESSAGE** in this PST (e.g. `01dd84ef6652...` vs `01dd84efa92a...` for two
  "Re: cup final" mails). `_thread_id()` (`outlook_pst.py` L363-382) tries `conv:` FIRST,
  so every message gets a unique thread and the `subj:` fallback is never reached.
- **Fix direction:** prefer the standards chain (`references` → `in-reply-to` →
  normalised **subject**) BEFORE trusting `conversation_index`, or only use
  `conversation_index` when it repeats. Subject-normalisation already strips
  `Re:/Fw:` (`_normalise_subject`, L385) — it just never runs because `conv:` wins.
- **Requirement quoted from user:** IMAP *and* Outlook `.pst` must FOLD the same email
  conversation (same subject thread, same correspondents continuing) into ONE Thread.
  Same applies to `email_imap.py` — check its thread-key logic too for parity.
- Once folded: threads gain real `WITH` correspondents, so (a) largely resolves.

### (d) Thread title carries a date
- Titles read `"checking in; 12-06-2026"`. The `; <date>` is in the source subject /
  added downstream — confirm whether the writer (`thread_display_title`) or the PST
  subject supplies it. A folded thread should have ONE stable title, not per-message dates.

---

## Order of work (pending user sign-off on code)
1. (c) thread folding in `outlook_pst._thread_id` + parity check in `email_imap`.
2. (b) collapse owner to a single address; stop `Dave Sartori` being `is_self`.
3. (d) title stability after fold.
4. (a) re-verify `WITH` coverage after 1–3.
5. #1 `mention_count`: comments + phantom `Person` entry (docs-only unless told otherwise).

## Not done / open
- Embeds: 0 / 1,557 — semantic search returns nothing until Embed Ingest.

---

# EVAL — cleaner PST (2026-12-07, 4.3 MB) — pre-ingest notes

New `backup.pst`: Inbox 17, Sent Items 33, Calendar 3 (skip), US holidays (skip),
Junk 2 (skip). Owner `q1fred@outlook.com` / `fred downing`. **No Dave Sartori** — the
old ambiguity is gone, so owner resolution should collapse cleanly to one address.

## What the new PST proves about the pipe (measured)

1. **Sent side has ZERO transport headers** (`From`/`To` = None). Recipient lives ONLY in
   MAPI `PR_DISPLAY_TO` (0x0E04). All 50→33 Sent rows carry it. => (a) fix is mandatory:
   read 0x0E04 / 0x0E03 CC / 0x0E02 BCC into recipients when headers are absent.
2. **`PR_DISPLAY_TO` is sometimes wrapped in literal single quotes**: observed
   `"'axiom@loftcoin.net'"` and `"'Ltcc13@yahoo.com'"`. MUST `.strip("'\"")` + strip
   whitespace before use, or the Correspondent key gets a quote char in it.
3. **Standards chain is nearly empty here**: Inbox has References on 5/17, In-Reply-To on
   1/17; **Sent has 0 References, 0 In-Reply-To**. So references/irt CANNOT fold this
   mailbox — the subject+party rule is the only thing that can. Confirms the design.
4. **Subject variants in the wild**: `"Re: wheres the leaflet"` (Inbox) pairs with
   `"wheres the leaflet"` (Sent); also `re:` lowercase and `RE:`. `_normalise_subject`
   already strips leading `re|fw|fwd|aw|sv:` repeatedly (both adapters have an identical
   copy) — MUST verify it strips repeated `Re: Re:` and mixed-case `re:RE:`.
5. **Clear cross-side pairs exist** (the fold targets):
   - Inbox `Re: wheres the leaflet` from `axiom@loftcoin.net` ↔ Sent `wheres the leaflet`
     to `axiom@loftcoin.net` — same subject base, same party `axiom@loftcoin.net`.
   - Same for Sunday drive, payment cleared, Austin logistics, Biscuit checkup, Sox
     tickets, your deadline, bench ready, migration kit arrived, weekend, paint chips
     arrived, generator serviced, watch worth a look, stove is in, vending machine saga,
     cup final thoughts — each an Inbox `Re:` + a Sent plain-Subject to the same address.

## The user's folding rule — EVALUATED

> all same Subject + same Corr = thread, folded in.
> same Subject + DIFFERENT Corr (was cc'd) = accept a SEPARATE thread folded to itself
>   with that Corr; body nodes still connect to BOTH threads.
> Thread TITLE cannot duplicate. Cannot be a Messenger-style GROUP thread — a cc is not
>   a group.

**Verdict: workable, with rules —**

- **Thread key = hash(normalised_subject + sorted(counterparty_keys))**, owner EXCLUDED
  from the counterparty set. Counterparty = the non-owner party:
    - received mail → sender address
    - sent mail → PR_DISPLAY_TO address(es)
  This naturally folds "Re: X from Alice" with "X to Alice" (same base, same party).
- **Same subject, different party** ⇒ different key ⇒ separate Thread, each `WITH` its
  own Correspondent. Correct: two independent 1:1 conversations. Do NOT model as group.
- **Body entities (Place/Org/Product) still span both**: they hang off MESSAGE via
  `MENTIONS`, and each message is `IN` its own thread — so the entity node is shared
  automatically. No change needed; it falls out of the current writer.
- **Title uniqueness**: title = subject base. Two threads with the same base but different
  parties would collide on the canvas. Fix: append a short disambiguator ONLY when a base
  is reused for a different thread — e.g. `"invoice query"` vs `"invoice query · Alice"`. A
  writer-side post-pass, not an adapter concern.
- **Never group**: a cc'd third person on a subject is NOT a group chat. Keep
  `kind=personal_chat`, `is_group=False`; the extra cc just becomes another party on that
  SAME thread if the subject+party key matches, else its own 1:1. (Open Q: should a Cc'd
  mail fold into the primary 1:1 thread, or spawn a 1:1 to each? See below.)

### Open question for the user (cc semantics)
If Alice mails Me and ccs Bob, is Bob's view a thread `Me↔Alice (cc Bob)` or a separate
`Me↔Bob`? The cleanest: the thread key uses the PRIMARY recipient (To:), and Cc people are
participants but not key-splitters. Then Bob sees the same thread via a `WITH` edge without
forking it. **Recommend: key on (subject, To-party); Cc adds `WITH` participants.**

## #2 — Re:/Re:Re: stripping — EVALUATED
- Both adapters already have `_normalise_subject` with a loop stripping
  `re|fw|fwd|aw|sv` prefixes, so `Re: Re: X` and `re:RE: X` collapse to `X`. Good baseline.
- Gaps to close: (i) localised `Antw:` (DE), `Vs:`/`Sv:` variants may be missing — check
  the regex against real Outlook subjects; (ii) trailing `(was: old subject)` from some
  clients; (iii) whitespace-only differences already handled by `" ".join(split())`.
- Verified the regex is regex-`re.I` and loops until stable — correct for `Re:Re:Re:`.
- **Action:** unify the two `_normalise_subject` copies into `canon`/one helper so PST and
  IMAP strip identically (they are duplicated today and can drift).

## #3 — "Exclude Owner-sent with no reply" — EVALUATED
- Current gate: `_drop_spam_threads` drops >10-message threads with no `is_self` reply
  (spam shape). Applies to email + outlook (`_SPAM_THREAD_PLATFORMS`).
- Proposed new gate: drop threads where the Owner SENT but got NO reply (one-way blasts).
  **Recommend: OFF by default, opt-in toggle**, because:
    - It would delete exactly the Sent-only threads that (a) is about to attach
      Correspondents to. Once (a)+(c) land, a Sent-only 1:1 is a *real* thread to a real
      person (e.g. `wheres the ballgame` to axiom) — not spam. Dropping it would lose
      legitimate outbound mail.
    - The axis differs from spam: spam = long inbound, no reply BY owner; this = owner
      sent, no reply TO owner. Different meaning, must be a separate toggle (§3 rule:
      don't merge two rules into one toggle).
- If added: separate flag `exclude_unanswered_sent`, email+outlook only, default False.

## email_imap parity — how it handles threading today (for mirroring)
- `thread_key` (L328): References → In-Reply-To → normalised subject → folder fallback.
  Same priority chain as the PST SHOULD use. It does NOT include the counterparty in the
  key — so IMAP today would merge two different people who reused a subject. Adding
  (subject+party) here too is the parity work.
- `_parse_raw` (L485-540): counterparty `others` = To+Cc addresses; `is_self` by
  sent-folder or account-address match. Chat title = subject. No party in the key.
- **Parity change:** both adapters get the SAME `thread_key(subject, counterparties)`
  helper. IMAP is closer to correct (has To/Cc), PST needs PR_DISPLAY_TO first.

## Confirmed build order (after user's cc decision)
1. PST: read MAPI PR_DISPLAY_TO/CC/BCC (+strip quotes) → recipients → mint Correspondent.
2. Shared `thread_key = f(normalised_subject, sorted(non-owner counterparties))` in both
   adapters; drop `conversation_index`-first in PST (keep as last-resort only).
3. Title-uniqueness post-pass in writer.
4. Optional gate #3 as a separate opt-in flag.

---

# IMPLEMENTED (2026-12-07)

- **`relate_comms/threads.py`** (new): `normalise_subject()` (unified, strips Re/Fw/localised,
  `[list]` tag, `(was: …)`), and `thread_key(subject, party)` = hash of
  `(folded subject, folded party)`. **No time window.**
- **`outlook_pst.py`**:
  - reads MAPI `PR_DISPLAY_TO`/`CC`/`BCC` (0x0E04/3/2) when headers name nobody, strips
    `'…'` quotes, splits multi-recipient;
  - `_learn_names()` pre-pass builds `display_name → address` so a Sent `disp_to='AxiomLC'`
    meets the Inbox `AxiomLC <Axiom@loftcoin.net>`;
  - `_party_key()` = address if present, else name mapped through `name_to_addr`; **no
    canon** (canon mangles `big Fraink`→`big`);
  - party is **direction-aware**: received→sender, sent→first recipient (Cc excluded);
  - `_thread_id()` now ignores `conversation_index` and `references` (per-message /
    misleading here) and returns `threads.thread_key(subject, party)`.
- **`email_imap.py`**: `thread_key(message, fallback, party)` + party computed after
  `is_self` (sent→first To, received→sender); same shared rule.

## Measured result
- **PST backup.pst: 55 msgs → 37 threads** (was 1 thread/msg), 16 multi-msg, no thread
  mixes two distinct non-owner senders. `watch worth a look` correctly splits Fraink's
  reply from Axiom's conversation.
- **email_eml sample world: 145 msgs → 27 threads**, 23 multi-msg ("The schema change" 12,
  "Invoice 4471" 12). Correct folding.
- Tests: `test_outlook_ingest` 18 pass, `test_email_slots`+`test_imap_state`+`test_spool_`
  `scaffold`+`test_stage_replace` all pass (43 pass, 1 skip).

## cc rule — implemented as agreed
Key uses the single primary party (To/received-sender). Cc is NOT in the key, so a silent
cc never forks. A cc who replies becomes a message's *sender* → its own `(subject, party)`
thread mints naturally. No new edge type needed.

## STILL TO DO
1. ~~Title uniqueness post-pass~~ **NOT NEEDED — already handled.** `writer._title_ordinals`
   keys `(platform, name, start-date)` and appends `#n` on collision. Verified: two
   `watch worth a look` threads get `…; 12-07-2026` and `…; 12-07-2026 #2`; **0 duplicate
   titles** across PST (37 threads) and email world (27 threads). Leave as is.
2. **Verify owner is excluded from party** for a self-to-self subject (rare); today a
   self-only thread keys on the recipient, fine.
3. ~~Optional gate #3~~ **DONE.** `_drop_unanswered_sent` + `exclude_unanswered_sent` /
   `unanswered_sent_platforms` in `ingest.py` + `tools.py` + UI toggle (off by default).
   Rule: >=1 `is_self` row and NO non-owner row. Email/Outlook only. Separate flag from
   the spam gate (opposite axis). Measured on backup.pst: 37 → 19 threads when on.
4. #1 `mention_count` phantom `Person` in `nodeTypes.js` + comments (docs-only). **DONE**
   (comment clarifies `Person` reserved; `mention_count` is entity/body-node only).

## DONE this session
- Threading fold (subject+party) — PST 55→37, email 145→27, no mixed-party threads.
- `test_sample_writer.py` layout drift fixed (`_artifact()` resolver): 18→0 failures.
- Flaky `test_fuzz_shares_are_achieved` bound made sample-size aware (3σ), stable.
- Gate #3 implemented end-to-end (ingest + tool + UI) with tests; off by default.
- Full suite on touched files: 95 passed, 1 skipped.

## Pre-existing failure (NOT from this work)
Non-layout `test_sample_writer` failures were resolved. The only residual was the
statistical fuzz bound (seed-dependent), now made tolerant. No known red left on the
touched surfaces.

---

# BUG FOUND — "Delete Embeds" does not delete `emb_profile` (2026-12-07)

Measured round-trip on the live store:
- Baseline (no embeds): **3.1 MB**, 0 embedded.
- After Embed: **42.9 MB** (1,084 msg `emb` + 838 `emb_profile`).
- After **Delete Embeds** (flush): UI log `flush done · 42.9 -> 28.7 MB`, and
  `embed_status` says `embedded: 0, missing: 1557, ready: false` — looks clean.
- **But the Store is still 28.7 MB, and `MATCH (n) WHERE n.emb_profile IS NOT NULL`
  returns 838 nodes** (Thread 277, Correspondent 199, Place 104, Org 128, Product 130).

**ROOT CAUSE — `relate_comms/tools.py:2229` (`flush_embeddings` rebuild):**
```python
props = {key: value for key, value in (node["props"] or {}).items()
         if key not in ("emb", "emb_skipped")}   # <-- emb_profile MISSING
```
The rebuild strips `emb` and `emb_skipped` only. **`emb_profile` passes straight through**
into the fresh file, so 838 profile vectors survive a "delete every vector" flush. That is
the ~25.6 MB the user flagged as "overhead" — it is NOT JSON/text vector encoding; it is
profile vectors never deleted.

**SECOND DEFECT — `embed_status` masks it.** It counts `emb` only
(`MATCH (m:Message) WHERE m.emb_skipped IS NOT NULL` / `m.emb`), so it reports the store as
fully un-embedded (`embedded: 0`) while 838 `emb_profile` vectors remain. The report must
count BOTH `emb` and `emb_profile` so a flush that leaves either is visibly incomplete.

**FIX (pending user go-ahead):**
1. `flush_embeddings` strip list → `("emb", "emb_profile", "emb_skipped")`.
2. `embed_status` → count `emb_profile` alongside `emb`; `ready` only when both are clear.
3. A test: build with both vector kinds, flush, assert **zero** nodes carry `emb` OR
   `emb_profile`, and the file is close to the no-embed size.

**NOTE for the earlier "why not all embeds reclaimed" question:** the first flush
(62.1 -> 39.8) and this one (42.9 -> 28.7) both under-reclaimed for the SAME reason —
profile vectors are never stripped, so a flush can only ever remove the message `emb`.
After the fix, a delete-embeds flush should return the store to ~3 MB.

## PRE-EXISTING failure (NOT from this work) — flag to user
`tests/test_sample_writer.py` has ~18 failures expecting the OLD nested `out/<platform>/`
layout (`generated/messenger/messenger_zip/...`) while the writer emits FLAT
(`out/messenger_zip/...`). Confirmed by building fresh: messenger nested?=False flat?=True.
Unrelated to threading; needs a test-layout refresh (or the tests were written for a
layout the writer never adopted). Do not conflate with the PST work.

---

# EVAL — RANDOMITY PST (2026-12-07 22:03, 4.3 MB) — the edge-case stress test

Inbox 20, Sent Items 35, Junk 2 (skip), Calendar/US-holidays (skip). Owner
`q1fred@outlook.com` / fred downing. This file deliberately packs the hard cases; it is
the acceptance test for the threading rule.

## Every randomity in it (measured) → what the rule must do

| # | Randomity | Messages | Required behaviour |
|---|---|---|---|
| R1 | **Same subject, 3 different senders** `Re: watch worth a look` | Inbox ×3 (AxiomLC 19:43, big Fraink 19:56, AxiomLC 19:59) + Sent ×2 (`watch worth a look`→axiom 19:43, `RE:…`→'AxiomLC' 19:55) | Fold Axiom's two Inbox + owner's two Sent into ONE `owner↔axiom` thread. **big Fraink's 19:56 is a SEPARATE thread** `owner↔fraink` (Fraink replied → he gets a thread). Naive subject-fold would wrongly merge Fraink into Axiom's — the rule must not. |
| R2 | **`disp_to` is a display NAME, not an address** | Sent `RE: watch worth a look`→`'AxiomLC'`; `hey guys`→`'W57th AI'` | `_addresses()` needs `@`, so a name-only recipient yields NO address. Must resolve the name via `canon(kind=person)` to `person:<name>`, so it folds with the Inbox side's display name (`AxiomLC <Axiom@…>`). |
| R3 | **Quote-wrapped recipient** | Sent dto `'axiom@loftcoin.net'`, `'info@fraink.app'`, `'Ltcc13@yahoo.com'` (literal single quotes) | `.strip("'\" ")` before use, else key carries a quote. |
| R4 | **Case-variant prefix** | Inbox `Re: cup final thoughts` vs Sent `re: cup final thoughts` | `_normalise_subject` is `re.I` → already equal; verify. |
| R5 | **Trailing-space subject** | Sent `'w57th '` | `" ".join(split())` strips it; unique subject, no partner → own thread `owner↔w57th.agency`. |
| R6 | **Junk bounces name a DIFFERENT mailbox** | Junk `Undeliverable: Sox tickets/Biscuit checkup`, From MAILER-DAEMON@yahoo.com, dto `davesartori@gmail.com` | Junk is skipped (`_SKIP_FOLDER_NAMES`); owner derived from Inbox/Sent, NEVER Junk. Confirms owner logic must ignore Junk. |
| R7 | **Subject reused across a real fork** | big Fraink `Re: watch worth a look` 19:56 sits BETWEEN Axiom's msgs | Party in the key is what saves it. Confirms subject-only is wrong. |
| R8 | **`Re:` only on one side** | Inbox `Re: wheres the leaflet` (Axiom) ↔ Sent `wheres the leaflet`→axiom | Normalised base equal + same party ⇒ fold. Core case. |

## The threading rule — FINAL (synthesised w/ sub-agent, JWZ + RFC 5256 + heuristics)

Priority to compute `thread_key` per message:
1. **`references` newest → `in_reply_to`** (authoritative when present; rare here: Inbox
   5/17 refs, Sent 0).
2. **`(normalised_subject, canonical 1:1 party)`** — the workhorse for this file.
   - party = the ONE non-owner correspondent of the message:
     - received → `From` address/name
     - sent → `PR_DISPLAY_TO` single recipient (strip quotes)
   - key = `_stable("thr:" + base + "\x1f" + party_key)`. Owner excluded.
3. **cc rule (user's decision):** a Cc recipient is a participant but does NOT split the
   key UNLESS that address later appears as a `From` (they replied). Implemented as: key on
   To-party; at writer time, add Cc as `WITH` participants; if a message with that addr in
   `From` exists for the same subject, its own step-2 key already mints the separate thread.
   → "silent cc: no thread; cc who replies: own thread" — exactly the ask, no new edge type
   needed.
4. ~~time window~~ **User decision: NO time window.** Same subject + same party folds
   regardless of date — a subject can recur a year later in the real world and is still
   that conversation. (Date still orders messages within a thread; it does not split it.)
5. empty-subject → key on participant pair only.

**Titles:** shortest non-empty normalised subject per thread; writer post-pass appends a
short party/date disambiguator ONLY when two threads share a base
(e.g. `watch worth a look · big Fraink`). Guarantees uniqueness without a group thread.

**No group type:** a cc'd third party is NOT `is_group`; keep `personal_chat`.
`is_group` stays reserved for real multi-party threads (Telegram/Messenger/WApp groups),
where every member is a first-class To-party.

## Why conversation_index must be demoted (re-confirmed)
`get_conversation_index()` is per-message in these PSTs → using it first = one thread per
message. Keep it ONLY as an absolute last resort (after subject+party), and only if two
consecutive messages actually share it.

## Adapters to change (both, identically)
- `outlook_pst.py` `_thread_id` (L363) + `_parse_message` recipients (add MAPI
  PR_DISPLAY_TO=0x0E04 / PR_DISPLAY_CC=0x0E03 / PR_DISPLAY_BCC=0x0E02, strip quotes,
  name-only → canon person).
- `email_imap.py` `thread_key` (L328) + `_parse_raw` `others` — add party to key.
- Shared helper (put in `canon.py` or a small `threading.py`):
  `thread_key_for(base, party_keys, ts)`, and one `normalise_subject()` (kill the two
  duplicate copies).

## Acceptance test (this PST, expected thread count)
- `owner↔axiom`: wheres the leaflet, cup final thoughts, Sunday drive, Austin logistics,
  payment cleared, watch worth a look (Axiom's lines), invoice query, weekend in Austin …
- `owner↔fraink`: stove is in, vending machine saga, **watch worth a look (Fraink's own)**, …
- `owner↔ltcc13`: your deadline, Biscuit checkup, Sox tickets, generator serviced, …
- `owner↔w57th.agency`: bench ready, migration kit arrived, weekend, w57th, hey guys …
- NO thread has 0 correspondents (fixes (a)); NO two threads share a title.
Expected outlook threads >> 1 but << 55 (≈ number of distinct base+party pairs).

## Open decision still (one)
Time-window: **resolved — NO window** (user 2026-12-07). Fold on subject+party unconditionally.
