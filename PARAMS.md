# PARAMS.md — agreed design, with verified edit sites

**Scratch / handover doc.** Every decision from the design review, plus the file, symbol and
line where each edit lands. Line numbers were read on 2026-11-29 and **will drift** — the
symbol name is the anchor, the number is only a hint.

Reads top-to-bottom: contract → edit sites → build order → open items.

---

## 0. The one-paragraph model

A weak local LLM cannot hold a spec in its head, so the **prompt does routing only**. Three
rules: *app question → `kb`*, *data question → graph tool*, *genuinely unsure → ask*. `kb`
returns live store stats **and** an index of app-spec sections in one call; the model reads
whichever half the question needs and ignores the other. Chat history (2–5 turns of text)
does the disambiguation the prompt cannot. The UI dropdown removes the **tool choice** from
the model — not the intelligence: the model still turns the user's sentence into that
tool's arguments, still asks when it cannot, and still re-calls on the next turn when the
user corrects it. Nothing in this design lets the chat write.

---

## 1. Routing contract — what the prompt must say, and nothing more

**Object of the question decides the tool, not its wording.**

| Question is about… | Signal | Route |
|---|---|---|
| the **software** | "how do I", "what is", "is it safe", "where does it store", "can it" | `kb` → `app_sections` |
| the **data** | "who", "when", "did I", "show me", "how many messages" | graph tools |
| **unclear** | neither signal is present | ask one short question |

**A `kb` call is never wasted.** It returns `stats` *and* the section index. If a section
matches, it was an app question and the doc is right there. If none matches, `stats` has
just told the model what the store holds, so it goes to a graph tool with a better query
than it started with. **Therefore: do not ask the user before calling `kb`.** Ask only when
the question is ambiguous in a way `kb` cannot settle — e.g. "how many LinkedIn" (messages?
threads? exports?) — and even then answer from the stats you have and state the assumption.

**Sections are topics, not canned questions.** `id` is stable and machine-matched; `title`
carries the phrasing hint. Any paraphrase must land on a topic, never on a literal string.

**Prompt budget: ~1,200 chars.** Current `SYSTEM_PROMPT` is 1,900 and spends most of it on
tool-choice prose that `kb` makes unnecessary. Rewrite it as: 3 routing rules, the `kb`
section rule, the ask-if-unsure rule, then the existing RULES block trimmed to 4 lines.

**When a tool is pinned, the prompt must say so.** The model is offered one tool and will
otherwise still try to route. Add one line to the pinned request: "The user has chosen
`<tool>`. Use it. Write its arguments from their message." Cheap, and it stops a weak model
answering in prose because it could not find a tool to choose.

---

## 2. KB — one tool, stats + app-spec sections

**Two consumers, two shapes.** The **tool** returns one section (the model must not be
handed the whole spec). The **modal** shows all of them (a human is reading). Same data,
different truncation — see §3f.

**Naming is decided: the tool is `kb`.** Not `knowledge_base`, not `evidence_counts`.

**`evidence_counts` stays as a function.** It is the evidence panel and `/api/stats` and
`/api/platforms` already call it (`app/routers/system.py` → `stats`, `platforms`). `kb`
**wraps** it. Renaming it would churn `system.py`, three tests and the MCP allowlist for no
gain. The *tool* is `kb`; the *stats implementation* is `evidence_counts`.

### Response shape

```python
{
  "stats": {                      # live, read from the store on every call
    "messages": 12499, "threads": 812, "correspondents": 431, "attachments": 88,
    "withheld": {"phones": 14}, "withheld_total": 14,
    "non_text": {...}, "platforms": {"telegram": 6100, ...},
    "as_of": "2026-11-29T14:02:11Z",
  },
  "app_sections": [               # index by default — gist only
    {"id": "linkedin-export", "title": "Export your LinkedIn data",
     "gist": "Basic archive → messages.csv; no bulk API."},
    {"id": "security-risk", "title": "Is my message history at risk?", "gist": "..."},
    ...
  ],
  "app_version": "2.0",
  "app_spec_date": "2026-11-29",
}
```

**Version scheme.** `app_version` is a **string**, starting at `"2.0"`, incremented by
`0.1` on every spec change: `"2.0"` → `"2.1"` … `"2.9"` → `"2.10"` → `"2.11"`. It is a
counter, not a number — `"2.10"` must never be parsed as a float, or it collapses to `2.1`
and two different spec versions compare equal. `app_spec_date` moves with it.

`kb(section="linkedin-export")` returns the same object with **that one** entry carrying
`"doc": "<full text>"` instead of `"gist"`. One full doc per call, never all of them.

### Rules

- **Stats are read from the store, not persisted.** Never stale, no ingest coupling, no
  second write path. Stamp `as_of` so a caller can see the read time. (This settles the
  open question in the old doc: read-the-store wins.)
- **`app_sections` are static literals in `relate_comms/kb.py`** — not parsed from a `.md`
  at runtime. The package must not depend on the repo layout, and a doc edit must not
  silently change a tool's output. Source of truth for the *text* is `README.md`; the copy
  in `kb.py` is deliberate and version-stamped.
- **`README.md` is the source, not `TECHREADME.md`.** README is the user-facing TL;DR;
  TECHREADME is a dev doc and would answer the wrong question in the wrong voice.
- **Each `doc` must be ≤ ~1,000 chars.** `_for_model()` truncates at `MAX_TOOL_CHARS`
  (4,000) and a silently shortened doc is worse than a short one. The gist/doc split exists
  for exactly this reason.
- **A section may end with a pointer** — "full detail: `UIREADME.md` §10" — so the user can
  go read the deeper doc. That is the intended iteration path, not a second tool call.
- **Read-only.** `Access.READ`, no arguments that write, no `confirm`. §6 invariant holds.

### Seed sections (from `README.md`)

| id | title | README source |
|---|---|---|
| `platforms` | What can I import? | §What it handles L12–43 |
| `linkedin-export` | Export your LinkedIn data | §What it handles L19 |
| `whatsapp-export` | Export WhatsApp (no bulk export) | §What it handles L17, L32–35 |
| `messenger-export` | Export Facebook Messenger | §What it handles L18 |
| `sms-export` | Export Android SMS | §What it handles L22, L32–35 |
| `email-imap` | Connect an email mailbox | §The two mail legs L191–239 |
| `outlook-pst` | Import Outlook | §What it handles L21, L37–39 |
| `ingest` | How ingesting works (re-runs, deltas) | §What it handles L24–30 |
| `privacy` | What is scrubbed, and when | §Privacy L89–106 |
| `security-risk` | Is my history at risk? | §Privacy L89–106 |
| `mcp-keys` | Let my IDE's agent read this | §MCP L285–345 |
| `chat` | What the AI chat can and cannot do | §Seven sources L65–66 |
| `graph-model` | What the nodes and edges mean | §Seven sources L43–72 |
| `running` | How to start it | §How to run it L169–239 |

---

## 3. Edit sites — verified

### 3a. `app/routers/chat.py` — the whole chat surface

| Symbol | Line | What changes |
|---|---|---|
| `_CHAT_TOOLS` | 40–43 | Cut to **4**: `kb`, `search_fulltext`, `search_vector`, `run_cypher`. |
| `SYSTEM_PROMPT` | 52–82 | Rewrite to the §1 contract, ~1,200 chars. |
| `ChatRequest.tool` | 96 | Already present. No change. |
| `chat()` | 128–168 | **Empty-reply guard** after `_run_turn` returns. |
| `_run_turn()` | 171–244 | **Delete the pinned direct-call branch**; narrow `allowed` instead. |
| `_strip_thinking()` | 251–264 | No change — the guard belongs in `chat()`. |
| `_for_model()` | 267–293 | No change. Its 4,000-char cap is why KB docs are short. |
| `_call_tool()` | 302–318 | No change. Note it **returns** errors, never raises. |

**Empty-reply bug (real, confirmed).** `_strip_thinking` returns `""` when the model emits
only a thinking block. `chat()` then returns `{"reply": "", ...}` and `ChatPanel` appends an
assistant turn with empty content — a blank bubble, no error. Fix in `chat()`:

```python
reply = _run_turn(...)
if not reply.strip():
    raise tools.ToolError(
        "The model returned no answer (it may have been cut off mid-reasoning). "
        "Try again, or pin a tool in the dropdown."
    )
```

**The chat gets 4 tools, and one round is enough.** `thread_arc` and `message_view` are
removed from `_CHAT_TOOLS` (they stay on MCP — §3e). With them gone, nothing in the chat
needs a key from a previous call, so the one-round limit stops being a limitation and the
bounded-2-round work is **cancelled**. Fewer tools also means better selection by a weak
model, which was the original reason the list was short.

**Opening a thread is not a chat job.** The Viewer already does it over `/api/thread/{key}`
when the user clicks a result row — deterministic, no model in the path. A model-chained
second call would be a worse version of a click that already works.

**Display never costs a call.** The Viewer is UI state, not a tool. `run_cypher`,
`search_fulltext` and `search_vector` return rows in the one round; `collectHits` reads them
out of the trace already in the response and `onResults` pushes them. `kb` is the exception:
its payload is stats and doc sections, not nodes, so it renders in the chatbox only.

**The pinned path is not a direct call — it is a narrowed tool list.** The current branch
(L206–220) calls the pinned tool with `{}` unless it is a `search_*`, which is why pinning
`thread_arc`, `message_view` or `run_cypher` returns `{"error": "… is required"}` and the
model then answers from an error dict. It is also the wrong idea: a pin that hands the raw
typed text to a tool is just the search box with extra steps.

**Fix: delete the branch.** When `pinned_tool` is set, narrow `allowed` to `[pinned_tool]`
and run the normal loop. The model still sees the user's sentence, still writes the
arguments — English → Cypher, English → search term, English → which KB section — and still
asks when it cannot tell. What it no longer does is choose *which* tool, which is the slow
part on a CPU-only box. One code path, no special cases, and every pin works.

### 3b. `app/ui/src/components/ChatPanel.jsx`

| Symbol | Line | What changes |
|---|---|---|
| `TOOL_PILL_NAMES` | 25–32 | Replace with labelled pins (§4). |
| `toolChoices` | 201 | `["auto", ...]` → auto **last**, styled dashed. |
| `<select>` tool | 222–238 | Render `label`, send `value`. |
| `send()` history | 128 | Token budget, not the whole transcript. |
| `collectHits()` | 346–357 | **No change** — already generic. |
| transcript persist | 96–103 | Keep `toolCalls`; cap by tokens. |

**`collectHits` is already generic.** It reads `Array.isArray(result.hits)` with **no tool-name
check**, so `search_fulltext` and `search_vector` already land in the Viewer. With
`thread_arc`/`message_view` gone from the chat (§3a), the only remaining gap is `run_cypher`:
its rows are handled, but only rows with `key`/`id` survive the filter — which is correct,
because `ResultsView` (`Viewer.jsx` L168+) renders `row.key || row.id` and a row without one
is a dead click. **No change needed.**

**History is already text-only.** `send()` maps `transcript` to `{role, content}` — tool JSON
never reaches the model. What is missing is a **budget**: `theme.chat.maxTranscript` is 40
turns (`theme.js` L366–368), which on an 8B model with `num_ctx 8192` will crowd out the
prompt. Trim to ~4–5 turns / ~2–4k chars, newest first, and keep the full `toolCalls` in
`localStorage` for the Viewer only.

### 3c. `relate_comms/kb.py` — new module

```
SECTIONS: tuple[dict, ...]      # id, title, gist, doc — literals, ≤1,000 chars each
APP_VERSION = "2.0"             # string counter; +0.1 per spec change (2.9 -> 2.10)
APP_SPEC_DATE = "2026-11-29"
def index() -> list[dict]       # id, title, gist
def section(section_id) -> dict # one entry with doc; ToolError on unknown id
def kb(section: str | None = None) -> dict
```

`kb()` calls `tools.evidence_counts()` for stats and stamps `as_of`. **Import direction:**
`kb.py` must not import `tools` at module level if `tools` imports `kb` — put the import
inside `kb()` (the same lazy pattern `app/mcp/server.py` uses for `app.jobs`).

### 3d. `relate_comms/tools.py`

| Symbol | Line | What changes |
|---|---|---|
| `evidence_counts` | 1859–1917 | **Unchanged.** Stays the stats implementation. |
| `kb` | new | Thin wrapper: `def kb(section: str \| None = None) -> dict`. |
| `_register_all` | 2319–2349 | Add `(kb, Access.READ)`. |
| module docstring | 33–37 | Add `kb` to the READ list. |

`kb`'s docstring **is** its tool description (schema is derived from the signature), so it
must read as an instruction to a model: "Store stats and app documentation. Call this for
any question about the app itself — how to export a platform, what is scrubbed, how to
connect a mailbox, whether the data is safe — and for counts of what is stored. Pass
`section` to read one topic in full."

### 3e. `app/mcp/server.py`

`_READ_TOOLS` L51–68: add `"kb"`. Keep `"evidence_counts"` — MCP is a frontier model and
the raw evidence panel is a legitimate read. 16 → 17 read tools.

**MCP keeps `thread_arc` and `message_view`, and keeps no round limit.** The MCP client is a
sophisticated agent with its own loop and its own history; it can chain `search_fulltext` →
`thread_arc` → `message_view` as many times as it needs. Nothing in §3a applies here — the
4-tool cut and the pinned-path change are **chat-only**. Do not narrow `_READ_TOOLS` to
match `_CHAT_TOOLS`; the two lists are different on purpose and always have been.

### 3f. The KB modal — `Log` becomes `KB`

**The `Log` button and `LogModal` become `KB`.** The modal already holds the store's own
numbers (counts, withheld aliases, platforms, non-text kinds, node/edge types) — that is the
`stats` half of the KB. It gains the `app_sections` half below it, so one modal answers both
"what is in my store" and "how does this app work".

**Position: right of Gravity, before Utilities.** The title bar order becomes
`AI · Ingest · Canvas · Gravity · KB · Utilities`. `Log` currently sits between `AI` and
`Ingest` (L151–153); it moves.

| File | Symbol / line | Change |
|---|---|---|
| `CommandBar.jsx` | L151–153 | Remove the `Log` button from its current slot. |
| `CommandBar.jsx` | L174–176 | Insert the `KB` button after `Gravity`, before Utilities. Icon `BookOpen`, `onOpenModal("kb")`. |
| `CommandBar.jsx` | L1–9 | Import `BookOpen` from `lucide-react`; drop `Terminal` if unused. |
| `App.jsx` | L15 | `LogModal` import → `KBModal`. |
| `App.jsx` | L484 | `modal === "log"` → `modal === "kb"`. |
| `modals/LogModal.jsx` | whole file | Rename to `KBModal.jsx`; keep the evidence content as the top half. |
| `lib/api.js` | near `stats` | Add `kb: () => request("/api/kb")`. |
| `routers/system.py` | near `stats` | Add `GET /api/kb` returning the **full** KB. |

**The modal needs a route the tool does not have.** `tools.kb(section=…)` returns **one**
doc, because the model must not be handed the whole spec. The modal wants **all** of them,
because a human is reading. So `GET /api/kb` returns `{stats, app_sections: [all, each with
doc], app_version, app_spec_date}` — same data, no truncation, no `section` argument.

**Modal layout, top to bottom:**

1. **Store** — file, size, exists (unchanged from `LogModal`).
2. **Counts** — the existing `stat-grid`.
3. **Withheld** — the existing alias table and its explanation.
4. **Platforms** / **Not plain text** / **Types** — unchanged.
5. **App — v2.0 · 2026-11-29** — one collapsible `<details>` per `app_sections` entry,
   `title` as the summary, `doc` as the body. Collapsed by default: 14 open sections is a
   wall of text, and the user came here for one of them.

**Why the version stamp is on screen.** It is the same string the AI sees. If a user reads
the modal and the AI answers differently, the stamp is how they notice the AI is working
from a stale copy.

### 3g. Docs that go stale the moment this lands

| File | Line | Change |
|---|---|---|
| `SCHEMA.md` | 156–161, 178–182, 230–235 | 19 → 20 tools; chat list `evidence_counts` → `kb`. |
| `README.md` | 268–273 | READ row gains `kb`. |
| `TECHREADME.md` | 100 | "one tool round" stays true — the chat is still one round. |
| `TECHREADME.md` | 110 | UI modals: "the five modals" → six, `Log` → `KB`. |
| `UIREADME.md` | modal list | `LogModal` → `KBModal`, new position in the title bar. |
| `TECHREADME.md` | 553–561 | "Five root docs" lists four. |
| `HANDOVER.md` | 21–22 | `tools.evidence_counts()` example. |

---

## 4. Tool dropdown — pins, labels, and `-auto-`

**A pin narrows the tool list to one. It does not remove the model.** The model still reads
the user's sentence, still writes that tool's arguments, still asks when it cannot tell, and
still re-calls on the next turn when the user clarifies. What it stops doing is *choosing*
the tool — the slow, error-prone part on a CPU-only box. That is the entire difference from
the search bar: the search bar runs one fixed tool on your literal text; a pin runs one
chosen tool on the model's *interpretation* of your text, with history to correct it.

| Label (UI) | Value sent | Model still writes |
|---|---|---|
| Search | `search_fulltext` | the search term |
| Semantic | `search_vector` | the search term |
| Cypher | `run_cypher` | the Cypher — English → query |
| KB | `kb` | which `section` to read, if any |
| -auto- | `auto` | the tool **and** its arguments |

**Dropped as pins:** `thread_arc`, `message_view` (removed from the chat entirely — §3a),
`search_messages` (superseded by `search_fulltext`, confusing beside it).

**Cypher is a real pin, not a syntax box.** The user types "messages about the invoice from
March, grouped by sender" and the model writes the Cypher. That is the feature; a pin that
required the user to write Cypher themselves would be worse than the search bar.

**`-auto-` is the escape hatch.** Selecting it returns tool choice to the LLM — the path for
a user with a heavier model. It must be visually distinct (dashed border, muted) and sit at
the **bottom**, so the default reading order is "pin something" and auto is the exception.
`auto` is already the default state (`useState("auto")`); only its position and styling
change.

**Labels are UI-only.** The `<select>` renders `label`, `onChange` stores `value`. The
server never sees a label. `_run_turn` already rejects a name outside `allowed`.

---

## 5. Chat history — cheap, bounded, Viewer-complete

| | Model (context) | `localStorage` / Viewer |
|---|---|---|
| user turns | yes, text | yes |
| assistant replies | yes, text | yes |
| tool call args | **no** | yes, `turn.toolCalls` |
| tool results | **no** | yes, full JSON |

Already true except the budget. Add: trim to the newest ~4–5 turns **and** ~2–4k chars
before sending; keep `toolCalls` on the stored turn so a refresh re-renders the trace and the
Viewer can be re-pushed. Budget by chars, not turns — one `thread_arc` result is 50 turns'
worth of text.

---

## 6. Invariances — do not change

- **Chat is read-only, permanently.** No write toggle, no `ingest`, no write tool, ever.
  `_CHAT_TOOLS` is the whole surface. MCP's write key is the write surface.
- **`num_thread 4`, `num_predict 2048`, `keep_alive -1`.** Lowering `num_predict` mid-cuts
  the thinking chain and *causes* the empty-reply bug.
- **`lfm2.5:8b` stays the tool-use default.** `qwen3:8b` is the second choice: 5.2 GB,
  native tool calling, and the smallest **general** model that writes usable Cypher.
  `qwen3:1.7b` was removed 2026-11-30 — it printed tool calls as JSON under `think:false`
  and failed every turn recorded. Below 8B, `run_cypher` is a trap: a wrong label returns
  zero rows and no error, so the failure looks like an empty store. The UI marks the pin
  orange (`models.CYPHER_MODELS`) rather than hiding it, because a dev with a fine-tuned
  `text-to-cypher` model can still use it and unknown names are trusted.
- **`OLLAMA_KEEP_ALIVE=-1`** at user scope. `OLLAMA_NUM_BATCH=2048` is untested — do not
  adopt it on faith.

---

## 7. Build order

Each step is independently verifiable. **Do not start step 2 before step 1 is green.**

| # | Step | Files | Verify |
|---|---|---|---|
| 0 | Baseline | — | `pytest tests -q` and `npm run build` both green *before* any edit |
| 1 | Empty reply → error | `chat.py` `chat()` | new `tests/test_chat.py`: stub `_run_turn` → `""`, assert `ToolError` |
| 2 | Cut `_CHAT_TOOLS` to 4; delete the pinned direct-call branch | `chat.py` | test: pin `run_cypher` → model is offered only `run_cypher` and its arguments reach the tool |
| 3 | `kb.py` + tool + registry | `relate_comms/kb.py`, `tools.py` | `tests/test_kb.py`: index has no `doc`, `section()` has one, unknown id raises, `stats.as_of` present |
| 4 | Wire `kb` into chat + MCP + prompt | `chat.py`, `mcp/server.py` | `kb` in `_CHAT_TOOLS` and `_READ_TOOLS`; prompt under 1,200 chars |
| 5 | Dropdown: labels, dashed auto last, 4 pins | `ChatPanel.jsx` | pin KB → real stats; pin Cypher → model-written query runs |
| 6 | `GET /api/kb` + `KBModal` + button move | `system.py`, `api.js`, `KBModal.jsx`, `CommandBar.jsx`, `App.jsx` | button sits between Gravity and Utilities; modal shows stats **and** all 14 sections |
| 7 | History budget | `ChatPanel.jsx` | 10 turns in, request carries ≤5 |
| 8 | Docs + rebuild | §3g, `npm run build` | `dist/app.js` contains `"kb"`; hard-refresh |

**Steps 1 and 2 are the same function and the same new test file** — do them in one pass,
but assert them separately so a regression names which one broke.

**Step 6 depends on step 3** — the modal renders `app_sections`, so `kb.py` must exist first.
It does **not** depend on step 4 (the chat wiring); the modal reads the route, not the tool.

**Step 6 is the only step that touches `App.jsx`.** Everything else is confined to one file,
which is why it is late in the order — a merge conflict there is the expensive kind.

**There are no chat tests today.** `tests/` has 30 files and none covers `chat.py`. Step 1
creates `tests/test_chat.py`; it is the cheapest place to catch the next empty-reply class
of bug.

**Step 3 is the long pole.** 14 sections × ~800 chars is real writing, not code. It can be
split across sessions — `kb.py` with 3 sections and the tests green is a valid checkpoint;
the rest is data entry against `README.md`.

---

## 8. Open items

- **`OLLAMA_NUM_BATCH=2048`** — benchmark before adopting.
- **`app_version`** — float counter, starts `2.0`, +0.1 per spec change. `2.10` == `2.1`,
  so it effectively rolls to `3.0` after `2.9`. Accepted: simpler code, and nobody compares
  two spec versions numerically.
- **Section drift** — `kb.py` copies README prose. Nothing enforces the copy. Accepted risk;
  `app_spec_date` makes staleness visible. A test asserting every `id` is non-empty and
  every `doc` is under 1,000 chars is the cheap guard.
- **`message_view` / `thread_arc` in chat** — removed. If a user asks "open that thread",
  the answer is the Viewer click, not a tool. Revisit only if that proves too indirect.
- **`LogModal`'s name** — the file is renamed `KBModal.jsx`, but `UIREADME.md` and any
  screenshot may still say "Log". Cosmetic; fix in the same pass as §3g.
