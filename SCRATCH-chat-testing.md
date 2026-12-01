# Scratch — testing the chat against the search bar

## Done and working (2026-12-01)

Everything below is verified and tested. Kept as one table so the long sections are history,
not instructions.

| thing | state |
|---|---|
| `run_query` — 20 templates, `qwen3.5:4b` | works. 22 → 20; `about` tags ≤ 40 chars |
| Prompt | 1,885 chars, budget 1,900. No Cypher; ontology + vocabulary + routing |
| `-auto-` budget | ~7.0k against `num_ctx 8192`. **16k was never needed** |
| Tool schemas | 3,181 → 2,830 |
| `SHOW:<key>` in the Viewer | every model told; key shape checked, not store-looked-up |
| A bad pin | falls back to `-auto-` with a note; no longer a 400 that locked the panel |
| A wrong thread key | refused with the real key, instead of 0 rows |
| A name question | routed to `run_query`/`find_person`, not fulltext |
| `min_platforms` | refused below 2 |
| UI | spinner in the search box; Organization glyph replaced; boot log dismisses on a
  backdrop click; vector pin reads "Vector" |

Full suite: **770 passed, 10 skipped**.

**Corrections this work produced, all verified against the store:**

- `:Merged` is on Correspondent, Place, Organization, Product — **never a Thread**.
- `display_name` holds the **raw** name (`Larry Iversen`); the `key` is normalised
  (`person:lawrence iversen`). So `find_person` searches `display_name`, not the key.
- Email keys split like every other platform: `email:m_<id>` Thread, `email:m_<id>:<msg>`
  Message.
- Only `Message` has `emb`. Thread/Correspondent/entity vectors: **0**.

**Known limits, accepted:**

- `lfm2.5:8b` cannot finish a turn — it reasons for 60 s, calls the tool, then the reply is
  cut off mid-thought. Keep it off chat testing.
- A `SHOW:` key with trailing words (`SHOW:person:hugo shaw my friend`) opens as the whole
  string and reports `wrong node key`. Visible, self-correcting; not handled.
- A nickname sharing no substring with the stored name is unfindable by name.
- Vector search returns 40 messages with no score floor and no node ranking. **Next job** —
  see below.

---

## Next: vector search — hybrid nodes-first

`search_vector` returns `limit` messages, always, relevant or not. Measured: `garmin` →
5 good hits then `have a good one` at 0.751; `almeida` → 1 Thread then 40 unrelated messages.

Agreed shape: **BM25 on the term → any full node carrying it ranks first → messages after.**

Constraints from the consumers:

- `hits[]` stays a flat list of rows; UI, chat and MCP all read it and nothing else.
- Node rows carry `type` so `ResultRow` opens the right pane (a Correspondent row with no
  `thread_key` currently opens as a *Message* — the one real break).
- `count` stays message count; add `node_count`. A 4B must not read "40" when nodes are
  included.
- MCP needs no change — it gets a richer `hits` and ignores the new key.

Prompt line to add: *search_vector returns matching nodes first (no score), then messages
with scores.*

**Not built yet.** Two facts to fix alongside it: `screen_body` kept `have a good one`
(noun + verb), and there is no score threshold.

---

# Part 1 — run log

## Turns observed — 2026-12-01 (the routing and Viewer failures)

| time | pin | call | result |
|---|---|---|---|
| 10:11 | `-auto-` | `search_fulltext "Larry Almeida"` | 1 thread, then `empty reply` — lfm2.5:8b cut off |
| 10:12 | `-auto-` | `search_fulltext "Lawrence Gibbs Larry"` | **0 rows.** Three words; "Larry" is in no body |
| 10:14 | vector | same query | 5 nearest, none relevant; model then invented a denial |
| 14:51 | fulltext | `"Eric McLaughlin"` | **correct** — `shown` a thread |
| 14:55 | `run_query` | `thread_entities` + a thread **title** | 0 rows → model invented ":MENTIONS does not exist" |

Two fixes came out of this: names route to `run_query`, and a thread slot is checked
against the store. Both in the Done table above.

## How to read a turn

`store/profile/chat.activity.jsonl`, one line per turn, self-pruning at 200.
`GET /api/chat/trace` reads the same file without draining it.

Fields that matter:

| Field | Why |
|---|---|
| `model` | which of the three was selected |
| `pinned` | `null` = `-auto-`; a name = that tool only |
| `tools` | what was *offered* — must be the one-item list when pinned |
| `calls[].args` | what the model wrote. **Compare against the typed prompt** |
| `calls[].ok` | false if the tool returned `{"error": ...}` |
| `decision_ms` | the model choosing + writing args |
| `answer_ms` | the second pass, writing prose from results |
| `reply_chars` | 0 with `error` set means it failed, not answered |
| `error` | absent on success |

`calls[].result` is **not** in the trace — only name, args, ms, ok. Hit counts are therefore
not recoverable from the log. That is limitation #1 (see Part 2, L1).

## Turns observed — 2026-11-29, 20:33 → 21:47

| time | model | pinned | call | ms (dec/ans) | outcome |
|---|---|---|---|---|---|
| 20:33 | lfm2.5:8b | run_cypher | cypher on `:Node` — **schema hallucination** | 80/49 | ok, 55 chars |
| 20:36 | lfm2.5:8b | run_cypher | **none** | 72/0 | 238 chars of prose |
| 20:39 | lfm2.5:8b | search_vector | `"anthropic"` | 20/36 | ok, 102 chars |
| 20:49 | lfm2.5:8b | -auto- | `kb` | 24/16 | ok, 64 chars |
| 20:50 | lfm2.5:8b | -auto- | `kb` | 13/15 | ok, 72 chars |
| 20:54 | lfm2.5:8b | run_cypher | **`search_vector` called while pinned to run_cypher** | 39/48 | **error: empty reply**, 0 chars |
| 21:07 | qwen3:1.7b | run_cypher | **none** | 13/0 | 109 chars — the known print-the-query failure |
| 21:30 | lfm2.5:8b | -auto- | cypher `(:Person)-[:CONNECTED_TO*1..5]` — **also not in schema** | 66/36 | ok, 156 chars |
| 21:32 | lfm2.5:8b | search_fulltext | `"Dublin"` | 19/48 | ok, 87 chars |
| 21:44 | qwen3.5:4b | search_vector | `"Boberry Strategic Alliance person thread message"`, limit 10 | 29/53 | ok, 281 chars → **reported nothing** |
| 21:47 | qwen3.5:4b | search_fulltext | `"Gibbs platform"` | 29/34 | ok, 398 chars |

### Findings from the log alone

**F1 — a pin does not constrain the model's choice.** 20:54: pinned `run_cypher`, the model
called `search_vector`. The trace records `ok: false` with `ms: 0.0` — the call was refused by
`_call_tool`'s allowlist check and never reached the store. Then the turn died with
`empty reply`. So the allowlist holds (good), but a wrong choice produces a *dead end*, not a
recovery. The user sees "no answer". Nothing tells the model to retry with the right tool.

**F2 — the schema in the prompt is not being followed.** Both cypher turns (20:33, 21:30) used
node labels and edge types that do not exist (`:Node`, `:Person`, `:CONNECTED_TO`). Both
returned `ok: true`. Either the query silently matched zero rows, or `run_cypher` does not
surface "unknown label" as an error. A turn that finds nothing should not read as a success.
This needs checking against `run_cypher`'s behaviour on a bad label — a deterministic test
can settle it today with no model involved.

**F3 — `-auto-` never leaves `kb`.** Both `-auto-` turns called `kb` (24 s and 13 s of
decision). Neither went near the data. For a data question that is the wrong routing, and
`kb` is the cheap default the model falls back to. `answer_ms` of 15 s for 64 characters is
also poor value.

**F4 — `Boberry` (the case under investigation).** Pinned `search_vector`, args exactly the
typed string, `ok: true`, tool ran in 4.6 s. Reply: 281 chars saying nothing was found.
Reproduced outside the chat: `search_vector` returns 10 hits, and the row sought —
`email:m_27906d50eb723cb1`, sender "Berry", snippet ending
`*Thanks & Regards,BoberryStrategic Alliance Manager*` — is **rank 4 at score 0.7030**.
Top hit is 0.7237 and it is irrelevant ("I don't touch BOVRIL any more"). The score band
0.694–0.724 is flat: **there is no signal in the ranking.** The model was handed ten
neighbours, none of which look like a Boberry thread, and said so. It was not lying; the
tool cannot express "nothing found", and it cannot express "one of these is right despite the
order".

Same query through fulltext is untested — that is the obvious next comparison.

**F4 RESOLVED (2026-11-30): wrong tool, not bad data.** `search_fulltext 'Boberry'` returns
the email at **rank 1** (score 0.6167). `Boberry` is a literal in two email bodies:

```
MATCH (m:Message) WHERE toLower(m.body) CONTAINS 'boberry'  ->  2 rows
```

Both are `email:m_27906d50eb723cb1`, sender "Berry". So vector did not fail to find it — it
found it at rank 4 behind noise, and the chat had been told by the prompt to prefer
`search_vector`. **The prompt caused this.** It now says `search_fulltext first` for a word
the user typed.

## Turns observed — 2026-11-30, 09:01 → 09:10 (the tests that found the schema bugs)

| time | prompt | pinned | call | rows | verdict |
|---|---|---|---|---|---|
| 09:01 | phone number | fulltext | `+447700926344` | 1 | **correct** — 1 thread, 5 messages |
| 09:04 | same, repinned Semantic | search_vector | **none** | — | asked app-vs-data clarification. Defensible, wasteful |
| 09:05 | zoom | search_vector | limit 20 | 20 | **mostly wrong rows** — "sent it over", "have a good one" |
| 09:06 | zoom | search_vector | limit 10 | 10 | better, still padded |
| 09:10 | zoom products (relational) | run_cypher | `:Product {name: 'Zoom'}` | **0** | **false negative, then `empty reply`** |

**F6 — `:Product {name: ...}` returns zero rows and no error.** The property is
`display_name`. Cypher does not distinguish a typo'd property from an empty result, so a
fact that exists (`Zoom` 3 mentions, `Zoom Rooms` 4, 8 messages via `:MENTIONS`) reported as
absent. This is the single most expensive defect found: it cost a full turn *and* produced a
wrong answer with no error signal.

**F7 — `:Person` and `:Node` do not exist.** `MATCH (n) UNWIND labels(n)` returns only
Message, Thread, Correspondent, Organization, Product, Place, Merged, Attachment. The
prompt listed `:Person` among the nodes. Two turns died on it. **Fixed 2026-11-30** in the
prompt, `kb("graph-schema")`, `run_cypher`'s docstring, the MCP instructions and `SCHEMA.md`;
four tests in `test_chat.py` now assert the corrected claims.

**F8 — the real answer to 09:10, found with MCP, not the chat.** One query:

```
MATCH (m:Message)-[:MENTIONS]->(p:Product) WHERE toLower(p.display_name) CONTAINS 'zoom'
  -> 8 messages, 2 products (Zoom 3, Zoom Rooms 4)
```

This is the comparison the scratch pad exists for. Two turns were spent by the chat; one
tool call answers it if the property name is right. **The failure is not the tool, it is the
name in the prompt.**

**F9 — the phone-number turn got the content right and the attribution wrong.** It reported
"the sender of this thread is explicitly listed as the number, no name". The messages carry
`sender_name: "Ada Gaines"` on the `is_self: false` rows (3 self / 2 from Ada). The model read
the thread title and the hit row, not the messages — a nested property two fields away.

**F5 — a refusal defeats the second pass.** 20:54's empty reply came from the *answer* pass
having nothing to work with. `_run_turn` appends the model's bad tool call, the tool result
becomes an error string, and the model is asked to answer from it. Worth reading what it is
actually told (Part 2, T4).

---

## The `shown` field — 2026-11-30, first working implementation

The one case where the model *can* put a specific node in the Viewer. Not a tool: a reply
convention, `SHOW:<key>`. **The per-model gate was removed 2026-11-30 — every model is told.**

**Two bugs, both found by running it and neither visible in the source.** This is the
argument for a live turn over a code review:

1. **The marker became the whole reply.** `qwen3:8b` emitted 22 characters — only
   `SHOW:messenger:9000004`. The pane opened correctly and the user saw a blank bubble. The
   empty-reply guard in `chat()` runs on the *un-stripped* text, so it could not catch it.
   Fixed by "in addition to your answer, never instead of it" + a fallback sentence.
2. **The tightened prompt moved the marker mid-sentence.** `…6 messages. SHOW:…` on one
   line defeated a line-anchored regex, so `shown` came back `None` and the Viewer listed
   one row. Fixed by matching end-of-sentence as well.

**The pattern to remember:** prompt text and parser shape are one contract. Tightening one
without checking the other produced a green suite and a wrong pane.

**What was unproven, and is now resolved.** Only `qwen3:8b` had been seen emitting the
marker; `lfm2.5:8b` was never told because the gate held only one model. **The gate is gone
(2026-11-30): every model is told, and verification is the only guard.** Measured the same
day, `qwen3.5:4b` copied `messenger:9000004` verbatim out of a tool result while never being
asked — the list withheld a feature, not a risk.


## Part 2 — test scratch

## What "real" means here

Two tiers, **both against the live Ollama and the live store**. Tier 1 asserts on *our*
plumbing; Tier 2 records what the model chose. Neither is a pass/fail verdict on model
intelligence — that is not a thing a test can hold.

| | Runs against | Asserts | Stable? |
|---|---|---|---|
| T1 | real Ollama + real store + real `chat.py` | args reach the tool, rows come back, keys round-trip, allowlist holds, trace written | yes |
| T2 | same | which tool fired, hit overlap vs search bar, latency | no — **recorded to a table** |

T1 catches code regressions. T2 produces the matrix in `HANDOVER.md` §1. T2 must never be
`assert`ed on model choice; it will flap.

## Limitations found while writing this

**L1 — the trace cannot answer "did the tool return anything".** ~~`calls[]` stores name, args,
ms, ok.~~ **FIXED 2026-11-30.** `calls[]` now carries `n`, `count`, `truncated`, `top_score`,
`low_score`, `keys` and `fed_chars`/`fed_truncated`; the turn carries the full `reply`,
`answer_chars`, and `viewer: {row, count, keys, openable}`. So F4 below is now diagnosable
from the log alone: `n: 10` + `viewer.row: true` + a 281-char reply that denies it.
`summary()` adds `turns_with_hits` vs `turns_with_viewer_rows`.

One caveat, found while doing it: **the existing 12 rows are not retro-fitted.** They have no
`n`, so a `summary()` across the old and new rows undercounts. Rotate the file, or read only
rows after the fix.

**L2 — a pinned turn that calls a different tool is unrecoverable.** F1. The allowlist
returns `{"error": ...}` to the model, which then has to answer from an error. It cannot
retry because `_run_turn` allows one tool round and drops `tools` on the second pass. Options:
(a) let the model see the error and retry once on the pinned tool (a second round, bounded),
(b) fail the turn with an actionable message ("the model tried search_vector instead of
run_cypher — try again"), (c) leave it, but the trace should distinguish "wrong tool" from
"empty reply". Currently it says `empty reply`, which points at the wrong cause.

**L3 — search has no confidence floor.** F4. `search_vector` returns `limit` neighbours always.
No `min_score`, no "weak match" flag. Both the chat and the search bar would benefit; the
chat actively misleads without it. Suggested: return `weak: true` when `top_score` is under a
threshold (the Boberry top of 0.72 is a good calibration point), and put that in the tool
result so the model can say "nothing confident — closest was X".

**L4 — `_for_model` drops `score` when it truncates.** `chat.py` L401-416 keeps
`hits_returned` and `hits_sample` (3). For search that means the model sees three hits and not
the one at rank 4. Combined with L3 this is how "nothing found" happens with hits present.

## T1 — deterministic assertions, live stack

Each of these should pass against Ollama whether or not the model behaves.

**T1 is partially DONE (2026-11-30), without the fake model.** The trace now records `n`,
`top_score`, `keys`, `viewer` and `fed_chars`, and `chat_viewer.viewer_rows` mirrors
`collectHits`. `tests/test_chat_trace.py` covers T1.8's helper, the Viewer mirror and the
hit/ignored distinction. **T1.5 and T1.6 — real tool, real store, fake choice — are still
unbuilt.**

| # | Assertion | Model-independent because |
|---|---|---|
| T1.1 | `pinned="search_vector"` → payload `tools` has exactly one entry, named `search_vector` | payload is built from `allowed`, not from model output |
| T1.2 | `-auto-` / `None` → four tools, in `_CHAT_TOOLS` order | same |
| T1.3 | pinned `run_cypher` → last message is `system` and contains `Do not print the query` | already tested, mock only — needs a live variant |
| T1.4 | model string in the payload equals the string echoed in the response | plumbing |
| T1.5 | for each of the four tools, a prompt that *forces* it: the resulting `calls[0].result` is not `{"error": ...}` | use a stub model that emits a fixed tool call (Tier "1.5") — real tool, fake choice |
| T1.6 | every key in `calls[0].result` resolves: `thread_key` → `/api/thread/{k}` returns messages; `message_key` → `/api/message/{k}` returns a view | this is the **Viewer round-trip**, the second axis |
| T1.7 | a turn writes exactly one line to the trace, and its `model`/`pinned`/`tools` match the request | trace is ours |
| T1.8 | `run_cypher` with a bad label returns an error or an explicit zero-row note, **not** a bare empty success | settles F2 with no model |
| T1.9 | `search_vector` on a known string returns a row whose `thread_key` is the expected thread (rank ≤ N, N loose) | corpus-dependent, so loose — but still real |

**T1.5 is the one that carries the weight.** A fake Ollama that emits
`{"name": "search_vector", "arguments": {"query": "Boberry Strategic"}}` unchanged, then a
plausible second-pass reply, exercises the *whole* real path — real tool, real store, real
serialisation — while removing the only nondeterministic step. That is the bulk of the
harness, and it is stable.

## Why a fake model is worth building at all

Asked directly on 2026-11-30, and the answer belongs here because it is the whole case for
T1.

A turn has two halves:

| Half | Who is responsible | Covered by |
|---|---|---|
| picks a tool, writes the arguments | **the model** | nothing deterministic — T2, hand-read |
| args reach the tool → tool runs → result shaped → fed back → second pass sent → reply returned → trace written → Viewer row computed | **our code** | T1 with a fake model |

A fake model pins the first half to a fixed input and lets the second half run for real. Every
bug found in this session lives in the second half:

- **20:54** — allowlist refused a tool and the turn died as `empty reply`. That is
  `_call_tool` + `_run_turn` + the guard, not model quality.
- **09:10** — `run_cypher` returned `count: 0` and the turn reported `empty reply`.
- **The `:Person` / `name` failures** — a **prompt** bug. A fake model that faithfully obeyed
  the prompt would still have exposed it, because the prompt *told* it to use `:Person`.

The positive: a suite that runs in ~2 s, never flaps, and fails only when we break something.

### The honest limit

**A fake model cannot tell you the model ignores the prompt.** If `lfm2.5:8b` decides
`:Product {name:}` anyway, the fake model dutifully does the right thing and the suite is
green. That is precisely the `:Person` case — it was found by reading a real turn, not by a
test.

So: the fake model covers **plumbing**, manual runs cover **behaviour**, and T2 bridges them
by recording rather than asserting. Neither replaces the other, and the question this scratch
pad started with — *does the chat return what the search bar returns* — is the manual one.

Do not build T1.5 expecting it to catch a wrong-tool choice. It cannot. That is T2.

## What the existing 109 tests actually cover (2026-11-30)

`tests/test_chat.py` (20 → 24) and `tests/test_chat_trace.py` (24) pass, and **none touch
Ollama**. `test_chat.py` says so on line 10: *"Nothing here talks to Ollama. `_run_turn` is
stubbed."* `test_chat_trace.py` calls `chat_trace.record()` with hand-built dicts — no model,
no store, no HTTP.

What they prove: the pin narrows to a one-item list, `-auto-`/`None` offers all four, an
unknown pin is refused, the pin hint is injected, the empty-reply and cypher-in-reply guards
fire, the prompt names the real schema, the trace helper summaries are correct, and the
Viewer mirror returns what `collectHits` would.

What they **cannot** catch, proved by the runs in Part 1:

| Evidence from a real turn | Why no test in those files could see it |
|---|---|
| `qwen3:1.7b` pinned `run_cypher`, made zero calls | the stub returns `""` whatever the prompt says |
| 20:54 pinned Cypher, called *vector*, turn died | the stub never chooses a tool |
| "nothing found" over ten real hits | no real tool result exists in those tests |
| `MATCH (:Person {name:...})` | a test can assert a string is absent from the prompt; it cannot assert obedience |

The pin mechanics being tested is real value — the pin *is* one allowlist and it held. But
"lets the model choose" and "force one tool" as **model behaviour** remain untested by design.
That is not a gap to close by mocking; it is the T2 boundary.

## T2 — the comparison table, recorded not asserted

For each (prompt × model × tool) cell, run **both** paths and record:

| Column | Source |
|---|---|
| `prompt` | the typed string |
| `path` | `search_bar` or `chat` |
| `model`, `pinned` | request |
| `tool_fired` | `calls[0].name` (T2 only) |
| `args` | `calls[0].args` — did the model rewrite the words? |
| `count` | rows returned |
| `top_keys` | first 3 keys |
| `jaccard` | overlap between search-bar keys and chat keys |
| `decision_ms` / `answer_ms` | trace |
| `reply_chars`, `verdict` | hand-read: `found` / `denied` / `hedged` |

The grid:

- **Model** × `lfm2.5:8b`, `qwen3:1.7b`, `qwen3.5:4b`
- **Tool** × `-auto-`, Search, Semantic, Cypher, KB
- **Prompt class** ×
  - `corr_name` — a correspondent exactly as stored
  - `off_canon_name` — a spelling the store does not have ("Bobberry", "Berry" for "Boberry")
  - `subject` — a product/topic ("Anthropic", "Gibbs platform")
  - `cypher_hop` — "who did Bernard connect with" (needs `*1..n`, needs the real labels)
  - `fuzzy_vector` — the Boberry case; the only way to judge this is to look
- **Path** × search bar, chat

**Size:** 3 models × 5 tools × 5 prompt classes × 2 paths = 150 cells. At ~90 s per chat
cell on `lfm2.5:8b` that is 3–4 hours of machine time. Not a test suite — a batch run with a
CSV out. Run it over a weekend, or sample: `-auto-` and one pin per model, 5 prompt classes,
2 paths = 30 cells ≈ 40 min.

## Order of work

1. ~~**L1 first.**~~ **DONE** — the trace now carries `n`/`top_score`/`keys`/`viewer`/`reply`.
2. ~~**F7 — the false schema claims.**~~ **DONE** — prompt, KB doc, `run_cypher` docstring, MCP
   instructions and `SCHEMA.md` corrected; four tests pin the corrected claims.
3. **T1.5 + T1.6.** Stub-choice harness with the real stack, including the Viewer round-trip.
   This is the stable asset — **but read "Why a fake model is worth building at all" before
   building it.** T1.6 is cheaper now: `viewer.openable` is already the round-trip check, so the
   test only has to page `/api/thread/{key}` for each key it reports.
4. **L3.** Confidence floor on both search tools, with `weak` in the result. Fixes F4's cause
   on the search side *and* gives the chat something true to say. **The trace can now
   calibrate it**: every `search_vector` turn records `top_score` and `low_score`, so the
   threshold should be chosen from the recorded distribution, not guessed. **Carry the three
   measured turns forward**: 0.7783 top for `zoom` (still padded with junk), 0.7237 for
   `Boberry` with the right answer at rank 4.
   **A field name** — `low_score` in a 10–20 row search is meaningless near 0.71–0.72. What
   matters is `top_score` vs a floor, plus maybe `median`.
5. **L2.** Decide the pinned-wrong-tool behaviour; at minimum fix the trace label. 20:54 shows
   it still mislabels a model choice as `empty reply`.
6. **Zero-row `run_cypher`** — see open questions. This is the durable fix for F6: make a
   wrong property name say so, rather than look like an empty store.
7. **T2.** The batch script, run once, table pasted into `HANDOVER.md`.

Items 1–3 and 6 are small. Item 7 is the expensive one and is a report, not a suite.

## L2 reconsidered (2026-11-30)

The `shown` work removed the reason for L2's option (a). The turn no longer needs a second
round to open a node — the marker rides on the reply that was already coming. What L2 still
covers is the smaller case: a pinned turn where the model calls a *different* tool and the
turn dies as `empty reply`. The trace label for that is still wrong, and that is a one-line
fix independent of everything else.

## Manual-test protocol (what to send, now that the log is rich)

For each prompt, after the turn, read `chat.activity.jsonl` and check four things in order:

1. **`calls[].n`** — did the tool return rows? `0` means the tool or the query was wrong;
   `>0` means anything wrong after it is the model or the prompt.
2. **`calls[].top_score`** — for a search, is the answer plausibly in the band? A flat band
   (0.69–0.72) means the ranking carried no signal and the model had nothing to prefer.
3. **`viewer.row` / `openable`** — did the user see the rows? `row: true` with a denial in
   `reply` is the F4 shape, and it is a prompt problem, not a retrieval one.
4. **`answer_chars`** — climbed from 6,700 to 9,681 within one session. If it approaches
   ~8k the model is being handed more than it can use, and that shows up as vagueness first.

A turn is only worth reporting as a bug if (1) is `>0` and the reply contradicts it, or if
the tool was pinned and a different tool fired.

---

# Part 3 — the template map (built)

20 templates now live in `relate_comms/templates.py`; `run_query` is the chat's structural tool.
The drafting notes that got there — the original twenty, the merges, the per-template Cypher —
were superseded once the queries were written and run against the store, and have been removed.
What survived is the constraints, below.

## Three verified corrections found while writing this

1. **`Attachment` has no `:IN` edge.** The first draft chained
   `(a:Attachment)-[:IN]->(t:Thread)`; that edge does not exist. Two patterns off the Message.
2. **`Thread` has no date property.** Only `title` encodes it ("…; 11-01-2026->"), and slicing
   it is fragile (the verified probe returned `m: 0`). Date filtering goes through
   `Message.ts_utc`, never the title.
3. **`is_group` exists on `Thread` and is usable** — checked, `t.is_group = true` is a real
   property, which is why #16 survived the cut discussion even though it was dropped as
   rarely-asked.

---

## What an `Attachment` actually is (verified 2026-11-30)

Asked directly: "what is this, when does it even come up?" Answer, from the store:

**34 attachments, all from email.** Properties are only `key` and `filename_scrubbed`:

```
photos/EMAIL-1
photos/EMAIL-2
...
```

Three facts follow, and they are the design, not a limitation:

1. **No media is stored.** Not the file, not the bytes, not even the real name — the scrub
   gate replaced it with an alias. The app never saw the photo.
2. **It is a fact about a message, not content of it.** "This message arrived with 1
   attachment, it was a photo, its identity is aliased." That is all.
3. **`Message.has_attachments` is redundant with the edge.** The edge is the honest source;
   the boolean is a cached convenience. Do not template against the boolean.

**Why it is baffling in the app:** there is almost nothing to show. The only useful question
is "which conversations had files", and even that returns placeholder names.
`attachment_threads` is worth keeping for that one question; it is not worth a UI surface.

Verified: `Message-[:HAS_ATTACHMENT]->Attachment` = **34 attachments / 34 messages**, all email.
`(a:Attachment)-[:IN]->(t)` = **0 rows** — the edge does not exist.

---

## Built 2026-11-30 — `relate_comms/templates.py` + `query.py`

22 templates, every one run against the live store (0 failures), 23 tests. `run_query` is
registered as a tool with the template ids as a `Literal` enum, so an invalid id is a schema
violation rather than a wasted round.

### Two corrections to what this document said above

**1. The `:MENTIONS` double-bind is NOT broken.** I recorded it as a failure and wrote a lint
against it. It works — `(p)<-[:MENTIONS]-(m)-[:MENTIONS]->(e)` returns LinkedIn's co-mentions
(Boberry, AI, Instagram). The 0 rows I saw came from a wrong *key* (`product:linkedin` instead
of `product:linked in`), and I blamed the pattern. The lint was replaced by a test that pins the
correction, so nobody "fixes" a working template later.

**2. `/1` entity lookups must use `=` not `CONTAINS` when the intent is "this exact thing".**
`entities_alongside` uses `toLower(p.display_name) = $entity` so `adidas` does not also match
`Adidas Samba` and sweep in the wrong co-mentions. Every other template uses `CONTAINS`,
because there a partial name is what the user actually has.

### What the live run proved about your three cases

| typed | template | result |
|---|---|---|
| `adidas` | `find_entity` → `CONTAINS` | **Adidas Samba** ✓ |
| `Eleanor` | `find_person` → `CONTAINS` | **Eleanor Saunders** ✓ |
| `LINKEDIN` | `bridge_entities` → `normalise_platform` | normalised to `linkedin` ✓ |

So case and shortened names are handled by **`CONTAINS` for the match and `lower()` for the
case** — no fuzzy matching, no stemming, no LLM involved. That was the question, and the answer
is the boring one.

### The schema cost, measured

| | chars |
|---|---|
| `run_cypher` schema | 1,500 |
| `run_query` schema (22-id enum + docstring) | 1,277 |
| `about` text for all 22, if added | 1,444 |

So the safe tool is **cheaper than the unsafe one**, and adding `about` to the schema would
have cost more than the entire prompt. That is why `about` stays out and `list_templates()`
exists — but note `list_templates` is **not registered as a tool**: a model cannot call it, or
it would spend its one round listing instead of querying. It is an HTTP/admin surface.

### Deliberately not done

- **`run_cypher` stays registered.** Removing it would take away the escape hatch for a dev with
  a capable model. What changes is that the *chat* should stop offering it (`_CHAT_TOOLS`), and
  the UI already warns on the pin.
- **No fuzzy/embedding name resolution in slots.** `CONTAINS` covers the stated cases; adding
  similarity would mean a second lookup per slot and a new failure mode ("closest match was
  wrong but confident").


---

---

## RESOLVED 2026-11-30 — `qwen3.5:4b` is the model for `run_query`

**The finding that ends the model hunt.** Tested three models on the same `run_query` turn with
the enum present:

| model | calls it? | `template` it writes |
|---|---|---|
| **`qwen3.5:4b`** | **yes** | `person_entities(person)` + `{"person": "Eleanor"}` — **correct** |
| `qwen3:8b` | **no** | 21 tokens, `done_reason: stop`, empty content |
| `lfm2.5:8b` | no | 504 tokens of reasoning, no call |

**A dense 4B beats an 8B MoE at constrained selection.** That contradicts what this document
said earlier ("8B is the floor") and the earlier decision to swap `qwen3:1.7b` for `qwen3:8b`.
The floor was true for *free Cypher* and for platform slots; it is **not** true for picking a
value from an enum. So:

- `qwen3.5:4b` is what to select in the UI for testing.
- `qwen3:8b` stays listed but is the wrong choice for `run_query`.
- `num_ctx` stays **8192**. The failures were never overflow — they were `eval_count: 21` with
  `done_reason: stop`, i.e. the model stopped, not that it ran out. Raising to 16k would cost
  RAM and speed for a problem it does not touch.

### The two-prompt split was built on a false diagnosis

I split the prompt into pinned/auto variants after `qwen3:8b` stalled on `run_query`. **The
prompt was never the cause — the model was.** `qwen3.5:4b` calls the original single prompt
correctly. The split was reverted: one `SYSTEM_PROMPT` (2,145 chars) plus a 111–186 char
`pin_line(pinned)`.

**Lesson:** I tested one model, formed a hypothesis about the prompt, and redesigned around it
before checking a second model. Checking `qwen3.5:4b` took two minutes and would have saved
an hour.

### Two real bugs the live test found

1. **`params` arrives as a JSON string.** `qwen3.5:4b` emits
   `"params": "{\"person\": \"Eleanor\"}"` — a string containing JSON, not an object. `dict()`
   on that raises `dictionary update sequence element #0 has length 1`. `run_query` now decodes
   a string before doing anything else. **This would have failed every UI turn from this model.**
2. **The pin line said the wrong thing for `run_query`.** It read "do not print the query or the
   arguments", written for `run_cypher`. A `run_query` turn *must* write a template id and slots
   — telling it not to was telling it not to answer. `pin_line()` is now per-tool.

### Verified end to end

```
qwen3.5:4b + run_query pinned
  -> CALL person_entities(person) {"person": "Eleanor"} -> 3 rows
  -> "Eleanor and you talk about three things: SSD (Product), Tehran (Place),
      and Figure AI Ltd (Organization)."
```

## The one round trip

- **Call 1** decides and writes tool arguments.
- **Call 2** answers from the tool result.
- `num_ctx` is a **per-call** limit, not per-conversation. Turns are carried by re-sending
  history, capped at 5 turns / 2,000 chars — a fixed cost, not a growing one.
- `-auto-` sends all four tool schemas (3,317 chars now); pinned sends one.

## Current budget

| | chars |
|---|---|
| system prompt | 2,145 |
| pin line (when pinned) | 111–186 |
| tool schemas, `-auto-` | 3,317 |
| tool schemas, pinned | 409–2,298 |
| history | ≤2,000 |
| `MAX_TOOL_CHARS` | 1,200 |

Pinned worst case ≈ 6,500. `-auto-` worst case ≈ 9,300 — still over 8,192, **and not yet
fixed**. The 1,200 cap was lowered from 2,500 for this, but `-auto-` remains the tight mode.

## What is not done

- **The manual matrix** in Part 2 has barely been run. It is now the *only* open question
  about the chat's routing: the budget problem is solved (see the top of this file).
- **Slot fuzziness (options B+C) is unwritten** — `CONTAINS` + `lower()` covers case and partial
  names; nickname (`Jon` → `Jonathan`) and typos do not resolve.
- **The manual matrix** in Part 2 has barely been run.

## Testing state

**The chat is not finished.** What works: pinned `run_query`, `search_fulltext`,
`search_vector`, `kb` with `qwen3.5:4b`. What is unproven: `-auto-` routing, the Viewer
round-trip in the UI (only the trace was checked), and every vocabulary phrase in the prompt.

Select **`qwen3.5:4b`** in the UI for all testing. `qwen3:8b` will fail on `run_query`.

# ARCHIVE — the 2026-11-30 plan (all steps done; kept for the reasoning, not as work)

Outcome in one line: steps 1–3 were done, step 3 passed at `num_ctx 8192`, so step 4 (16k)
was never needed. The budget was later raised further for measured prompt corrections —
see the Done table at the top, which is the authoritative state.

> ### ✅ STEPS 1 AND 2 ARE DONE (2026-11-30) — step 3 says no to step 4
>
> | | before | after |
> |---|---|---|
> | tool schemas, `-auto-` | 5,181 (plan) / 3,181 (measured) | **2,830** |
> | system prompt | 2,145 | **1,297** (budget 1,300) |
> | templates | 22 | **20** |
> | `-auto-` worst case | ~9,300 | **~6,430** |
>
> ~6,430 against `num_ctx 8192` leaves ~1,700 of headroom, so **step 3 passes at 8,192 and
> step 4 (16,384) is not needed** — the decision rule was written as "if "-auto-" works, no
> `num_ctx` change at all". Nothing has been raised to 16k.
>
> What changed: `person_albums` and `people_i_never_spoke_to` dropped; every `about`
> rewritten as "≤35-char noun phrase (max is `entity_across_platforms` at 35); the four
> docstrings cut to routing facts; the prompt rewritten with no blank lines, no Cypher and
> no property names. The KB topic ids (182 chars) were also removed from the prompt —
> the first `kb()` returns the index anyway.
>
> Asserted, not remembered: `tests/test_chat.py` checks the prompt fits `PROMPT_BUDGET` and
> has no blank line; `tests/test_templates.py` checks 20 templates, every `about` ≤ 40, and
> that no two share a first segment. **Still unproven: the manual matrix** — the char counts
> say it fits, not that `-auto-` picks the right template.

The plan below is kept as written, because the revert rules and the measurement are what
made the result attributable. Read it as history, not as pending work.

## The problem, in one paragraph

Every model call carries `system prompt + tool schemas + history + message (+ tool result on
the answer pass)`. Measured: **5,181 chars of tool schemas**, of which `run_query` alone is
2,609 because its enum carries 22 `about` descriptions. Pinned turns send one schema
(815–2,609) and fit in `num_ctx 8192`. **`-auto-` sends all four and does not fit** — ~9,800
against 8,192, so Ollama drops the front of the context, which is the system prompt. The model
then guesses, which is exactly the failure that produced invented labels.

`num_ctx` is a **per-call** limit, not a per-conversation one. Turns are carried by re-sending
history, capped at 5 turns / 2,000 chars — a fixed cost, not a growing one.

---

## 1 — Tighten everything

**Goal:** `-auto-` fits in 8,192 with room, without losing capability.

### 1a. Templates back to 20

22 exist. Drop the two that earn least, chosen by whether the question is actually asked:

| id | verdict |
|---|---|
| `person_albums` | **drop** — returned 0 rows on every live sample; needs group threads to fire |
| `cross_platform_entities` | **keep** — overlaps `entity_across_platforms` but answers "things spanning N platforms", which is a distinct question |
| `platform_counts` | **keep** — two rows, cheap, and `kb` stats already overlap it, but it is the sanity check |
| `attachment_threads` | **keep** — the only attachment question there is |
| `people_i_never_spoke_to` | **drop** — nobody asks; it was included on completeness grounds |

That leaves 20. Both drops are recorded with their reason so the decision is reviewable
rather than a silent trim.

### 1b. Descriptors to machine-readable text

Not prose. Each `about` becomes a short tag phrase, written for matching rather than reading:

```
"threads_with_person(person): conversations with a person"
"messages_between(person, from, to): what was said with a person, date range"
"bridge_entities(platform_a, platform_b): subjects mentioned on both platforms"
```

Rules for the rewrite:
- **noun phrase, no articles, no verbs** — "conversations with a person", not "what conversations
  have I had with this person"
- **one distinguishing word minimum** against the nearest neighbour; if two entries cannot be
  told apart by their tag, one of them is redundant
- target **≤ 40 chars each**, down from ~49 average

### 1c. All four tool docstrings, same treatment

The current docstrings were written for a human reading the source. The model needs routing
facts only:

| tool | now | target | what survives |
|---|---|---|---|
| `kb` | 815 | ~220 | "app docs and store counts; pass section=<id>" |
| `search_fulltext` | 1,019 | ~240 | "exact words; BM25; matches names and bodies" |
| `search_vector` | 738 | ~200 | "semantic; needs embeds; always returns `limit` rows" |
| `run_query` | 2,609 | ~1,400 | template list with short tags |

**Expected: ~4,800 → ~2,060.** `-auto-` then lands near 6,900 total.

The long docstrings move to the **Python docstrings** (still visible to a dev reading the code)
and to `kb`, where a human or an IDE agent can read them at leisure. Nothing is lost, it just
stops being sent to the model on every turn.

---

## 2 — Rework the system prompt

It must serve **both modes**: `-auto-` (model chooses) and pinned (one tool, model writes args).

### Remove
- Blank lines and indentation used for human readability — the model does not need a
  paragraph break to parse a rule. Target: no blank lines inside a section.
- Anything about Cypher, labels, edges or property names. **It is out of the prompt entirely.**
  The model never writes Cypher; the schema lives in the templates.
- Restating tool details the schema already carries.

### Keep, in this order
1. **What this store is** — one line: the user's own messages across platforms, as a graph.
2. **Graph shape** — the ontology, so the model can map a question to a template or a search:
   nodes (Thread, Correspondent, Message, Place, Organization, Product, Attachment), edges
   (IN, WITH, MENTIONS, HAS_ATTACHMENT), `:Merged` = folded across platforms, `is_self` = owner.
   **No property names, no example queries.**
3. **Vocabulary the user actually types** — the colloquialisms, so "sender" means the other
   party, "corr"/"Correspondent" mean a person, "chat"/"convo"/"thread" mean a Thread,
   "photo"/"file" means an Attachment, "mention" means `:MENTIONS`. **This is new and matters** —
   a user will not type `Correspondent`.
4. **One-round contract** — call, read, answer; no second call; do not repeat rows in prose.
5. **Template contract** — one id, fill slots, **do not approximate**; 0 rows is a finding.
6. **Rules** — never guess counts/names/dates; `truncated` means say so; ambiguous app-vs-data
   → one question.

Target: **≤ 1,300 chars**, down from 1,864, with more actual guidance in it.

### Test the prompt against, not by reading it
The check is behavioural: for each of the 5 vocabulary terms and 3 template classes, does the
model map the question correctly? That is the manual matrix, not a char count.

---

## 3 — Raise `num_ctx` to 16,384 and measure

Even after 1 and 2, `-auto-` plus history plus a large tool result is close to 8k. So:

**Do test 1 and 2 first, then raise the window as a separate variable.** Otherwise a failure
is unattributable — we would not know whether it was the trim or the window.

### The change
`relate_comms/models.py`: `OPTIONS["num_ctx"] = 16384`.

### What to measure
| metric | where |
|---|---|
| `answer_chars` never exceeds 16,384 | trace — it cannot, but a value near 16k means the trim failed |
| `decision_ms` and `answer_ms` before/after | trace, medians |
| RSS of `ollama ps` | it should roughly double; if it exceeds available RAM, revert |
| whether `-auto-` picks the right template | manual matrix |

### The cost, stated up front
- **RAM:** KV cache scales with context. A 5.2 GB model at 8k becomes ~6.5–7 GB at 16k. On a
  16 GB box alongside the app and a browser, that is the real risk.
- **Speed:** prefill is linear-ish in context, so the *decision* pass gets slower on a CPU-only
  box. This is the measurement that decides it.

### Revert
One line: `OPTIONS["num_ctx"] = 8192`. Also revert `OLLAMA_CONTEXT_LENGTH` in
`tools/set_ollama_env.ps1` and re-run it, because the env var and the per-request option must
agree.

**Decision rule, written before the test:** if `median decision_ms` more than doubles, revert.
A correct answer in 90 s is worse than a slightly worse answer in 25 s for a desktop app.

---

## Order

1. Trim templates to 20, rewrite `about` as tags, rewrite the four docstrings → re-measure
   `-auto-` total in chars. Expect ~6,900.
2. Rewrite the prompt: ontology + user vocabulary + one-round contract, ≤1,300 chars.
3. **Test at 8,192.** If `-auto-` works, no `num_ctx` change is needed at all.
4. Only if step 3 still overflows or picks wrong: raise to 16,384, measure, apply the revert
   rule.

Step 3 is the one that decides whether step 4 happens. Do not do them together.

---

## Vocabulary to encode (draft — verify against how the user actually types)

| user says | means |
|---|---|
| corr, correspondent, contact, person, who | `:Correspondent` |
| thread, chat, convo, conversation, message history | `:Thread` |
| message, msg, text, reply | `:Message` |
| sender (when asking who) | the other party — `is_self = false` |
| mention, talked about, brought up | `:MENTIONS` |
| photo, file, attachment, document | `:Attachment` — placeholder names only, no media stored |
| merged, same person, ac on two platforms | `:Merged` |
| platform, app, channel | `platforms` list: email, linkedin, messenger, sms, telegram, whatsapp |

**Not proven.** These are guesses about phrasing; the manual matrix is what settles them.
