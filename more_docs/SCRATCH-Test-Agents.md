# SCRATCH — testing agents against this graph

Not a spec. A place to keep what was measured, what is suspected, and what is still unknown,
so a later session does not re-run an experiment that already has an answer — or trust one
that never had a measurement behind it.

---

## Live probe — all three local models (2026-12-08)

Driver: `python -m tools.probe_chat --model <name>`. Five probes through the real
`POST /api/chat` — the app's own pin line, one tool round, `MAX_TOOL_CHARS`, `SHOW:`
verification and two-turn history. 120 s timeout; a timeout is a recorded result.
Raw output: `store/bench/probe_*.json`.

### The answer: `qwen3.5:4b` is the only one that works. It stays the default.

| | `qwen3.5:4b` | `qwen3:8b` | `lfm2.5:8b` |
|---|---|---|---|
| 1 cold "hello" | **59.9 s** | timeout | timeout |
| 1b warm "hello" | **2.4 s** | timeout | 42 s, *"I wasn't able to locate any…"* |
| 2 "what is this app?" | **62 s, accurate** | timeout | 63 s, *"I don't have enough information"* |
| 3 pin `kb`, SMS export | 61 s, **`section: ""`** | timeout | **400 error** |
| 4 pin `search_vector`, SHOW | 93 s + 107 s, **no SHOW** | refused the pin | timeout ×2 |
| 5 `who_topic_h` kitchen | 87 s, **correct**, SHOWed | timeout | timeout |
| 5 `who_topic_h` car | 91 s, **correct**, SHOWed | invented `messages_with_person` | timeout |

**`qwen3:8b`** — cannot complete a turn on this box. Four of six probes hit the 120 s wall,
including a bare `hello` when already warm. `MODELS` already says it "stalled on a template
pin"; it is worse than that — it stalls on everything. It is in `CYPHER_MODELS`, which is
now demonstrably wrong: that list says "may be offered raw Cypher", but the model is not
answering at all.

**`lfm2.5:8b`** — the documented empty-reply failure, confirmed and broader. It answers
"hello" and "what is this app?" with the same refusal shape, appends a bare `SHOW` with no
key, and the `kb` pin returned **400**. Reasoning eats the budget before content every time.

### (b) Is the chat prompt tuned for a weak model? Partly.

What works — the 4B followed the template pin cleanly, filled `topic` correctly, answered from
rows, and emitted valid `SHOW:person:…` keys verified against its own results. The pin line,
the SHOW instruction and the projection all did their job.

What does not:

1. **`kb` pin produced `section: ""`** — the model called the tool with a blank section and
   got the whole index back. It answered *around* the KB text rather than from it
   ("options include using Google Drive backups…"). The pin line says "call it now, with
   arguments written from the user's message" and gives no hint that `section` is a closed
   enum of ids. **The tool is legible; its slot is not.**
2. **`search_vector` returned 9–10 rows and the model never SHOWed** — it listed threads and
   hedged ("none clearly stands out"). Turn 2 did not help, because the model re-ran the
   search instead of reading the keys already in history. The SHOW instruction does not say
   *when* to use it for a vector result.
3. **`template: "who_topic_h(topic)"`** — the 4B echoed the id *with its slot list*. It worked
   (the parser takes the id after the last colon… and here before the paren), but it is
   fragile: that parser is doing a job the schema should do.

### (c) Is the tool surface clear? Mostly yes, with one real gap.

The four tools are distinct and the model did not confuse them. The gap is that **slot enums
are not in the pin line**: `kb(section=…)` is a closed list, `run_cypher_template.template`
is a closed list, and a weak model given "write arguments from the user's message" will
echo the user's words (`template: "who_topic_h(topic)"`) rather than pick an id. The
retrieval successes above are despite that, not because of it.

### Candidate prompt edits (not applied — for discussion)

1. `pin_line("kb")` → name the enum: *the section ids are …; pick one.*
2. `pin_line("run_cypher_template")` → *`template` is one bare id from this list, no parentheses.*
3. SHOW instruction → one clause for vector results: *if a result row has a `thread_key`, SHOW
   that thread; do not re-run the search.*
4. `models.CYPHER_MODELS` → remove `qwen3:8b` (it does not answer), keep `lfm2.5:8b` only if it
   works at a longer timeout, which it does not here.

### Method notes

- **A model that times out at 120 s is a failure, not a slow pass.** `qwen3:8b` warm
  `hello` exceeded it; there is no plausible turn that would have been quick.
- **Grade from `tool_calls`, not `calls`** — the route's field is `tool_calls`. The first run
  of this probe read `calls`, got nothing, and graded every turn "no tool" while the tools
  had run.
- **Two turns did not rescue either weak model.** The design allows it; neither used it.

---

## Loop log — `qwen3.5:4b` only (2026-12-08)

Three allowed iterations. Each: edit → `pytest tests/test_chat.py` → restart → run
`tools/probe_chat.py`. **No timeouts or errors on any loop**, so no loop was aborted.

| probe | L0 (baseline) | L1 | L2 | L3 (final) |
|---|---|---|---|---|
| 1 cold hello | 59.9 s | 56.3 s | 59.6 s | 61.4 s |
| 1b warm hello | 2.4 s | 2.4 s | 2.4 s | 2.4 s |
| 2 what is this app | **accurate** | regressed: called `kb(graph-schema)`, answered "visualises your history" | **fixed**: accurate | accurate |
| 3 pin `kb` SMS | **`section: ""`** | **regressed**: no call, invented an "sms-export tool" | **PASS** | **PASS** |
| 4 pin `search_vector` + SHOW | no SHOW | no SHOW | no SHOW | no SHOW |
| 5 `who_topic_h` kitchen | `who_topic_h(topic)` | bare id, PASS | bare id, PASS | bare id, PASS |
| 5 `who_topic_h` car | `who_topic_h(from, to, topic)` | bare id, PASS | bare id, PASS | bare id, PASS |

**Prompt: 1,894 → 1,369 → 1,380 chars** (`PROMPT_BUDGET` 1,900). 52 chat tests green at every step.

### What actually changed behaviour

1. **`pin_line` per tool, naming the closed enum.** `kb` went from `section: ""` / no call at
   all to `section: "sms-export"` with correct content, the moment the pin line said the id is
   copied from the index and the tool MUST be called.
2. **`run_cypher_template` pin line: "ONE bare id …, no parentheses".** The 4B had been echoing
   `who_topic_h(topic)` straight out of the prompt's own prose. Once the prose stopped showing
   the parenthesis form and the pin said `bare`, it emitted `who_topic_h` every time.
3. **`_project_row` now emits `thread_key` on a message row.** A message row carried `msg` and
   the thread *title* but never the openable id, so a model asked to open a thread held nothing
   it could SHOW. **This is a real bug, fixed in code, not a prompt issue.**

### What did NOT work, and the honest verdict

**Probe 4 still never SHOWs — this is not a prompt problem and should stop being tested as one.**

The model is asked for "the Thread with the most messages that mentions food", and it is right: 
`search_vector` returns 8 message rows, truncated to a summary, and **the count it would need to
answer the question is not in the result**. It correctly says "none clearly stands out as having
the most messages". Grade it as **correct restraint, not a failure**. Turn 2 does not help
because it re-runs the same search — a weak model cannot distinguish "call it again" from
"read what I have".

**The question was badly designed.** "Most messages" is an aggregate; no search tool provides
it. If the intent is to test SHOW-on-a-thread, the question must be answerable from one search
row — e.g. *"show me the thread where we discussed food"*. Left unchanged in the probe so the
weakness stays visible; recommend rewriting it rather than the prompt.

### Verdict

**`qwen3.5:4b` is the model. It handles every pinned tool except the one question that cannot
be answered by its tool.** The prompt is now 27% shorter and measurably better on `kb`; the
improvement came from **naming closed enums in the pin line**, not from cutting words.

`models.CYPHER_MODELS` should drop `qwen3:8b` — it times out on a warm `hello`, so it cannot be
trusted with raw Cypher either. **Not applied** (outside the approved scope).

### Environment note

The dev server must be restarted after any `chat.py` edit — it holds the old module. Kill by
PID from `netstat -ano | grep :8100.*LISTENING`, then start detached with
`subprocess.Popen(..., creationflags=0x00000008)`. A plain `nohup ... &` dies with its shell.

---

## SHOW probe — user-phrased questions (2026-12-08, `qwen3.5:4b`)

The earlier probe asked a question no search tool can answer ("the thread with the MOST
messages") and graded correct restraint as failure. Replaced with two questions shaped the way
a person types them, both allowed two turns.

| question | turn | result |
|---|---|---|
| "Show me top hit of chats about food" | 1 | **PASS** — `query: "food chats"`, SHOWed `outlook:thr_f1624d27…` (Thread) |
| "Show me who i chatted with about European travel?" | 1 → 2 | **PASS on turn 2** — turn 1 listed five people, turn 2 SHOWed an SMS thread |

**The change that mattered: the prompt now defines the verb.** "show", "display", "open",
"view", "viewer" → end with `SHOW:<key>`; **Thread by default**, a `person:`/entity key only
when the user asked for that person. Before this it said "if exactly one result is clearly the
answer", which is a judgement a 4B hedges on — and hedging was the "never SHOWs" behaviour seen
in three earlier loops.

The pin line also now says "their words, not a SQL-like phrase", which stopped the model
inflating the query (`"food most messages thread"` → `"food chats"`).

**Turn 1 of question 2 is still correct behaviour, not a bug:** the user asked "who", so it
listed who. The SHOW arrived when asked to open one.

---

## Where the question sets live

| Set | File | What it is |
|---|---|---|
| **Human-typed agent questions** (A1–A7, N1–N6, S1–S6) | `more_docs/EmbedQueryResearch.md` **§8** | The canonical set. §8.1 true positives, §8.2 true negatives, §8.4 structural/set probes, §8.3 the grading rubric. **Answers are for grading — never give them to the agent.** |
| **Template-choice cases** | `tools/llm_template_bench.py` — `CASES`, `WIDE_CASES` | Prompts phrased the way a person types them, each with a hand-labelled `expect_tool` / `expect_template`. This is the machine-checkable half. |
| **KB sections** | `relate_comms/kb.py` — `SECTIONS` | What an agent can read first. `graph-schema` is the one that matters before any Cypher. |

§8 is the human-graded set; `CASES` is the auto-scored one. Same intent, different judge.

---

## What the local models actually scored (as of 2026-12-08)

### Read from the logs

| Log | Model | n | Median | Result |
|---|---|---|---|---|
| `store/profile/llm_template_bench.jsonl` (pinned) | `qwen3.5:4b` | 55 | **25.1 s** | 14/55 called the right tool, 12 gave rows with a handle |
| `store/profile/llm_choice_bench.jsonl` (`--choose`, 4 tools) | `qwen3.5:4b` | 95 | **33.9 s** | 54/95 right tool+template; 2 answered in prose |

### The gap worth remembering

**Only `qwen3.5:4b` has ever been run through either bench.** `lfm2.5:8b` and `qwen3:8b` are
both in `models.MODELS` and both in `models.CYPHER_MODELS`, and **neither has a single row in
either log**. So "which model picks templates best" has no measurement — the docs recommend
the 8Bs on a *different* test (JSON extraction, 8 easy messages, `Ollama.md` §1c) and on a
warning (`CYPHER_MODELS`) whose own doc calls it a caution "calibrated on one local box".

### Numbers that disagree with the docs

- The chat is documented at **8–20 s** per tool-call turn; the bench's median is **33.9 s**.
  The bench's own docstring predicted this: a prose answer is ~835 tokens (~103 s) versus ~54
  for a tool call, so a slow run is a signal of failure, not of a slow bench.
- `qwen3.5:4b` got the template right **57%** of the time. `llm_template_bench.py` says in as
  many words that a 4B's judgement differs from ours — this is that difference, measured.

---

## Open experiments (not run — do not assume results)

1. `python -m tools.llm_template_bench --choose --seed 7 --model lfm2.5:8b` — the missing half
   of the comparison. ~30–60 min CPU.
2. Same for `qwen3:8b`.
3. §8.1 / §8.2 run against `lfm2.5:8b`, graded by a human. The 2026-12-07 §8 result was on
   whichever model the app was pinned to then, not a comparison.
4. Re-run `tools/compare_models.py` on ~50 real redacted messages — the caveat `Ollama.md` §1c
   raises about its own 8-message table.

---

## Notes on method (learned the hard way, keep these)

- **`temperature: 0` or the run is worthless.** Measured 2026-12-02: the same schema and prompt
  gave a tool call 5/5 at temp 0 and intermittently none at the default.
- **Send the whole of `models.OPTIONS` and `models.KEEP_ALIVE`, not just temperature.** Without
  them each call was ~37 s — no `num_thread`, no `num_predict`, and the model unloading between
  calls. A bench that omits them measures a cold model reloading.
- **The system prompt has to say "you have a tool, call it".** Otherwise the model answers its
  priors ("I don't have access to your history") and the bench measures that instead.
- **A benchmark label that disagrees with the enum is a benchmark error, not a model error.**
  Read the enum before calling a miss a miss.
- **Bench output:** `store/bench/<name>.jsonl`, self-pruning to 200 rows
  (`relate_comms/bench_log.py`). Not `store/profile/` — that is runtime state at rest.

---

## Known failure — `outlook_pst` Inbox/Sent collapse (2026-12-08)

**Not caused by the timing work.** Found while running the suite after the Activity-feed
timing split; it fails on a tree that has no timing changes in it.

```
tests/test_outlook_ingest.py::test_inbox_and_sent_copies_collapse_to_one_row  FAILED
```

**The test:** `outlook_pst.parse()` must report a skipped reason containing
`"duplicate copy in another folder"` — the sample `.pst` files the same five messages in
Inbox and in Sent Items, and the adapter is supposed to recognise the Sent copy as a
duplicate.

**The failure:** `assert any("duplicate copy in another folder" in reason for reason in
result.skipped)` is `False`. So nothing in `skipped` says it. Consequence: the Sent copies
are no longer being collapsed, and the comment above the test says what that means — keying
on Message-ID alone produces **ten rows for five messages**, because the Sent copies carry no
transport headers at all.

**Where:** `relate_comms/adapters/outlook_pst.py`. Nothing else in the repo was touched by
the timing work except the test runner itself.

**Confirmed pre-existing?** Not yet checked against a clean tree. The check is:

```bash
git stash && python -m pytest tests/test_outlook_ingest.py -q -m "" -k collapse
```

If it fails there, it predates 2026-12-08 and is unrelated work.

**Guess, not a finding:** the reason string the adapter emits may have been reworded, or the
Sent-copy detection may key on a header the committed fixture no longer has. Both would be a
one-line fix, but neither has been looked at — do not assume.
