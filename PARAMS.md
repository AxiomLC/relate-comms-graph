# PARAMS.md — agreed design for the next thread

**Scratch / handover doc.** Every decision from the chat-thread design review, dialled in
so a fresh thread can execute without re-deriving it. Reads top-to-bottom: params first,
then execution order, then context.

---

## 1. Viewer display — any search result lands in the Viewer, one turn

**Decision.** Whenever the UI/MCP AI runs a search and gets hits, the hits display in the
Viewer automatically, in the same turn. No second user prompt.

**Current state (why it doesn't fully work).** `app/ui/src/components/ChatPanel.jsx` →
`collectHits(result.tool_calls)` only catches:

- `search_messages` → `result.hits`
- `run_cypher` → `result.rows` (only rows with `key` or `id`)

It **misses `search_fulltext` and `search_vector`** — both return hits at `result.hits`,
same shape as `search_messages`. The wiring to the Viewer (`onResults` → `viewer.push`) is
already in place; only the classifier is too narrow.

**Fix.** In `collectHits`, treat any tool whose result has an array `hits` as displayable,
not just `search_messages`. Verify shape matches (`key`, `ts_utc`, `snippet`, etc.) before
pushing.

**Note on "one turn".** Display needs no second poll — the tool result reaches
`collectHits` the moment the call returns. The genuinely two-turn case is
`thread_arc`/`message_view`, which need a prior search to obtain their `thread_key`/
`message_key`. That is about *retrieval*, not display, and is broken by the one-tool-round
limit (§5).

---

## 2. Chat history — cheap, 4–5 turns, full tool results kept for Viewer

**Decision.** Keep chat history in `localStorage` (already the pattern). Send the model a
**trimmed text transcript only — no raw tool JSON**. Keep the full tool call results in
`localStorage` **only for the Viewer** to re-render after a refresh, never for the model.

**Window:** ~4–5 turns. Budget by **tokens** (~2–4k), not a hard turn count, because tool
results vary wildly in size.

**What the model sees per turn vs what the UI keeps:**

| | Model (context) | UI / Viewer (localStorage) |
|---|---|---|
| user turns | yes, text | yes |
| assistant replies | yes, text | yes |
| tool call args | **no** (skip) | yes, via `turn.toolCalls` |
| tool results | **no** (skip) | yes, full JSON |

**Faults to fix while wiring (not just storage):**
- `collectHits` gap earlier (§1).
- The **empty-reply bug**: if a thinking model emits only `<think/>…</think>` and nothing
  else, `_strip_thinking` returns `""` → an empty bubble with no error. Must surface an
  error, not a blank.
- `_run_turn` pops `tools` after round one → `search → thread_arc` chain impossible. See §5.

---

## 3. Tool dropdown — user-pinned tool, with an -auto- fallback

**Decision.** The chat header has a dropdown letting the user pin one tool. Selecting it
calls the tool **directly** (no model decision pass) and reduces latency on a CPU-only box
(the model no longer thinks to choose a tool). A distinct **`-auto-`** option (at the
bottom, styled differently) returns control of tool choice to the LLM — for users with
stronger local models.

**Labels are user-facing; values map to real tool names server-side.** The UI must not
send a label as a tool name.

Planned pin options (simplified labels), value → server tool:

| Label (UI) | Value / server tool | Notes |
|---|---|---|
| Search | `search_fulltext` | flat word search → Viewer |
| Semantic | `search_vector` | meaning search → Viewer (needs embeds) |
| Thread | `thread_arc` | find + display a Thread |
| KB | `evidence_counts` | to be renamed KB (§4) |
| Cypher | `run_cypher` | structural queries |
| Direct | `message_view` | single message (dialog re-check) |
| -auto- | `auto` | LLM chooses (bottom, dashed) |

**Drop from pins:** `message_view`, `search_messages` (obscure/confusing as standalone
pins). `message_view`/`search_messages` stay as *tools* the LLM can still call, just not
as pinned UI options.

**Server contract (already implemented in `app/routers/chat.py`):**
- `ChatRequest.tool: str | None`. `None`/`"auto"` = normal two-pass path.
- `_run_turn(..., pinned_tool)` fast path: calls the tool directly, maps the user message
  to `query` for the `search_*` tools, then one clean answer pass.
- `models.MODELS` tuple → numbered models 1/2/3, chat default `lfm2.5:8b`.
- `health()` returns `configured_models` + `available_models` (only installed).
- API `api.chat({message, messages, model, tool})`.
- UI `ChatPanel` has `model` and `tool` state + two dropdowns; `api.chat` passes both.

**Already done in code, needs UI/build + verification:**
- `models.MODELS` numbering, `chat.py` `tool` field + fast path, `api.js` passes
  `model`/`tool`, `ChatPanel` two `<select>`s, `.chat-controls`/`.chat-control` CSS.
- **Next:** verify the UI build (`npm run build`) and that the pinned path returns real
  results. The fast path is untested end-to-end.

---

## 4. Knowledge Base (KB) — evidence_counts evolves into KB

**Decision.** `evidence_counts` becomes **KB**: a single tool call returning both dynamic
store stats and an on-demand app-spec subsection. The AI calls KB for either, and the core
system prompt stays small.

**Shape of the KB response:**

```
{
  "stats": {                      # dynamic, regenerated at every ingest/embed cycle
    messages, threads, correspondents, attachments,
    withheld {phones,emails,card_numbers}, platforms {...}, as_of: <ts>
  },
  "app_sections": [               # static, dev-maintained, version-stamped
    { "id": "linkedin-export", "title": "Export your LinkedIn data",
      "doc": "..." } ,
    { "id": "security-risk", "title": "Is my message history at risk?",
      "doc": "..." },
    ...
  ],
  "app_version": "0.2.0",
  "app_spec_date": "2026-11-28"
}
```

**Rules:**
- **Stats** are auto-generated at ingest. **Stamp them** (`as_of`) — otherwise a stale KB
  silently diverges from the live store. Regenerate on the embed cycle too if embeds are a
  separate pass.
- **`app_sections` are static** (the app README / techreadme, split into topics). On-demand
  only — a stats question returns the section **index**, not the full dumps, so context
  stays small. The AI reads only the matching sub-section when the user asks "how does this
  app ___?", "how do I download my LinkedIn?", "what is the hack/privacy risk?" etc.
- **Version + date stamp** on the spec so staleness is visible, not silent.
- **Single tool call** — do not split stats and spec into two tools. One KB call returns
  both; the AI selects the sub-part.
- **Accepted risk:** the spec must be updated by the dev or it drifts. Better than nothing.
- **No write from any AI** — KB is read-only display/data. The chat invariant (§6) holds.

**Naming:** the chat pin label is "KB", server tool name can stay `evidence_counts` internally
or be renamed. Decide in execution thread (rename touches `tools.REGISTRY`, MCP, chat).

---

## 5. One-tool-round limit — load-bearing, fix before anything else

**Current:** `_run_turn` runs ONE tool round, then pops `tools` and forces a plain answer.
`search → thread_arc`/`message_view` can never happen in sequence, despite the system
prompt telling the model to chain them.

**Why it matters now:** every "display a node/thread in the Viewer" path (§1, §3) needs a
key from a prior retrieval. A redesign built on top of the broken chain inherits it.

**Decision:** fix the loop so a second tool round is allowed **but bounded** — e.g. a hard
max of 2 tool rounds, or a chain whitelist (`search_*` then `thread_arc`/`message_view`).
Do not hand the model an unbounded loop (a local model will chain calls until context runs
out — the original reason for the limit).

**Also fix:** empty-reply → surface an error, not a blank bubble.

---

## 6. Invariances that do NOT change

- **Chat is read-only, permanently.** No UI write toggle. No `ingest`, no write tools,
  ever, from the chat. Writing from a conversational box is where a misread model turn
  costs data. (MCP write key is separate — that stays as the write surface.)
- **Model config:** `num_thread 4` (measured best; 6/8 slower), `num_predict 2048`
  (capping lower mid-cuts the thinking chain → empty reply), `keep_alive -1`.
- **`OLLAMA_KEEP_ALIVE=-1`** set at user scope (fixes 7.3 s cold-load spikes).
  `OLLAMA_NUM_BATCH=2048` is a candidate CPU free-win — verify before relying on it.

---

## 7. Latency reality (so the next thread sets honest expectations)

On i5-12500H, 100% CPU, DDR4 ~51 GB/s:
- `lfm2.5:8b` (thinking, cannot switch off): plain "hi" ~6.6 s; tool decision ~8–17 s;
  free-text question 16–67 s (wildly variable thinking chain); answer pass ~5 s.
- `qwen3:1.7b` think:false: ~1–5 s but **skips tool calls** unless prompt demands one.
  NOT reliable for tool selection — do not make it the default for tool use.
- 8B model ~6–7 tok/s effective; ~8–17 s/tool turn is inherent to the hardware.
- **Do not switch defaults to qwen for tool-calling.** lfm stays the tool-use default.

**What was already fixed / done (verification needed):**
- `OLLAMA_KEEP_ALIVE=-1` (user scope).
- `models.py` `MODELS` tuple (1=lfm2.5:8b, 2=qwen3:1.7b, 3=qwen3.5:4b); `pick()` uses it.
- `chat.py` `tool` field + pinned-tool fast path; errors split into connect/timeout/status.
- `api.js` `chat({message,messages,model,tool})`; `ChatPanel` model + tool dropdowns + CSS.
- MCP attack audit (2026-11-28) — no Cypher guard bypass; write key = god mode documented.

---

## 8. Execution order for the next thread

1. **Fix the empty-reply bug** (blank bubble → error) — small, foundational.
2. **Fix the `collectHits` gap** so `search_fulltext`/`search_vector` land in the Viewer.
3. **Fix the one-tool-round limit** (§5) bounded — enables `search → thread_arc` display.
4. **Verify the tool dropdown** (§3) — build UI, confirm pinned fast path returns results.
5. **Build the KB tool** (§4) — stats at ingest + versioned app_sections, single call.
6. **Rework chat history** (§2) — localStorage, 4–5 turn token budget, tool JSON kept for
   Viewer only.
7. Then circle back to anything not yet confirmed.

---

## Open items for the next thread

- Rename `evidence_counts` → `KB` (or alias) across `tools.REGISTRY`, MCP, chat pins.
  Decide name before wiring the dropdown.
- `OLLAMA_NUM_BATCH=2048` — test before adopting.
- Where should KB `stats` be computed: a new tool that reads the store, or persisted attrs
  from ingest? (Read-the-store is simplest and never stale; persisted is faster but can
  drift. Recommend read-the-store, stamp `as_of`.)