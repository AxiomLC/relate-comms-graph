import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Loader2, Send, Trash2 } from "lucide-react";

import { api } from "../lib/api.js";

/**
 * The AI chat: local Ollama, tools from `relate_comms.tools`, history in the browser.
 *
 * Three rules from UI-Cytoscape.md §9, all of them load-bearing:
 *
 *  1. **History lives in `localStorage`.** Ollama is stateless, so the transcript is
 *     sent with every request. A refresh keeps the whole conversation.
 *  2. **`think: false` is sent by the server**, not here — the model writes
 *     `<think​>` blocks into `content` anyway and the server strips them.
 *  3. **The chat sees the whole store.** The node the user is looking at is passed
 *     as an explicit *hint* in the prompt, never as a filter. A hidden UI state must
 *     not narrow what an agent can query.
 */

const SESSION_KEY = "relate.chat.session";
const TRANSCRIPT_KEY = "relate.chat.transcript";

// The composer grows to this many lines, then scrolls. Measured from the textarea's
// computed line-height, not a fixed pixel value, so browser zoom and font scaling keep
// the cap at four *lines* rather than four lines at the default zoom.
const MAX_INPUT_LINES = 4;

// **The two tools whose result is `{rows}`, whichever one ran.** `run_cypher_template` returns the
// same shape `run_cypher` does (`query.py` spreads the `run_cypher` result and adds the
// template), so the Viewer can render both. It used to be a `run_cypher`-only name check,
// which meant every `run_cypher_template` turn — the whole structural pin — landed nothing in the
// pane and fell through to no `onResults` call at all.
const ROW_TOOLS = new Set(["run_cypher_template", "run_cypher"]);

// **The pins, and the rule behind them.** A pin narrows the tool list to one; the model
// still writes the arguments. So a pin is only useful for a tool whose arguments the
// model can derive from a sentence — a search term, a Cypher query, a KB topic.
//
// `thread_arc` and `message_view` are absent because they need a key from a previous
// call, and the chat allows one round. `search_messages` is absent because
// `search_fulltext` supersedes it and two search pins side by side is a coin flip.
//
// **`run_cypher` was replaced by `run_cypher_template` on 2026-11-30 and this list did not follow.**
// The server swapped the tool, the dropdown kept the old value, and selecting it was a hard
// 400 before any model call — which locked the panel. The value here must be a name in
// `app/routers/chat.py::_CHAT_TOOLS`; anything else is a pin the server refuses outright.
//
// **`run_cypher` is deliberately not pinnable.** It is still offered to a capable model
// under `-auto-` (`models.cypher_capable`), but a pin would freeze a weak model onto the
// one tool it cannot use. `run_cypher_template` is the same structural power without that risk.
//
// `label` is what the user reads; `value` is the real tool name the server receives.
//
// **Each pin says what its results *are*.** A manager in the graph is a `:Correspondent`
// keyed `person:<name>`; the search tools return `:Thread` rows. Displaying "what was
// found" is then a click, not a second model turn — see `onResults` in `send()`.
const TOOL_PINS = [
  {
    value: "search_fulltext",
    label: "Search",
    hint: "Exact words — BM25 over message bodies",
    target: "thread",
  },
  {
    value: "search_vector",
    label: "Vector",
    hint: "Meaning — needs embeddings",
    target: "thread",
  },
  {
    value: "run_cypher_template",
    label: "Cypher template",
    hint: "Structural question — the model picks a template, never writes Cypher",
    target: "row",
  },
  { value: "kb", label: "KB", hint: "Store stats and how this app works" },
];

// **Why the Cypher warning is gone.** A wrong label or property in written Cypher returns
// zero rows and raises nothing, so a model that cannot write Cypher fails in a way that
// looks like an empty store. Measured on this box 2026-11-30: `MATCH (p:Product {name:
// 'Zoom'})` — the property is `display_name` — reported "nothing found" over data that
// exists. `run_cypher_template` cannot fail that way: the label is in the template, so there is
// nothing left for the user to be warned about and the option is not a gamble.

// `-auto-` is the escape hatch, and it sits last on purpose: the default reading order
// is "pin something", and handing the choice back to the model is the exception.
const AUTO_TOOL = { value: "auto", label: "-auto-" };

function newSessionId() {
  return `s-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

function loadTranscript() {
  try {
    const raw = localStorage.getItem(TRANSCRIPT_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

/**
 * The turns the model is allowed to see, newest first, within a character budget.
 *
 * **Budget by characters, not turns.** A single `thread_arc` result is 50 messages of
 * text — worth more tokens than forty short turns — so a turn count bounds nothing.
 * The transcript in `localStorage` keeps everything; only what goes to the model is
 * trimmed.
 *
 * Newest first, then reversed, because the recent turns are the ones that resolve
 * "the other David" or "and the risk?". An older turn is already answered; keeping it
 * costs context and, on a weak model, actively hurts.
 *
 * A turn is never split: if the next one would overflow, the window stops there. Half a
 * question is worse than no question.
 */
function historyWindow(transcript, { maxTurns, maxChars }) {
  const kept = [];
  let used = 0;
  for (let i = transcript.length - 1; i >= 0; i -= 1) {
    const turn = transcript[i];
    const content = turn.content || "";
    if (kept.length >= maxTurns) break;
    if (kept.length && used + content.length > maxChars) break;
    kept.push({ role: turn.role, content });
    used += content.length;
  }
  return kept.reverse();
}

export default function ChatPanel({
  theme,
  context,
  onResults,
  onActivity,
  onClearActivity,
  expanded,
  onToggleExpand,
}) {
  const [transcript, setTranscript] = useState(loadTranscript);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [health, setHealth] = useState(null);
  // The model dropdown defaults to the server's chosen model; a change sends the
  // name on the next request. The tool selector is "auto" (the model picks) until
  // the user pins one.
  const [model, setModel] = useState(null);
  const [tool, setTool] = useState("auto");
  const bodyRef = useRef(null);
  const inputRef = useRef(null);

  // Ask Ollama once on mount. A false `ok` disables the box and says why — the
  // rest of the app keeps working, which is the point of the check.
  useEffect(() => {
    let cancelled = false;
    api
      .chatHealth()
      .then((result) => {
        if (!cancelled) {
          setHealth(result);
          // Seed the dropdown with the server's default once, only if the user has
          // not already picked a model this session.
          setModel((current) => current || result.model || null);
        }
      })
      .catch((err) => {
        if (!cancelled) setHealth({ ok: false, error: err.message });
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!localStorage.getItem(SESSION_KEY)) {
      localStorage.setItem(SESSION_KEY, newSessionId());
    }
  }, []);

  useEffect(() => {
    try {
      const trimmed = transcript.slice(-theme.chat.maxTranscript);
      localStorage.setItem(TRANSCRIPT_KEY, JSON.stringify(trimmed));
    } catch {
      /* quota — the conversation just does not persist */
    }
  }, [transcript, theme.chat.maxTranscript]);

  useEffect(() => {
    bodyRef.current?.scrollTo({ top: bodyRef.current.scrollHeight, behavior: "smooth" });
  }, [transcript, busy]);

  // **Grow the composer with its content, capped at `MAX_INPUT_LINES`.** A textarea
  // ignores `rows` once its content overflows; it scrolls inside whatever height it has.
  // Only `scrollHeight` knows how tall the text *wants* to be, so each keystroke resets
  // the height to `auto`, reads that, and clamps it. Past the cap the text scrolls and
  // `.chat-body` stops shrinking — the message list is `flex: 1; min-height: 0`.
  //
  // `useLayoutEffect`, not `useEffect`: measuring before paint avoids a one-frame flash
  // at the old height. The cap is `line-height * MAX_INPUT_LINES` plus vertical padding
  // and borders, all read from computed style so zoom and font scaling are respected.
  useLayoutEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.style.height = "auto";
    const style = window.getComputedStyle(el);
    const lineHeight = parseFloat(style.lineHeight) || 0;
    const paddingY = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
    const borderY =
      (parseFloat(style.borderTopWidth) || 0) + (parseFloat(style.borderBottomWidth) || 0);
    const max = lineHeight * MAX_INPUT_LINES + paddingY + borderY;
    el.style.height = `${Math.min(el.scrollHeight, max)}px`;
    el.style.overflowY = el.scrollHeight > max ? "auto" : "hidden";
  }, [input]);

  const send = useCallback(async () => {
    const text = input.trim();
    if (!text || busy) return;

    setBusy(true);
    setError(null);
    setInput("");

    // **The user's turn lands immediately.** Waiting for the reply to append both
    // meant the box showed "thinking…" with no sign of what was asked — on a CPU
    // model that is several seconds of apparent amnesia.
    setTranscript((prev) => [...prev, { role: "user", content: text }]);

    // The hint is explicit and additive. It is never a filter.
    const hint = context?.label
      ? `\n\n[The user is currently looking at ${context.nodeType || "node"} ` +
        `"${context.label}". This is context, not a filter — answer from the whole store.]`
      : "";

    const history = historyWindow(transcript, theme.chat.history);
    const started = performance.now();

    try {
      const result = await api.chat({
        message: text + hint,
        messages: history,
        model,
        tool,
      });

      // One row per tool the model actually called, so the trace names the surface
      // and the tool rather than saying "chat happened".
      for (const call of result.tool_calls || []) {
        onActivity?.({
          source: "chat",
          text: `${call.name}(${JSON.stringify(call.args || {})})`,
          tool: call.name,
          // **The split the server measured.** `chat.py` reads it off the tool result
          // before stripping it for the model, so the feed shows `12ms embed · 9ms cypher`
          // on a hybrid call and the model never sees the numbers.
          timings: call.timings,
          ms: call.ms,
        });
      }
      onActivity?.({
        source: "chat",
        // **The reply row names the tool(s) too.** "reply · 1 tool call(s)" made the
        // reader open the details to learn what ran; the name is the one fact wanted.
        text: `reply · ${(result.tool_calls || []).length
          ? result.tool_calls.map((c) => c.name).join(", ")
          : "no tool"}`,
        // **No `tool` here, deliberately.** `ActivityLog.sourceLabel` tags a row
        // `chat tool` when it carries one, and this row is the model *writing*, not a
        // function running — tagging it after a tool round made the reply read as a
        // second tool call. The tool's own name is already in the text above.
        ms: performance.now() - started,
      });

      // The user turn is already in the transcript (appended before the request).
      setTranscript((prev) => [
        ...prev,
        {
          role: "assistant",
          content: result.reply,
          toolCalls: result.tool_calls || [],
          model: result.model,
          // **The turn's own cost, kept on the turn.** `result.timings` is the server's
          // measurement of the two Ollama passes; the browser's `started` is the whole
          // round trip. Both are stored so the bubble can show the model's share without
          // implying it is the only thing that took time.
          timings: result.timings,
          roundTripMs: Math.round(performance.now() - started),
        },
      ]);

      // **Land the tool's rows in the Viewer, in the Viewer's own shape.**
      //
      // `mode` used to be `"chat"`, which is not a mode `ResultsView` knows — it fell
      // through to the else branch and rendered `“${text}”`, the user's typed sentence,
      // as if it were the title of a result set. That is the "the Viewer shows the chat
      // search text" bug.
      //
      // The mode is now taken from the tool that actually ran (`vector` / `bm25` /
      // `cypher`), and the query is the *tool's* query, not the user's sentence — the
      // same title the search bar would show, which is the comparison this app is for.
      const fired = lastRowCall(result.tool_calls || []);
      if (fired) {
        const rows = rowsOf(fired);
        // **Three ways a node can reach the pane, in priority order.**
        //
        //  1. `result.shown` — the model named one row with a `SHOW:<key>` line. The
        //     server has already verified that key against the tool results, so this is
        //     the model's own choice rather than a guess.
        //  2. The show-verb heuristic, for models that are never told about the marker.
        //  3. The result list, which is always correct and always safe.
        //
        // `shown` is `null` on an old server, so this is also the no-op path.
        if (result.shown) {
          onResults?.(result.shown);
        } else {
          const only = rows.length === 1 ? openableNode(rows[0]) : null;
          if (only && wantsNode(text)) {
            onResults?.({ ...only, requestedBy: "heuristic" });
          } else {
            const toolMode =
              fired.name === "run_cypher_template"
                ? "template"
                : fired.name === "run_cypher"
                  ? "cypher"
                  : fired.result?.mode === "vector"
                    ? "vector"
                    : "bm25";
            onResults?.({
              kind: "results",
              mode: toolMode,
              // The tool's own query — what was actually asked of the graph. A template
              // turn has no query text, so the template id is the honest title.
              query:
                fired.result?.query ??
                fired.args?.query ??
                fired.result?.template ??
                text,
              cypher: fired.name === "run_cypher" ? fired.result?.query : undefined,
              template: fired.result?.template,
              rows,
              count: fired.result?.count ?? rows.length,
              truncated: !!fired.result?.truncated,
            });
          }
        }
      }
    } catch (err) {
      onActivity?.({
        source: "chat",
        text: `failed: ${err.message}`,
        ms: performance.now() - started,
        status: "error",
      });
      setError(err.message);
      // The user turn is already shown; nothing to re-append.
    } finally {
      setBusy(false);
    }
  }, [input, busy, transcript, context, onResults, onActivity, model, tool]);

  const clear = () => {
    setTranscript([]);
    setError(null);
    localStorage.setItem(SESSION_KEY, newSessionId());
    // **The chat's clear is the whole-viewport reset.** The activity log shows errors from the
    // last turns; clearing the transcript without it leaves them on screen, which is exactly
    // wrong before a demo. One button, both gone.
    onClearActivity?.();
  };

  const disabled = health && !health.ok;
  // Only models Ollama actually has — a pick that is not installed would 404.
  const modelChoices = health?.available_models?.length
    ? health.available_models
    : health?.configured_models ?? [];
  // Pins first, `-auto-` last. The option list is built here rather than in JSX so the
  // order is one fact, not two places to keep in step.
  const toolChoices = [...TOOL_PINS, AUTO_TOOL];

  // **The Cypher pin is gone, so there is nothing left to warn about.** `run_cypher_template` cannot
  // produce the failure the warning described: the model chooses a pre-written template
  // rather than writing a label, so a `:Product` `name` miss is impossible. Leaving the
  // warning wired to a value no longer in `TOOL_PINS` would be dead code that reads as a
  // live rule, so it is removed rather than kept "in case".

  const pinTitle = (choice) => {
    if (choice.value === "auto") return "Let the model choose the tool";
    return `${choice.hint} — the model still writes the arguments`;
  };

  return (
    <>
      <div className="pane-header">
        <span className="pane-title">AI</span>
        <div className="chat-controls">
          <select
            className="chat-control"
            title="Model for the next turn"
            value={model || ""}
            disabled={disabled || busy}
            onChange={(event) => setModel(event.target.value || null)}
          >
            {!model && <option value="">default</option>}
            {modelChoices.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
          <select
            className={`chat-control${tool === "auto" ? " auto" : ""}`}
            title={pinTitle(TOOL_PINS.find((p) => p.value === tool) || AUTO_TOOL)}
            value={tool}
            disabled={disabled || busy}
            onChange={(event) => setTool(event.target.value)}
          >
            {toolChoices.map((choice) => (
              <option
                key={choice.value}
                value={choice.value}
                className={choice.value === "auto" ? "auto" : undefined}
              >
                {choice.label}
              </option>
            ))}
          </select>
        </div>
        <div style={{ marginLeft: "auto", display: "flex", gap: 4 }}>
          <button
            className="ghost icon"
            onClick={clear}
            title="Clear the transcript and the activity log"
          >
            <Trash2 size={13} />
          </button>
          <button
            className="ghost icon"
            onClick={onToggleExpand}
            title={expanded ? "Narrow" : "Widen"}
          >
            ⛶
          </button>
        </div>
      </div>

      <div className="chat-body" ref={bodyRef}>
        {disabled && (
          <div className="error">
            Ollama is not reachable at {health.host || "127.0.0.1:11434"}.
            <br />
            Start it with <code>ollama serve</code>. The graph works without it.
          </div>
        )}

        {!transcript.length && !disabled && (
          <div className="empty">
            Ask about your own messages. The model runs on this machine and sees the
            whole store.
            <br />
            <br />
            <em>“how many messages do I have?”</em>
            <br />
            <em>“find messages about the invoice”</em>
            <br />
            <em>“show me the conversation with David”</em>
          </div>
        )}

        {transcript.map((turn, index) => (
          <div key={index} className={`turn ${turn.role}`}>
            <div className="bubble">{turn.content}</div>
            {/* **One number: how long the turn took.** Not `decision`/`answer` — those
                named LLM steps a reader has no way to interpret, and a turn with no tool
                round reported its only pass as "decide". The per-tool breakdown lives in
                the Activity feed, where each call is its own row. `roundTripMs` is what the
                user actually waited for; `timings.total_ms` would omit the HTTP hop. */}
            {turn.role === "assistant" && turn.roundTripMs > 0 && (
              <div className="turn-timing">
                {(turn.roundTripMs / 1000).toFixed(1)}s
              </div>
            )}
            {turn.toolCalls?.length > 0 && (
              <details className="trace">
                <summary>
                  {turn.toolCalls.length} tool call
                  {turn.toolCalls.length === 1 ? "" : "s"}
                  {/* The model that answered **this** turn. A transcript persisted
                      before a model swap keeps the old name on old turns, which is
                      accurate — but it reads as a bug, so the live model is shown
                      beside it when they differ. */}
                  {turn.model && turn.model !== health?.model
                    ? ` · ${turn.model} (then)`
                    : turn.model
                      ? ` · ${turn.model}`
                      : ""}
                </summary>
                {turn.toolCalls.map((call, callIndex) => (
                  <pre key={callIndex}>
                    {call.name}({JSON.stringify(call.args)})
                    {"\n"}
                    {JSON.stringify(call.result).slice(0, 600)}
                  </pre>
                ))}
              </details>
            )}
          </div>
        ))}

        {busy && (
          <div className="turn assistant">
            <div className="bubble">
              <Loader2 size={13} className="spin" /> thinking…
            </div>
          </div>
        )}

        {error && <div className="error">{error}</div>}
      </div>

      <div className="chat-input">
        <textarea
          ref={inputRef}
          rows={1}
          placeholder={disabled ? "Ollama is offline" : "Ask…"}
          value={input}
          disabled={disabled || busy}
          onChange={(event) => setInput(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              send();
            }
          }}
        />
        <button onClick={send} disabled={disabled || busy || !input.trim()}>
          <Send size={13} />
        </button>
      </div>
    </>
  );
}

/**
 * The last tool call that produced rows the Viewer can render.
 *
 * **"Last", not "all merged".** A turn makes at most one row-producing call, and when a
 * model calls two, the second is the one it answered from. Merging them meant the Viewer
 * showed a union of two different queries under one query title, which is worse than
 * showing only the one that mattered.
 *
 * The rule itself mirrors `app/routers/chat_viewer.py` — duplicated because the trace needs
 * the same answer server-side, and the two runtimes cannot share it.
 */
function lastRowCall(toolCalls) {
  for (let i = toolCalls.length - 1; i >= 0; i -= 1) {
    const call = toolCalls[i];
    const result = call?.result;
    if (!result || typeof result !== "object") continue;
    if (Array.isArray(result.hits)) return call;
    if (ROW_TOOLS.has(call.name) && Array.isArray(result.rows)) return call;
  }
  return null;
}

/**
 * Rows from that call, **keeping only what `ResultRow` can open**.
 *
 * A `search_*` hit carries a message `key` and a `thread_key`; `ResultRow` opens the
 * thread, which is the node the canvas draws. A cypher row is arbitrary — it may be a
 * `{count: 3}` with no identity at all — so a row without a key is dropped rather than
 * rendered as a dead click target.
 */
function rowsOf(call) {
  const result = call?.result;
  if (!result || typeof result !== "object") return [];
  if (Array.isArray(result.hits)) return result.hits.filter(Boolean);
  if (ROW_TOOLS.has(call.name) && Array.isArray(result.rows)) {
    return result.rows.filter(
      (row) => row && (row.key || row.id || row.thread_key),
    );
  }
  return [];
}

/**
 * The node a result row opens, in the shape `ResultRow.handle()` pushes.
 *
 * **Duplicated from `Viewer.jsx` on purpose** — it is the same four-way decision (a
 * Thread row, a message in a thread, a person/entity row, a bare message), and it has
 * to be made here before the click that would otherwise make it. The alternative was
 * exporting it from a component file, which would put a rendering module on the data
 * path.
 *
 * **The person/entity branch mirrors `chat.py::_node_for`.** A Correspondent row has
 * a `key` but no `thread_key`; without this branch it fell through to Message and the
 * pane reported "no message with key 'person:…'" — measured 2026-12-04 on the
 * `Brandon Steinhart` turn.
 *
 * Returns `null` for a row with no identity, so a `{count: 3}` never opens a blank pane.
 */
const ENTITY_NODE_TYPES = new Set([
  "Correspondent", "Person", "Place", "Organization", "Product",
]);

function openableNode(row) {
  if (!row) return null;
  const platform = row.platform || "";
  const threadKey =
    row.thread_key ||
    (row.platform && row.chat_id ? `${row.platform}:${row.chat_id}` : null);
  const key = row.key || row.id || "";

  if (row.kind === "thread" || row.type === "Thread") {
    return {
      kind: "node",
      nodeType: "Thread",
      id: key,
      label: row.label || row.title || key,
      platform,
    };
  }
  if (ENTITY_NODE_TYPES.has(row.type) || (!threadKey && key.startsWith("person:"))) {
    return {
      kind: "node",
      nodeType: row.type || "Correspondent",
      id: key,
      label: row.label || row.title || key,
      platform,
    };
  }
  if (threadKey) {
    return {
      kind: "node",
      nodeType: "Thread",
      id: threadKey,
      label: row.thread_title || threadKey,
      platform,
    };
  }
  if (row.key) {
    return {
      kind: "node",
      nodeType: "Message",
      id: row.key,
      label: row.sender_name || row.key,
      platform,
    };
  }
  return null;
}

/**
 * Did the user ask to be *shown* something, rather than to search for it?
 *
 * **A four-word hint, not an intent model.** "show me", "open", "display", "find" are
 * the phrasings that mean *put it on screen*; "search", "which", "when", "what" mean
 * *tell me what is there*. Anything unrecognised falls back to the result list, which is
 * the safe default — a list with one row is one click from the node, whereas a wrong
 * auto-open replaces whatever the user was looking at.
 */
const SHOW_WORDS = /\b(show|open|display|find|go to|take me to)\b/i;

function wantsNode(text) {
  return SHOW_WORDS.test(text || "");
}
