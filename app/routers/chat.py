"""Local chat. Ollama on loopback, tools from `relate_comms.tools`, nothing else.

Three things this file must get right:

1. **No outbound call.** The only host is `OLLAMA_HOST`, default
   `http://127.0.0.1:11434`. If it is unreachable the UI hides the chat box and
   everything else keeps working — so `/api/chat/health` exists to let the UI ask.
2. **`think: false`.** Measured on this box: thinking mode is 28x slower (368 tokens
   vs 10 for "hello"). It is not a preference.
3. **History lives in the browser.** Ollama is stateless, so the transcript is sent
   with every request. The server keeps nothing between calls.

The tool loop is deliberately small: one round of tool calls, then a final answer.
A local 8B model that is allowed to chain ten tool calls will chain ten tool calls.
That is affordable here because every tool in `_CHAT_TOOLS` is self-sufficient — none
needs a key from a previous call, so one round is enough.
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any

import httpx
from fastapi import APIRouter
from pydantic import BaseModel, Field

from relate_comms import kb as kb_module
from relate_comms import models, tools

from app import chat_trace
from app.routers.chat_viewer import viewer_rows as _viewer_rows

router = APIRouter(prefix="/api/chat", tags=["chat"])

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
TIMEOUT = httpx.Timeout(connect=3.0, read=180.0, write=10.0, pool=3.0)

# Tools the chat may call. **Five, and every one of them is self-sufficient.**
#
# Fewer tools, better selection: a local 8B model given seven overlapping options picks
# the wrong one; given five distinct ones it mostly does not.
#
# **`run_query` is the structural tool, not `run_cypher`.** Measured 2026-11-30: a general
# 8B model wrote Cypher four times and invented something each time — a `:Platform` label,
# a `MERGED` edge, a `name` property on `:Product`, `[:*?]` as a relationship. Every one
# returned zero rows and raised nothing, so the model reported "the data is absent" over
# facts that existed. `run_query` picks a pre-written, pre-tested query instead, which makes
# the label/property mistakes impossible rather than merely discouraged.
#
# **`run_cypher` is deliberately absent from the chat** and stays in the registry and on
# MCP. It is the right tool for a dev with a 14B+ or fine-tuned model, and it is the escape
# hatch when a template is missing — but a 4B user offered it gets a confident falsehood.
# The UI still warns on the pin (`models.CYPHER_MODELS`).
#
# **`thread_arc` and `message_view` are deliberately absent.** Both need a key from a
# previous call, which the chat's single tool round cannot supply. Opening a thread is the
# Viewer's job: a result row already calls `/api/thread/{key}` on click. MCP keeps both.
#
# `graph_slice` is absent: it is the canvas payload (1,546 nodes), not something an 8B can
# read. `types_present` is absent because the prompt never mentions it.
_CHAT_TOOLS = (
    "kb", "search_vector", "search_fulltext", "run_query",
)

# Tool results are fed back to the model as text. A 1,546-node slice or 200 message
# bodies will blow the context and the model starts answering a different question.
#
# **1,200 (was 2,500).** The arithmetic that matters is the answer pass:
#
#     prompt 2,134 + show 371 + tools 3,317 + history 2,000 + message 300 + this  ≤ 8192
#
# At 2,500 that summed to ~10,600 and Ollama truncated from the front, dropping the system
# prompt in exactly the turns with the most hits. At 1,200 the worst case is ~9,300, still
# over — so `-auto-` also needs either a smaller history or a bigger window (see
# SCRATCH-chat-testing.md §3). Pinned turns fit comfortably either way.
#
# The cap is not arbitrary: measured tool results in the live log run 93–2,352 chars, so
# 1,200 covers a normal ten-row result with snippets and truncates only a pathological one.
MAX_TOOL_CHARS = 1200

# **The KB topic ids, in the prompt.** The chat allows one tool round, so the model
# cannot call `kb()` for the index and then `kb(section=...)` for the document — it has
# to name the section on the first call. Listing the ids costs ~150 chars and removes
# the need for a second round entirely.
#
# Built from `kb.index()` rather than typed out, so adding a section to `kb.py` cannot
# leave the prompt pointing at a topic that no longer exists.
_KB_TOPICS = ", ".join(entry["id"] for entry in kb_module.index())

# **One prompt, plus a pin line when a tool is forced.** It was briefly three variants,
# built on a wrong diagnosis: I thought the long prompt made `qwen3:8b` stall on `run_query`.
# It did not — the model did, and `qwen3.5:4b` calls the same prompt correctly. Three
# near-identical strings are three places for the vocabulary to drift, so they are one.
#
# What the prompt carries, in order, and why each earns its place even when a tool is pinned:
#
#   THE GRAPH        the ontology, so a question maps to a Thread / Correspondent / entity.
#                    Needed even pinned: the model reads results through these names.
#   USER VOCABULARY  "sender" means the other party, "corr" a Correspondent. The one thing a
#                    slot cannot infer, because the user will not type the schema's words.
#   WHICH TOOL       one line per tool. On a pinned turn only one can be called, so this is
#                    mildly redundant — it is kept because the model may still be running on
#                    an unpinned turn and the alternative is a second prompt.
#   HOW A TURN       one round, then answer. Without it a model plans two calls it never makes.
#   RUN_QUERY        the template contract: no Cypher, fill the slots, do not approximate.
#   RULES            never guess counts/names/dates; say when a result is truncated.
#
# Measured sizes: 1,700 chars here, +189 for the pin line, +~4,000 of tool schemas on an
# `-auto-` turn. `qwen3.5:4b` handles that comfortably at `num_ctx 8192`; `qwen3:8b` does not,
# which is a model problem rather than a prompt one.

SYSTEM_PROMPT = f"""The user's own message history, across platforms, as one local graph.

THE GRAPH
Thread = one conversation. Correspondent = a person you talk to. A Thread is with one
Correspondent; a Message belongs to one Thread and may mention entities
(Place/Organization/Product). `:Merged` = the same thing seen on several platforms.
`is_self` = the owner.

USER VOCABULARY
corr/contact/sender/who = the other party, never the owner. chat/convo/thread = Thread.
msg/text = Message. mentioned/talked about = an entity. photo/file = Attachment (placeholder
name only, no media). Platform names may be lower case or misspelled; pass as typed.

WHICH TOOL
- APP (export, scrubbed, safe, start) -> kb; topics: {_KB_TOPICS}. `section=<id>` reads one.
- an exact word or name the user typed -> search_fulltext first: exact, indexed, fast.
- meaning, when the words are unknown -> search_vector; it returns `limit` neighbours whether
or not any are relevant, so read the `score` band and say nothing was confident rather than
listing weak hits.
- a count, a relationship, an entity, or who/what/when about the data -> run_query

HOW A TURN WORKS
One round of tool calls, then a second pass with no tools where you answer from the result.
Call, read, answer — do not plan several calls or repeat a call to check. Results also land in
the Viewer pane, so do not repeat rows in your reply.

RUN_QUERY — YOU DO NOT WRITE CYPHER
Every template id says what it answers; pick one, fill its slots in `params`. `name(slot)` in
the id lists its slots. If none fits, say which question you cannot answer — do not approximate
with the nearest: confident rows answering the wrong thing are worse than a refusal. Names are
partial and case-insensitive (`eleanor` = `Eleanor Saunders`). No slots = `params={{}}`. 0 rows
is a finding, not a failure.

RULES
Use the tools; never guess counts, names or dates. `truncated: true` -> say the answer is
partial. App-vs-data unclear -> ask one short question. Be brief."""


def pin_line(pinned: str) -> str:
    """One system line for a pinned turn; empty when the model is choosing.

    **Written per tool, because "do not print the query" was wrong for `run_query`.** That
    instruction exists because `qwen3:1.7b` printed a Cypher statement instead of running it —
    but a `run_query` turn *must* write a template id and slots, inside the call. Telling it
    not to write them is telling it not to answer.
    """
    if pinned == "run_query":
        return (
            "One tool is offered: run_query. Call it now with the best template id and its "
            "slots, then answer from the rows."
        )
    return (
        f"One tool is offered: {pinned}. Call it now, with arguments written from the user's "
        "message. Do not print the arguments in your answer — call the tool, then answer "
        "from its result."
    )


def system_prompt(pinned: str | None = None) -> str:
    """The prompt for this turn. Kept as a function so a caller need not know the layout.

    One body either way; the pin adds a single line. There is no second prompt to keep in
    sync, which was the point of collapsing it.
    """
    return SYSTEM_PROMPT


class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)
    messages: list[ChatMessage] = Field(default_factory=list)
    model: str | None = None
    # A tool the user pinned in the UI. `None`/"auto" = the model picks; any real name
    # = the model is offered **only that tool** and still writes its arguments. Read
    # tools only, enforced by `_call_tool`.
    tool: str | None = None


@router.get("/health")
def health() -> dict:
    """Is Ollama reachable, and which model would be used?

    The UI calls this on load. A false `ok` hides the chat box and nothing else
    breaks — that is the whole point of the check.
    """
    try:
        response = httpx.get(f"{OLLAMA_HOST}/api/tags", timeout=3.0)
        response.raise_for_status()
        names = [m["name"] for m in response.json().get("models", [])]
    except Exception as exc:  # noqa: BLE001 - unreachable is a normal state
        return {"ok": False, "host": OLLAMA_HOST, "error": f"{type(exc).__name__}: {exc}"}

    model = models.pick("chat")
    return {
        "ok": True,
        "host": OLLAMA_HOST,
        "model": model,
        "model_available": model in names,
        # The models the UI dropdown offers. `configured` is the tuple from
        # models.py; `available` restricts it to what Ollama actually has installed,
        # so a model the user picks is never a 404.
        "models": names,
        "configured_models": list(models.MODELS),
        "available_models": [m for m in models.MODELS if m in names],
        # **What the Cypher pin needs.** The UI greys the pin and shows its tooltip when
        # the selected model is not in this list. Sent as data rather than duplicated in
        # JSX so the rule lives in `models.CYPHER_MODELS` with its measurement.
        "cypher_models": list(models.CYPHER_MODELS),
        # **Which models may ask the Viewer to open one node.** Advisory: the server decides
        # (`models.can_show_node`), and the UI only needs it to explain why a turn listed
        # rows instead of opening one.
        "show_node_models": list(models.SHOW_NODE_MODELS),
    }


@router.get("/trace")
def trace(limit: int = 50) -> dict:
    """The chat's own traffic: what was asked, what was called, how long each part took.

    **Read-only and non-draining.** Unlike the MCP trace, this is a log rather than a
    viewport feed — asking what happened must not consume the record. The file is
    self-pruning at 200 lines, so it never grows without bound.

    `summary` carries medians, because one 67 s free-text turn would drag a mean
    somewhere useless and the question is "what is typical".
    """
    return {"turns": chat_trace.read(limit), "summary": chat_trace.summary(limit)}


@router.post("")
def chat(request: ChatRequest) -> dict:
    """One turn. Returns the reply plus every tool call that produced it.

    The tool trace is returned on purpose: showing what the model asked the graph is
    the transparency pitch, and it is also how a wrong answer gets debugged.
    """
    model = models.pick("chat", request.model)
    allowed = list(_CHAT_TOOLS)

    # **A pin narrows the tool list; it does not bypass the model.** The model still
    # reads the user's sentence and still writes the arguments — English -> Cypher,
    # English -> search term. What it stops doing is *choosing* the tool, which is the
    # slow, error-prone part on a CPU-only box. A pin that called the tool with the raw
    # typed text would be the search box with extra steps.
    pinned = request.tool if request.tool and request.tool != "auto" else None
    if pinned:
        if pinned not in allowed:
            raise tools.ToolError(f"tool {pinned!r} is not available in this session")
        allowed = [pinned]

    messages: list[dict[str, Any]] = [
        # **The prompt depends on the pin.** A pinned turn offers one tool, so the routing
        # menu is noise — and measured, it made the model stall entirely. See the note above
        # `PROMPT_PINNED`.
        {"role": "system", "content": system_prompt(pinned)},
    ]
    messages += [{"role": m.role, "content": m.content} for m in request.messages]
    messages.append({"role": "user", "content": request.message})

    # **The show instruction is opt-in per model.** A model that cannot reliably copy a key
    # verbatim is never told about the marker, so the extra paragraph cannot cost it
    # anything and a stray `SHOW:` in its output is ignored (`_shown_node`). Same pattern
    # as `models.CYPHER_MODELS`: a capability list, not a hard block.
    show_instructed = models.can_show_node(model)
    if show_instructed:
        messages.append({"role": "system", "content": SHOW_INSTRUCTION})
    if pinned:
        # Without this a weak model offered a single tool may still answer in prose,
        # because it never found a tool to *choose*.
        #
        # **The wording is per tool.** Measured: `qwen3:1.7b` with `run_cypher` pinned made
        # zero tool calls and wrote the Cypher into the reply instead — the tool was offered
        # and the model answered as if it were a text completion. But "do not print the
        # arguments" is wrong for `run_query`, which *must* write a template id and slots
        # inside the call. `pin_line` says the right thing for each.
        messages.append({"role": "system", "content": pin_line(pinned)})

    trace: list[dict[str, Any]] = []
    timings: dict[str, float] = {}
    turn_started = time.perf_counter()
    prompt_chars = sum(len(m.get("content") or "") for m in messages)

    def _record(
        error: str | None = None,
        reply_chars: int = 0,
        reply: str = "",
        viewer: dict[str, Any] | None = None,
        answer_chars: int = 0,
        shown: dict[str, Any] | None = None,
    ) -> None:
        """One line per turn. Never raises — see `chat_trace.record`."""
        # The answer-pass prompt: system + history + message + the model's tool call
        # + every tool result fed back. A climb across turns means context bloat, which
        # shows up as slowness long before it shows up as a wrong answer.
        chat_trace.record(
            model=model,
            pinned=pinned,
            prompt_chars=prompt_chars,
            history_turns=len(request.messages),
            tools=allowed,
            calls=[
                {
                    "name": c["name"], "args": c["args"], "ms": c.get("ms", 0),
                    "ok": c.get("ok", True),
                    # **What the tool actually gave back.** Without this the log cannot
                    # tell "the tool found nothing" from "the model ignored the hits",
                    # and a reported "nothing found" against 10 rows was undiagnosable
                    # from the log alone — it needed a manual re-run.
                    **chat_trace.call_summary(c.get("result")),
                    **chat_trace.key_summary(c.get("result")),
                    # Measured on `_run_turn`: how much text actually reached the model.
                    # Separate from `n`, which is what the *tool* returned — a 20-hit
                    # result squeezed to a summary shows as n: 20, fed_chars: small.
                    **({"fed_chars": c["fed_chars"]} if "fed_chars" in c else {}),
                    **({"fed_truncated": True} if c.get("fed_truncated") else {}),
                    **({"refused": True} if c.get("refused") else {}),
                }
                for c in trace
            ],
            decision_ms=timings.get("decision_ms", 0.0),
            answer_ms=timings.get("answer_ms", 0.0),
            total_ms=(time.perf_counter() - turn_started) * 1000,
            reply_chars=reply_chars,
            error=error,
            # The trail from tool result to Viewer. `chat_viewer.viewer_rows` mirrors
            # `ChatPanel.collectHits` — the same rule, duplicated on purpose, so the log
            # says what the pane got rather than only what the tool returned.
            viewer=viewer if viewer is not None else _viewer_rows(trace),
            reply=reply,
            answer_chars=answer_chars,
            # `None` is the normal case (rows were listed) and is recorded as absent, so
            # a row without `shown` cannot be confused with an old build.
            shown=shown,
        )

    try:
        reply = _run_turn(model, messages, allowed, trace, timings)
    except httpx.ConnectError:
        _record("ollama unreachable")
        raise tools.ToolError(
            f"Ollama is not reachable at {OLLAMA_HOST}. "
            "Start it with `ollama serve`, or use the graph without chat."
        ) from None
    except httpx.TimeoutException:
        _record("timeout")
        raise tools.ToolError(
            f"Ollama at {OLLAMA_HOST} did not answer within the timeout. "
            "It may still be loading the model, or be busy."
        ) from None
    except httpx.HTTPStatusError as exc:
        # A reachable Ollama that answers with a non-2xx is a different problem from
        # "not reachable": almost always an unknown model name (404), occasionally a
        # 400. Say what happened so a typo like `qlfm2.5:8b` is not reported as a
        # down switch.
        status = exc.response.status_code if exc.response is not None else "?"
        _record(f"http {status}")
        raise tools.ToolError(
            f"Ollama answered {status} at {OLLAMA_HOST} ({exc.response.text[:120]!r}). "
            f"Check the model name in relate_comms/models.py."
        ) from None
    except httpx.HTTPError as exc:
        _record(f"{type(exc).__name__}")
        raise tools.ToolError(f"Ollama request failed: {type(exc).__name__}: {exc}") from exc

    # **An empty reply is a failure, not a blank bubble.** `lfm2.5:8b` is a thinking
    # model that cannot switch the chain off; when `num_predict` runs out mid-thought
    # the content is a `<think\u200b>` block and nothing else, and `_strip_thinking`
    # correctly reduces it to "". Returning that as a reply put an empty assistant
    # turn in the transcript with no error, which reads as the app being broken.
    # The guard lives here, not in `_run_turn`, so it covers the pinned path too.
    if not reply.strip():
        # **A refused pin is not an empty answer.** Measured twice: pinned `run_cypher`,
        # the model called `search_vector`, the allowlist refused it, the model was asked
        # to answer from an error string, and produced nothing. The log said `empty reply`,
        # which sends the reader to the answer pass. The cause is the choice.
        stray = next((c for c in trace if c.get("refused")), None)
        if stray:
            _record(
                f"wrong tool: called {stray['name']!r} while pinned to {pinned!r}",
                reply=reply,
            )
            raise tools.ToolError(
                f"The model called `{stray['name']}` while `{pinned}` was pinned, and "
                "had nothing to answer from. Try again, or switch the pin to "
                f"`{stray['name']}`."
            )
        _record("empty reply", reply=reply)
        raise tools.ToolError(
            "The model returned no answer — it was probably cut off mid-reasoning. "
            "Try again, or pin a tool in the dropdown."
        )

    # **Cypher in the reply, no tool call, is a failure.** Measured on `qwen3:1.7b`:
    # with `run_cypher` pinned it wrote the query into the answer instead of calling
    # the tool — no rows, no Viewer update, and the user reads a query they cannot
    # run. The model was offered the tool and answered as a text completion.
    #
    # Only fires when nothing was called, so a model that *did* call the tool and then
    # quoted its query in the explanation is untouched.
    if not trace and _LOOKS_LIKE_CYPHER.search(reply):
        _record("cypher in reply, no tool call", reply_chars=len(reply),
                reply=reply, answer_chars=prompt_chars)
        raise tools.ToolError(
            "The model wrote a query instead of running it. Try again, or switch to "
            "a model that calls tools (lfm2.5:8b)."
        )

    # **The node the model named, if it named one.** Parsed from the tail of the reply and
    # verified against what the tools actually returned, so a hallucinated key can never
    # reach the Viewer. `None` is the normal case and means "list the rows".
    shown = _shown_node(reply, trace, show_instructed)

    _record(
        reply_chars=len(reply),
        reply=reply,
        # A reply this short for a turn this long is the shape that hides a denial.
        answer_chars=prompt_chars + sum(len(c.get("content") or "") for c in messages),
        shown=shown,
    )
    return {
        "reply": _strip_show(reply),
        "tool_calls": trace,
        "model": model,
        "shown": shown,
    }


# **The show-your-work marker.** A stronger model can name the one row it considers the
# answer, so the Viewer opens that node rather than a one-row list. A weaker one never sees
# the instruction (`models.can_show_node`) and never emits the marker, which leaves the
# existing behaviour exactly as it was.
#
# Chosen over a fifth tool deliberately. The model *already has* the keys — they are in the
# tool result it was handed — so nothing needs fetching; it needs a way to say "that one".
# A `show_node` tool would also mean a fifth entry in a dropdown whose whole design note is
# "four distinct tools, because a weak model given seven picks the wrong one".
SHOW_MARKER = "SHOW:"

SHOW_INSTRUCTION = (
    "\n\nIf exactly one result is clearly the answer, end your reply with `SHOW:<key>` — the \
key copied verbatim from that result's `key` or `thread_key`. It opens that node in the \
Viewer. It is *in addition to* your answer, never instead of it: always write at least one \
sentence first. Omit it if several results are equally relevant, or if the answer is a \
count or a summary."
)

# **Either on its own line or at the end of one.** Measured on `qwen3:8b`: after the
# prompt was tightened to "in addition to your answer, never instead of it", it put the
# marker at the *end of the sentence* — `…with 6 messages. SHOW:messenger:9000004` — where
# a line-anchored pattern found nothing and the pane fell back to a one-row list. The
# key shape is what identifies it; the line is not.
_SHOW_LINE = re.compile(r"\bSHOW:\s*(\S+)\s*$", re.IGNORECASE | re.MULTILINE)


def _shown_node(
    reply: str, trace: list[dict[str, Any]], instructed: bool,
) -> dict[str, Any] | None:
    """The node the reply asked to be opened, or `None`.

    **Verified against the tool results, not trusted.** A model can invent a key; the Viewer
    opening a non-existent thread is a broken pane. So the named key must appear in one of
    this turn's tool results, and the node is rebuilt from *that row* rather than from the
    model's text.

    `instructed` is false when the model was never told about the marker (a small model),
    and then a stray `SHOW:` in its output is not honoured — it would be a coincidence, not
    an answer.
    """
    if not instructed:
        return None
    found = _SHOW_LINE.findall(reply or "")
    if not found:
        return None
    wanted = found[-1].strip().rstrip(".,;`\"'")

    for call in trace:
        for field in ("hits", "rows"):
            rows = (call.get("result") or {}).get(field)
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                identities = {str(row.get(k)) for k in ("key", "thread_key", "id")
                              if row.get(k)}
                if wanted not in identities:
                    continue
                node = _node_for(row)
                if node:
                    return {**node, "requested_by": "model"}
    return None


def _node_for(row: dict[str, Any]) -> dict[str, Any] | None:
    """The Viewer node a result row opens, mirroring `ResultRow.handle()`.

    Same three-way rule as the client: a Thread row, a message inside a thread, a bare
    message. Duplicated because the record the server returns must already be the shape
    the pane expects — the client should not have to re-derive it from a key.
    """
    platform = row.get("platform") or ""
    thread_key = row.get("thread_key") or (
        f"{row['platform']}:{row['chat_id']}"
        if row.get("platform") and row.get("chat_id") else None
    )
    if row.get("kind") == "thread" or row.get("type") == "Thread":
        return {
            "kind": "node", "nodeType": "Thread",
            "id": row.get("key") or row.get("id"),
            "label": row.get("label") or row.get("title") or row.get("key"),
            "platform": platform,
        }
    if thread_key:
        return {
            "kind": "node", "nodeType": "Thread", "id": thread_key,
            "label": row.get("thread_title") or thread_key, "platform": platform,
        }
    if row.get("key"):
        return {
            "kind": "node", "nodeType": "Message", "id": row["key"],
            "label": row.get("sender_name") or row["key"], "platform": platform,
        }
    return None


def _strip_show(reply: str) -> str:
    """The reply without its `SHOW:` line — the marker is for the pane, not the reader.

    **An empty result is a bug, not an answer.** Measured on `qwen3:8b`: given the
    instruction without the "in addition to your answer" clause it emitted the marker as
    the *entire* reply — 22 characters, a blank bubble, while the pane opened correctly.
    If stripping leaves nothing, a sentence is supplied rather than showing an empty turn;
    the reply guard in `chat()` runs before this, on the un-stripped text, so it cannot
    catch it.
    """
    stripped = _SHOW_LINE.sub("", reply).rstrip()
    if stripped.strip():
        return stripped
    return "Opened the matching result."


def _run_turn(
    model: str,
    messages: list[dict[str, Any]],
    allowed: list[str],
    trace: list[dict[str, Any]],
    timings: dict[str, float] | None = None,
) -> str:
    """Ask the model; if it calls tools, run them and ask once more.

    One tool round only. A local model given an unbounded loop will keep calling
    tools until the context runs out, and the user is waiting. The limit is not a
    limitation here: every tool in `_CHAT_TOOLS` is self-sufficient, so nothing needs
    a key from a previous call.

    **The chat is read-only, permanently.** It has never had a UI write toggle, so
    `_CHAT_TOOLS` is the whole surface — there is no branch here that could grant
    `ingest`, and none should be added. Writing from a conversational box is the one
    place a misread model turn costs data.

    **A pinned tool arrives as a one-item `allowed` list**, not as a separate code
    path. That is deliberate: one path means a pin cannot drift away from the normal
    turn, and every pin works because the model writes the arguments either way.

    **`timings` is filled in place** with `decision_ms` and `answer_ms`. They are two
    different Ollama calls and the whole point of the trace: "the model was slow to
    choose" and "the answer pass was slow" have completely different fixes.
    """
    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "think": models.THINK,
        "keep_alive": models.KEEP_ALIVE,
        "options": models.OPTIONS,
        "tools": [_ollama_tool(name) for name in allowed],
    }

    started = time.perf_counter()
    data = _post(payload)
    if timings is not None:
        timings["decision_ms"] = (time.perf_counter() - started) * 1000
    message = data.get("message") or {}

    calls = message.get("tool_calls") or []
    if not calls:
        return _strip_thinking(message.get("content") or "")

    messages.append(message)
    for call in calls:
        name = (call.get("function") or {}).get("name", "")
        arguments = (call.get("function") or {}).get("arguments") or {}
        call_started = time.perf_counter()
        result = _call_tool(name, arguments, allowed)
        refused = (
            isinstance(result, dict)
            and "not available in this session" in str(result.get("error", ""))
        )
        trace.append({
            "name": name,
            "args": arguments,
            "result": result,
            "ms": round((time.perf_counter() - call_started) * 1000, 1),
            "ok": not (isinstance(result, dict) and "error" in result),
            # **A pin the model ignored, started from here.** Measured twice (20:54,
            # 09:40): pinned `run_cypher`, the model called something else, the allowlist
            # refused it, and the turn then died as `empty reply` — a label that points at
            # the *answer pass* when the cause is the *choice*. The flag travels with the
            # call so `chat()` can say which happened without re-deriving it.
            "refused": refused,
        })
        fed = _for_model(name, result)
        # **What the model was actually shown**, not just what the tool returned.
        # `_for_model` shrinks anything over `MAX_TOOL_CHARS` to three sample rows —
        # so the model can be handed 10 hits and shown 3, or a top score and no
        # ranking. Recording the fed text is the only way to see that from a log.
        trace[-1]["fed_chars"] = len(fed)
        trace[-1]["fed_truncated"] = "truncated_for_model" in fed
        messages.append({"role": "tool", "content": fed})

    # Second pass, tools removed: the model must now answer in words.
    payload["messages"] = messages
    payload.pop("tools", None)
    answer_started = time.perf_counter()
    final = _post(payload)
    if timings is not None:
        timings["answer_ms"] = (time.perf_counter() - answer_started) * 1000
    return _strip_thinking((final.get("message") or {}).get("content") or "")


_THINK_BLOCK = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.DOTALL | re.IGNORECASE)
_THINK_OPEN = re.compile(r"</?think\b[^>]*>", re.IGNORECASE)

# A reply that *is* a query rather than an answer about one. `MATCH (` is the tell:
# no natural-language answer about a graph starts with it, and a model that called the
# tool has already had its query executed.
_LOOKS_LIKE_CYPHER = re.compile(r"\bMATCH\s*\(", re.IGNORECASE)


def _strip_thinking(text: str) -> str:
    """Remove a reasoning block the model emitted despite `think: false`.

    `lfm2.5:8b` is a thinking model and does not always honour the flag: it writes
    `<think\u200b>...</think\u200b>` into `content` (note the zero-width space). Left in,
    the user reads the model's scratchpad instead of its answer.
    """
    # Ollama's streaming parser inserts U+200B inside a tag the model spelled out
    # with ordinary tokens (ollama#19829). Left in, `</think\u200b>` does not match
    # `</think\s*>` and the whole scratchpad reaches the user.
    cleaned = text.replace("\u200b", "")
    cleaned = _THINK_BLOCK.sub("", cleaned)
    cleaned = _THINK_OPEN.sub("", cleaned)
    return cleaned.strip()


def _for_model(name: str, result: Any) -> str:
    """Serialise a tool result for the model, shrinking anything oversized.

    Truncation is stated in the payload, never silent — the same rule the tools
    follow. A model told "this was cut" can say so; a model handed a silently
    shortened list will report it as complete.
    """
    text = json.dumps(result, ensure_ascii=False, default=str)
    if len(text) <= MAX_TOOL_CHARS:
        return text

    summary: dict[str, Any] = {"tool": name, "truncated_for_model": True}
    if isinstance(result, dict):
        for key in ("count", "counts", "total", "truncated", "limit", "query",
                    "messages", "threads", "correspondents", "attachments"):
            if key in result:
                summary[key] = result[key]
        for key in ("hits", "messages", "rows", "nodes", "edges"):
            value = result.get(key)
            if isinstance(value, list):
                summary[f"{key}_returned"] = len(value)
                summary[f"{key}_sample"] = value[:3]
    summary["note"] = (
        f"result was {len(text)} chars; only a summary is shown. "
        "Ask a narrower question if you need more."
    )
    return json.dumps(summary, ensure_ascii=False, default=str)


def _post(payload: dict[str, Any]) -> dict[str, Any]:
    response = httpx.post(f"{OLLAMA_HOST}/api/chat", json=payload, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def _call_tool(
    name: str, arguments: dict[str, Any], allowed: list[str],
) -> Any:
    """Run one tool call. A failure becomes text the model can read, not a 500."""
    if name not in allowed:
        return {"error": f"tool {name!r} is not available in this session"}
    tool = tools.REGISTRY.get(name)
    if tool is None:
        return {"error": f"unknown tool {name!r}"}

    kwargs = dict(arguments)
    try:
        return tool.fn(**kwargs)
    except tools.ToolError as exc:
        return {"error": str(exc)}
    except TypeError as exc:
        return {"error": f"bad arguments for {name}: {exc}"}


def _ollama_tool(name: str) -> dict[str, Any]:
    """The registry schema, in the shape Ollama's `/api/chat` expects."""
    schema = tools.REGISTRY[name].schema
    return {
        "type": "function",
        "function": {
            "name": schema["name"],
            "description": schema["description"],
            "parameters": schema["parameters"],
        },
    }
