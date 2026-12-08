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
# **`run_cypher_template` is the structural tool, not `run_cypher`.** Measured 2026-11-30: a general
# 8B model wrote Cypher four times and invented something each time — a `:Platform` label,
# a `MERGED` edge, a `name` property on `:Product`, `[:*?]` as a relationship. Every one
# returned zero rows and raised nothing, so the model reported "the data is absent" over
# facts that existed. `run_cypher_template` picks a pre-written, pre-tested query instead, which makes
# the label/property mistakes impossible rather than merely discouraged.
#
# **`run_cypher` is deliberately absent from the chat** and stays in the registry and on
# MCP. It is the right tool for a dev with a 14B+ or fine-tuned model, and it is the escape
# hatch when a template is missing — but a 4B user offered it gets a confident falsehood.
# The UI still warns on the pin (`models.RAW_CYPHER_MODELS`).
#
# **`thread_arc` and `message_view` are deliberately absent.** Both need a key from a
# previous call, which the chat's single tool round cannot supply. Opening a thread is the
# Viewer's job: a result row already calls `/api/thread/{key}` on click. MCP keeps both.
#
# `graph_slice` is absent: it is the canvas payload (1,546 nodes), not something an 8B can
# read. `types_present` is absent because the prompt never mentions it.
#
# **`run_cypher` is not in this tuple, and `-auto-` may still offer it.** The tuple is the
# *pinned* surface — a value here is what a dropdown entry may name. Raw Cypher is never
# pinnable (the UI offers `run_cypher_template` instead); under `-auto-` it is appended per turn when
# `models.cypher_capable(model)` says the model can write it. That keeps the app flexible
# for a dev running a stronger model without putting a tool on offer that a 4B will invent
# labels into.
_CHAT_TOOLS = (
    "kb", "search_vector", "search_fulltext", "run_cypher_template",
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
# over — so `-auto-` also needs either a smaller history or a bigger window. Both were
# settled 2026-11-30: the tool schemas shrank 3,181 → 2,830 and the prompt to 1,897, which
# fits 8,192 with ~1,200 to spare, so `num_ctx` was never raised. Pinned turns fit easily.
#
# The cap is not arbitrary: measured tool results in the live log run 93–2,352 chars, so
# 1,200 covers a normal ten-row result with snippets and truncates only a pathological one.
#
# **1,400 on 2026-12-02, paid for by the projection above.** That "covers a normal ten-row
# result" claim was false once a hit carried its message context: a row is ~270 chars and nine
# of them were 2,423. `_project_row` now sends ~1,100 for the top three rows, so 1,400 lets a
# search ship **five complete rows with their `msg` key and `mention`** instead of three, while
# staying well under the 2,000 of slack the arithmetic above leaves. A tool result that is
# *projected* is smaller than the raw JSON the budget was set against, so this is not a raise
# in what the turn carries — it is handing back the room the projection found.
MAX_TOOL_CHARS = 1400

# **The KB topic ids used to be interpolated into the prompt and are not any more.** Listing
# 15 ids cost 182 chars on every turn to save one `kb()` call, and the first `kb()` returns
# the index anyway — a model that wants a section asks for the index, then names it.
#
# Kept defined rather than deleted: `tests/test_chat.py` asserts it still tracks `kb.py` and
# is *absent* from the prompt, so restoring it is a deliberate act with a failing test to undo.
_KB_TOPICS = ", ".join(entry["id"] for entry in kb_module.index())
#
# **One prompt, plus a pin line when a tool is forced.** It was briefly three variants,
# built on a wrong diagnosis: I thought the long prompt made `qwen3:8b` stall on `run_cypher_template`.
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
#   RUN_CYPHER_TEMPLATE  the template contract: no Cypher, fill the slots, NAME not key.
#   RULES            never guess counts/names/dates; say when a result is truncated.
#
# Measured 2026-12-01: **1,848 chars here**, +111–173 for the pin line, **2,830** of tool
# schemas on an `-auto-` turn. That is 3,181 → 2,830 on schemas and 2,145 → 1,848 here; the
# `-auto-` worst case is ~6,970 against `num_ctx 8192`, which is why §3 (16k) is not needed.
#
# **The budget was raised 1,300 → 1,700 → 1,900 on 2026-11-30/12-01, deliberately.** Each
# raise buys a correction that a measured turn paid for:
#   - `:Merged` / Thread-never-merged: the 20:44 turn read `platforms` as a list of
#     *connections* and answered "connected to two platforms" from a row that said nothing
#     of the kind. An earlier draft of this prompt then claimed Threads could be merged —
#     verified false against the store, where `:Merged` is only on Product, Correspondent,
#     Organization and Place.
#   - **Routing a NAME to run_cypher_template/find_person, not fulltext**: the 10:12 turn sent
#     "Lawrence Gibbs Larry" to BM25, which needs every literal word, so a nickname that
#     appears in no message returned 0 rows and the model reported "no records of anyone
#     named Larry" while the store held three Lawrences. The old line said "exact word/name
#     typed = search_fulltext", which was the whole cause.
# **Re-measured 2026-12-02: 1,947 after the `run_query` -> `run_cypher_template` rename**, which
# cost ~110 chars across four mentions. Paid for by dropping a clause, not by raising the ceiling
# a third time: "fulltext fails silently" is now said once, in `CYPHER_INSTRUCTION`, where a model
# that can act on it reads it. The name-vs-key rule replaced the vaguer "exact, not fuzzy".
#
# **Rewritten 2026-11-30: no blank lines, no Cypher, no property names.**

PROMPT_BUDGET = 1900

SYSTEM_PROMPT = """YOU: assistant in this Comms Graph App; the user's own messages across platforms, as one graph.
THE GRAPH: a search row is one Message (`node`,`msg`,`thread`) — cite the message, not the thread.
`:Merged` = seen on >1 platform (`platforms`); a Thread never is. `is_self` = owner.
USER WORDS: "who"/"sender" = a person. "company"/"brand"/"place" = an entity. App/settings = kb.
TOOLS (pick by the question):
- app: what it is, or how to do ___ = kb with `query` = the user's words. Its sections'
  steps and exact names ARE the answer — paste them; never invent a control.
- a structural question = run_cypher_template, ONE bare id + its slots (a slot takes the
  NAME the Viewer shows, never a key; a near miss is resolved): who_topic_h `topic` ·
  entity_topic_h · messages_topic_h · merged_people `min_platforms` · entity_alongside
  `person_a,person_b` · silent_people `topic,since`.
  No Cypher here. None fits = say so. A person's own threads = search_fulltext by name.
- a word you know is in a message = search_fulltext. Meaning = search_vector.
- nothing fits = say so; do not approximate.
REFUSED = wrong choice: retry search_fulltext, never invent a template id.
TURNS: each turn = ONE tool call, then your answer; a later message may call a tool again.
Do not re-run the same call.
RESULTS: rows are already in the Viewer; do not repeat them. `search_*` returns message
rows: `thread_key` = the Thread (`platform:threadid`), `msg` = the Message
(`platform:threadid:msgid`). A `person:`/`place:`/`organization:`/`product:` key opens
the node.
SHOW: "show/display/open/view" = end the reply with `SHOW:<key>`, normally the row's
`thread_key`. A node key only if they asked for that person or entity.
RAW CYPHER: if `run_cypher` is among your tools and no template fits, write the query.
RULES: never guess counts, names or dates. `truncated` = say it is partial. Unclear = ask one question."""


# **The tools in `_CHAT_TOOLS` are bare names.** `who_topic_h` is a *template id* passed inside
# `run_cypher_template`, not a tool — but a weak model shown both lists merges them, so the
# prompt names the templates only under the tool that takes them. Measured 2026-12-08: the 4B
# sent `template: "who_topic_h(topic)"` (id plus its slot list) until the pin line said
# "a bare id".
_TEMPLATE_IDS = "who_topic_h, entity_topic_h, messages_topic_h, merged_people, entity_alongside, silent_people, bridged_threads_h"


def pin_line(pinned: str) -> str:
    """One system line for a pinned turn; empty when the model is choosing.

    **Written per tool, because "do not print the query" was wrong for `run_cypher_template`.** That
    instruction exists because `qwen3:1.7b` printed a Cypher statement instead of running it —
    but a `run_cypher_template` turn *must* write a template id and slots, inside the call. Telling it
    not to write them is telling it not to answer.
    """
    if pinned == "run_cypher_template":
        return (
            "One tool is offered: run_cypher_template. `template` is ONE bare id from: "
            f"{_TEMPLATE_IDS}. No parentheses, no slots written into it — pass each slot as "
            "its own argument, using a NAME not a key. Then answer from the rows."
        )
    if pinned == "kb":
        return (
            "One tool is offered: kb. You MUST call it — never answer an app question from "
            "memory. Pass `query` as the user's own words (not an id). **The returned docs "
            "ARE the answer: reproduce their steps and exact names** (buttons, menus, flags, "
            "file names, tuples) as written. If several come back, use all of them. Do not "
            "summarise into advice, and do not invent anything they do not say."
        )
    if pinned == "search_vector":
        return (
            "One tool is offered: search_vector. Call it once with a short `query` of the "
            "user's topic — their words, not a SQL-like phrase. Then answer from the rows: if "
            "they ask to see/show/open one, end the reply with `SHOW:<that row's thread_key>` "
            "(a Thread). Use a `person:` key only if they asked for the person."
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
        # JSX so the rule lives in `models.RAW_CYPHER_MODELS` with its measurement.
        "cypher_models": list(models.RAW_CYPHER_MODELS),
        # **Every model may ask the Viewer to open one node** — the per-model gate is gone
        # (2026-11-30), so this is reported only so a stale UI can be told apart from a
        # server that ignored the marker. The key is still verified against the results.
        "show_node_models": list(models.MODELS),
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

    # **`-auto-` offers raw Cypher only to a model that can write it.** With no pin the
    # model picks from the whole toolset, and a wrong query returns zero rows and raises
    # nothing — so a model that cannot write Cypher reports missing data over facts that
    # exist. `models.cypher_capable` is a **local caution, not a design limit**: see the
    # note on `models.RAW_CYPHER_MODELS` and re-measure before adding a model there.
    #
    # An unknown model is trusted, so a dev running something stronger than anything in
    # `MODELS` gets `run_cypher` without editing a list. `run_cypher_template` is always present, so
    # the capable model has both a safe path and an escape hatch.
    raw_cypher = "run_cypher" not in allowed and models.cypher_capable(model)
    if raw_cypher:
        allowed.append("run_cypher")

    # **A pin narrows the tool list; it does not bypass the model.** The model still
    # reads the user's sentence and still writes the arguments — English -> template id,
    # English -> search term. What it stops doing is *choosing* the tool, which is the
    # slow, error-prone part on a CPU-only box. A pin that called the tool with the raw
    # typed text would be the search box with extra steps.
    #
    # **A pin the session cannot serve is dropped, not raised.** It used to `raise`, which
    # was a 400 *before* any model call — and measured 2026-11-30, a stale `run_cypher`
    # value left in the dropdown by a UI build that no longer listed it locked the panel
    # until the browser was refreshed. A bad pin is a client bug, so it falls back to
    # `-auto-` and the reply says so. Silently ignoring it would hide the bug; failing the
    # turn punishes the user for it.
    pinned = request.tool if request.tool and request.tool != "auto" else None
    pin_dropped = None
    if pinned:
        # **Checked against `_CHAT_TOOLS`, not `allowed`.** `allowed` may already contain
        # `run_cypher`, which `-auto-` grants a capable model — so testing it there made
        # raw Cypher pinnable by accident, the one thing the pin must never do.
        if pinned in _CHAT_TOOLS:
            allowed = [pinned]
        else:
            pin_dropped, pinned = pinned, None

    messages: list[dict[str, Any]] = [
        # **The prompt depends on the pin.** A pinned turn offers one tool, so the routing
        # menu is noise — and measured, it made the model stall entirely. See the note above
        # `PROMPT_PINNED`.
        {"role": "system", "content": system_prompt(pinned)},
    ]

    # **The Cypher rules are sent only when raw Cypher is on offer.** `run_cypher_template` needs no
    # schema, and the labels/edges paragraph was 600 chars of guidance a small model did
    # not follow — it also tempts a model that was never given `run_cypher`. So it is
    # conditional on the tool actually being there, not on the prompt being "complete".
    if "run_cypher" in allowed:
        messages.append({"role": "system", "content": CYPHER_INSTRUCTION})

    messages += [{"role": m.role, "content": m.content} for m in request.messages]
    messages.append({"role": "user", "content": request.message})

    # **Every model is told about the marker now.** The old per-model gate cost the 4B a
    # wired feature it was perfectly able to use — measured 2026-11-30, it copied
    # `messenger:9000004` verbatim and was simply never asked. Safety is not the list, it
    # is `_shown_node` verifying the key against this turn's own tool results.
    messages.append({"role": "system", "content": SHOW_INSTRUCTION})
    if pinned:
        # Without this a weak model offered a single tool may still answer in prose,
        # because it never found a tool to *choose*.
        #
        # **The wording is per tool.** Measured: `qwen3:1.7b` with `run_cypher` pinned made
        # zero tool calls and wrote the Cypher into the reply instead — the tool was offered
        # and the model answered as if it were a text completion. But "do not print the
        # arguments" is wrong for `run_cypher_template`, which *must* write a template id and slots
        # inside the call. `pin_line` says the right thing for each.
        messages.append({"role": "system", "content": pin_line(pinned)})
        # **A pinned `kb` turn is given the index before it chooses.** The model has ONE
        # tool round, and a 4B spends it on a guessed section id: asked about embeddings it
        # called `kb(section="ollama-models")` (measured 2026-12-08, `history_turns: 0` — no
        # prior turn, no list ever seen) and then invented a Cypher story. It cannot pick a
        # section from a list it was never shown, and it will not spend its single round
        # fetching an index first. So the index is supplied here, as context, and the one
        # round goes on the section that matters.
        if pinned == "kb":
            try:
                index_text = _for_model("kb", tools.kb())
            except Exception:  # noqa: BLE001 - an index failure must not kill the turn
                index_text = ""
            if index_text:
                messages.append({"role": "system", "content": index_text})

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
            "a model that calls tools."
        )

    # **The node the model named, if it named one.** Parsed from the tail of the reply and
    # verified against what the tools actually returned, so a hallucinated key can never
    # reach the Viewer. `None` is the normal case and means "list the rows".
    shown = _shown_node(reply, trace, True)

    # **Which KB section answered, stated from the server.** The scorer already knows the
    # winning id, so making the user (or a later agent) infer it from prose is wasteful — and
    # a model paraphrasing a doc leaves no trace of which doc it read. One line, above the
    # answer, in the same shape as a tool row.
    #
    # **Only when a `kb` call actually returned a section**, never on a search turn, and only
    # the first (the scorer already ranked them). A no-match query has no section to name, so
    # the model's honest "I could not find this" stays uncited instead of being given a
    # heading it did not earn.
    if reply.strip():
        cite = _kb_citation(trace)
        if cite:
            reply = f"**KB-Sect: {cite}**\n\n" + reply

    _record(
        reply_chars=len(reply),
        reply=reply,
        # A reply this short for a turn this long is the shape that hides a denial.
        answer_chars=prompt_chars + sum(len(c.get("content") or "") for c in messages),
        shown=shown,
    )
    # **A dropped pin is reported, not swallowed.** It is a client bug — a dropdown value
    # the server does not offer — and the turn ran as `-auto-`, so the answer may be for a
    # tool the user did not pick. Saying so is what turns "the app ignored me" into a bug
    # report; it also cannot recur, because the UI now reads its pins from `_CHAT_TOOLS`.
    if pin_dropped:
        reply = (
            f"(pin `{pin_dropped}` is not offered in this session — answered with `-auto-`)\n"
            + reply
        )
        _record(f"pin dropped: {pin_dropped!r}", reply=reply)
    return {
        "reply": _strip_show(reply),
        "tool_calls": trace,
        "model": model,
        "shown": shown,
        # **The turn's own cost, for the bubble.** `decision_ms` is the model choosing a
        # tool, `answer_ms` is the model writing the reply; `total_ms` includes both and
        # the tool time between them. They were already measured (see `_run_turn`) and
        # recorded to `chat_trace`, but never returned, so the UI could show a grey 11.2s
        # under a bubble that took 11.2s and had no way to say so.
        "timings": {
            "decision_ms": round(timings.get("decision_ms", 0.0), 1),
            "answer_ms": round(timings.get("answer_ms", 0.0), 1),
            "total_ms": round((time.perf_counter() - turn_started) * 1000, 1),
        },
    }


# **The raw-Cypher rules, sent only when `run_cypher` is on offer.** The labels and edges
# were 600 chars the model did not follow once `run_cypher_template` existed, so they live here
# rather than in `SYSTEM_PROMPT`: under `-auto-` on a capable model the tool is present and
# so is this; for every other turn neither is.
#
# **Rewritten 2026-12-02 to carry composition, not vocabulary.** The old text listed 7 labels
# and 4 edges — which `run_cypher`'s own docstring already gives — and said nothing about
# hybrid, so a model given the tool could not write the `CALL () { … UNION ALL … }` shape the
# store exists to demonstrate. The audience here is a capable model (`cypher_capable`) or any
# MCP client, so length is not the constraint; silence was.
CYPHER_INSTRUCTION = (
    "\n\nrun_cypher is also offered. Use run_cypher_template first — a template cannot be wrong about "
    "labels or property names. Use run_cypher only for a question no template covers.\n\n"
    "Hybrid search is the point of this store. `Message` has both `msg_body` (full-text) and "
    "`msg_emb` (vector); per-label node indexes exist too. The two SEARCH forms, verbatim — "
    "LIMIT lives inside the parens and is the window, not the answer size:\n"
    "  MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR 'text' LIMIT 50) SCORE AS s\n"
    "  MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $vector LIMIT 50) SCORE AS s\n"
    "**Vector search takes a pre-embedded vector in a parameter, never text.** There is no "
    "embed() function in Cypher; embed the query outside and pass it as `$vector`.\n"
    "**The score must be RETURN-ed from each CALL () branch** (`RETURN m, s AS sc, 'bm25' AS leg`) "
    "or the outer WITH sees an undefined variable.\n"
    "Fuse ranked lists with `CALL () { … UNION ALL … }` — each branch may MATCH a different "
    "label, which is how messages and Products end up in one ranked list. Fuse on rank, never "
    "score: `sum(1.0/(60+rank))`. One SEARCH per MATCH. **`rank` does not exist — build it:** "
    "SEARCH returns only a score, and there is no `row_number()`, so number each list with "
    "`WITH collect(key) AS ks UNWIND range(0, size(ks)-1) AS i`. **Aggregate over ONE "
    "`CALL () { A UNION ALL B }` block** — with two sibling blocks, a bare `count(*)` fails "
    "with a misleading \"UNION requires same columns\". `WHERE` after SEARCH, "
    "never inside. Return the leg that found each row.\n"
    "**A vector SEARCH always fills its LIMIT and never returns the zero-row note.** It has no "
    "relevance floor, so `count` from a vector leg is NOT evidence of a match — check the `s` "
    "values and apply your own cutoff. Only a fulltext leg can return 0 rows with a note, and "
    "**fusing it with a vector leg hides that note** — decide relevance from scores, never "
    "from `count`.\n"
    "**A `WHERE` after SEARCH runs on the window, not the whole store** — a 50-row window "
    "filtered by date can lose most of the matching rows. Raise the window (e.g. LIMIT 200) "
    "when you filter.\n"
    "**`Attachment` has only `key` and `filename_scrubbed`** — you cannot find an invoice *as an "
    "attachment*; search message `body` text. `Merged` is an additive label on merged entities "
    "(`labels(e)` returns e.g. [Organization, Merged]); Correspondent keys are lower-cased "
    "(`person:milton zimmermann`). Message properties are `key`, `body`, `ts_utc` (ISO-8601 "
    "UTC text, compare directly with `>=`), `platform`, `is_self`, `sender_name`; there is no "
    "`msg_key` and no `datetime()` function; `CONTAINS` is case-sensitive, so use "
    "`toLower()` for names.\n"
    "**People hang off threads, not messages.** There is no `Message-[:MENTIONS]->Correspondent`: "
    "go `Thread-[:WITH]->Correspondent`, or `Message-[:IN]->Thread-[:WITH]->Correspondent`. "
    "Entities are `display_name`, a Thread is `title`; wrong names return 0 rows with no error, "
    "so count 0 usually means a mistake, not missing data."
)

# **The show-your-work marker.** Any model may name the one row it considers the answer, so
# the Viewer opens that node rather than a one-row list. It was originally gated per model
# (`models.can_show_node`); that gate is gone — measured 2026-11-30, `qwen3.5:4b` copied a
# key verbatim and was never told it could use it, which cost a wired feature for no safety.
# The safety is `_shown_node` verifying the key against this turn's own tool results.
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
    " But if the user NAMES one row, that row is the answer: SHOW its key even though \
other rows also matched — the other hits are context, not competitors."
)

# **Either on its own line or at the end of one.** Measured on `qwen3:8b`: after the
# prompt was tightened to "in addition to your answer, never instead of it", it put the
# marker at the *end of the sentence* — `…with 6 messages. SHOW:messenger:9000004` — where
# a line-anchored pattern found nothing and the pane fell back to a one-row list. The
# key shape is what identifies it; the line is not.
#
# **`[^\n]+`, not `\S+`.** A Correspondent key is `person:<display name>` and the store
# really holds `person:hugo shaw` — `\S+` truncated it at the space and the key was then
# "not found". A newline still terminates, so a key cannot swallow the next line.
_SHOW_LINE = re.compile(r"\bSHOW:\s*([^\n]+)\s*$", re.IGNORECASE | re.MULTILINE)


def _shown_node(
    reply: str, trace: list[dict[str, Any]], instructed: bool,
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """The node the reply asked to be opened, or `None`.

    **A key from an earlier turn is honoured.** Measured 2026-12-01 09:47: the model made no
    tool call and emitted `SHOW:whatsapp:wa_5cfca673324b9ece`, a real key from the turn
    before. Refusing it left the user with "here is the node" and no node, which is a worse
    outcome than a one-click miss.

    **So the rule is a shape check, not a store check.** The key must look like a node key
    (`platform:...`, `person:...`); whether it exists is the Viewer's problem, and its
    thread fetch already surfaces an error there. Deliberately not a graph lookup: a wrong
    key is a rare, visible, self-correcting annoyance, and paying a query on every turn to
    prevent it is the tail wagging the dog.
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

    # **Not in this turn's results — honour it anyway.** The model may be re-opening a node
    # it saw a turn or two ago (measured 2026-12-01 09:47), and refusing that left the user
    # with "here is the node" and an unchanged pane. The key's shape decides the node type;
    # a key that does not exist simply fails in the Viewer, which already reports it.
    node = _node_from_key(wanted)
    if node:
        return {**node, "requested_by": "model"}
    return None


# A key's first segment is its platform (`messenger:…`, `email:…`), except a Correspondent,
# which the writer keys `person:<name>`. `_node_from_key` only needs to tell those apart, so
# this is a prefix check, not a store lookup.
_KEY_PLATFORMS = ("email", "linkedin", "messenger", "sms", "telegram", "whatsapp",
                  "outlook")


def _node_from_key(key: str) -> dict[str, Any] | None:
    """A Viewer node guessed from the key alone, for a `SHOW:` with no matching row.

    **Three-colon keys are messages, two-colon keys are threads.** That is the writer's
    scheme (`platform:chat_id:message_id`), and it is the only thing that can be known
    without a query. A key with no recognised prefix returns `None`, so an invented string
    still cannot open the pane.

    **`person:` opens the Correspondent pane; the entity prefixes open theirs.** Measured
    2026-12-04: the fall-through used to treat a well-shaped `person:` key as a Message,
    and the pane reported "no message with key 'person:brandon steinhart'". Entities are
    keyed `product:`/`place:`/`organization:` by the same writer rule.
    """
    text = (key or "").strip()
    if ":" not in text:
        return None
    head = text.split(":", 1)[0].lower()
    if head == "person":
        return {
            "kind": "node", "nodeType": "Correspondent",
            "id": text, "label": text.split(":", 1)[1] or text, "platform": "",
        }
    _entity_heads = {"product", "place", "organization"}
    if head in _entity_heads:
        return {
            "kind": "node", "nodeType": head.capitalize(),
            "id": text, "label": text.split(":", 1)[1] or text, "platform": "",
        }
    if head not in _KEY_PLATFORMS:
        return None
    # **Two segments is a Thread, three is a Message — for email too.** Checked against the
    # store 2026-12-01: `email:m_<id>` is a Thread and `email:m_<id>:<message-id>` a Message,
    # the same split as `messenger:9000004` vs `messenger:9000004:<msgid>`.
    node_type = "Message" if len(text.split(":")) >= 3 else "Thread"
    return {
        "kind": "node", "nodeType": node_type,
        "id": text, "label": text, "platform": head,
    }


def _node_for(row: dict[str, Any]) -> dict[str, Any] | None:
    """The Viewer node a result row opens, mirroring `ResultRow.handle()`.

    Same four-way rule as the client: a Thread row, a message inside a thread, a
    person or entity row, a bare message. Duplicated because the record the server
    returns must already be the shape the pane expects — the client should not have to
    re-derive it from a key.

    **The person/entity branch is measured, not theoretical.** 2026-12-04, the
    `Brandon Steinhart` turn: `search_fulltext` returned a Correspondent row (`key:
    person:brandon steinhart`, no `thread_key`), the model emitted
    `SHOW:person:brandon steinhart`, and the fall-through below labelled it a Message —
    so the pane fetched `person:brandon steinhart` as a message and reported
    "no message with key", while the four openable rows it had just been handed never
    reached the Viewer at all.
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
    # **A person or an entity row opens its own pane, not a Message.** `ENTITY_TYPES`
    # in the Viewer routes exactly these; the shape both sides agree on is `type`:
    # Correspondent / Place / Organization / Product. A row with a `person:`-prefixed
    # key and no explicit type is a Correspondent the query did not label — the key
    # prefix is the writer's own namespace and cannot lie.
    row_type = row.get("type")
    key_text = str(row.get("key") or row.get("id") or "")
    if row_type in _ENTITY_NODE_TYPES or (
        not thread_key and key_text.startswith("person:")
    ):
        return {
            "kind": "node", "nodeType": row_type or "Correspondent",
            "id": key_text,
            "label": row.get("label") or row.get("title") or key_text,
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


# The node types the Viewer routes to `EntityView` — and, since the double-pane fix,
# `CorrespondentView` for `Correspondent`. Kept as the set of strings a search row's
# `type` can carry, which is the same list `_name_matches` writes.
_ENTITY_NODE_TYPES = frozenset(
    {"Correspondent", "Person", "Place", "Organization", "Product"}
)


def _kb_citation(trace: list[dict[str, Any]]) -> str | None:
    """The title of the KB section that answered this turn, or `None`.

    **Read from the tool result, not from the model.** The model may name the section in
    prose (and get it wrong), or not mention it at all while answering from it. The scoring
    already happened in `kb.search`, so the section the docs came from is a fact the server
    holds — this reads it rather than asking.

    First `kb` call only: a turn has one tool round, and `kb.search` already ranked the
    sections, so the head of the list is the one worth naming. A `kb` call with no section
    (the index, or a no-match fallback) yields `None` — there is no citation to give.
    """
    for call in trace:
        if call.get("name") != "kb":
            continue
        result = call.get("result") or {}
        sections = result.get("app_sections")
        if not isinstance(sections, list) or not sections:
            continue
        first = sections[0]
        if not isinstance(first, dict):
            continue
        # A bare index entry has a `gist` and no `doc`; a no-match fallback is exactly that.
        if not first.get("doc"):
            return None
        return first.get("title") or first.get("id")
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
        # **The feed wants the split; the model must not see it.** Read it before the
        # `_for_model` shrink, and strip it from what is sent back to Ollama's context —
        # the same boundary rule as MCP (`tools._strip_timings`).
        result_timings = (
            result.get(tools.TIMINGS_KEY) if isinstance(result, dict) else None
        ) or None
        refused = (
            isinstance(result, dict)
            and "not available in this session" in str(result.get("error", ""))
        )
        trace.append({
            "name": name,
            "args": arguments,
            "result": tools._strip_timings(result),
            "timings": result_timings,
            "ms": round((time.perf_counter() - call_started) * 1000, 1),
            "ok": not (isinstance(result, dict) and "error" in result),
            # **A pin the model ignored, started from here.** Measured twice (20:54,
            # 09:40): pinned `run_cypher`, the model called something else, the allowlist
            # refused it, and the turn then died as `empty reply` — a label that points at
            # the *answer pass* when the cause is the *choice*. The flag travels with the
            # call so `chat()` can say which happened without re-deriving it.
            "refused": refused,
        })
        fed = _for_model(name, tools._strip_timings(result))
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

    **A search result is projected, not dumped.** Measured 2026-12-02: nine
    `search_vector` hits serialised to 4,727 chars against a 1,200 budget, so the model was
    handed *three* rows and a "truncated" note — it lost six hits to JSON punctuation. A
    projected row carries what a model can act on (`thread`, `msg`, `from`, `about`, `text`)
    and drops what only the Viewer needs (`key`, `chat_id`, `message_id`, `score` to 3 dp),
    so ten hits fit and the truncation path is not reached for an ordinary query.
    """
    text = json.dumps(result, ensure_ascii=False, default=str)
    if len(text) <= MAX_TOOL_CHARS:
        return text

    # **Project first, then decide.** The budget test above is on the raw JSON; a search result
    # that only overflows because of embedding-scale keys and Viewer-only fields should be
    # projected down and sent *whole*, not cut to three sample rows.
    #
    # `params` is dropped for the model: on a vector search it holds the 768-float embedding the
    # tool was called with — ~12,000 chars of numbers that cost the budget and say nothing.
    # Measured: without this the projection was still 1,669 against a 1,200 budget.
    if isinstance(result, dict):
        # **The index is titles and gists — the model's map of what it can ask for.** It was
        # summarised to a 154-char note like everything else, so a model asked "how do I turn on
        # embeddings" received `{"tool":"kb","truncated_for_model":true}` with NO titles in it
        # and guessed a section. It cannot pick from a list it was never shown.
        #
        # The index is ~2.9k chars, so it is rendered compactly: `id — title: gist`, one per
        # line. That is what a model needs to choose; the `stats` half goes, because a how-to
        # question does not want store counts.
        if isinstance(result.get("app_sections"), list):
            index = result["app_sections"]
            if index and all("doc" not in s for s in index if isinstance(s, dict)):
                lines = [
                    f"{s.get('id')} — {s.get('title')}: {s.get('gist', '')}"
                    for s in index if isinstance(s, dict)
                ]
                # **Every id must survive.** 18 sections at full gist ran past
                # `MAX_TOOL_CHARS` and lost the tail — `mcp-keys`, `ollama-models`, `chat`,
                # `graph-model`, `running` — which is exactly where an app question lands.
                # The gist is trimmed, never the id: a model needs the name to call it, and
                # the title to recognise it; the gist is a hint it can afford to lose.
                text = "KB SECTIONS (call kb again with one of these ids):\n" + "\n".join(lines)
                # **Every id must survive.** With gists this now runs past `MAX_TOOL_CHARS`
                # and dropped the tail — which is where an app question lands. Shorten the
                # gist until all of them fit; the id and title are what a model needs.
                for gist_len in (44, 30, 20, 0):
                    if len(text) <= MAX_TOOL_CHARS:
                        break
                    lines = [
                        f"{s.get('id')} — {s.get('title')}"
                        + (f": {(s.get('gist') or '')[:gist_len]}" if gist_len else "")
                        for s in index if isinstance(s, dict)
                    ]
                    text = ("KB SECTIONS (call kb again with one of these ids):\n"
                            + "\n".join(lines))
                return text
        # **A KB section is prose the user asked for, so it is passed through WHOLE.** It has no
        # rows to project, so before this it fell through to the summary at the bottom: the
        # model got `{"tool":"kb","truncated_for_model":true}` and ~150 chars of note, and
        # answered "look in the settings for an Ollama option" — bland advice invented to fill
        # the gap. Measured 2026-12-08 on the `ollama-models` section (1,027 chars of exact
        # instructions, 154 chars delivered).
        #
        # `stats` is dropped when a section is requested: it is store counts, irrelevant to
        # "how do I ___" and 600 chars of the budget. The `doc` alone fits easily.
        sections = result.get("app_sections")
        if isinstance(sections, list) and sections:
            docs = [s for s in sections if isinstance(s, dict) and s.get("doc")]
            if docs:
                # **Trim the LIST, never the docs.** Three matching sections run ~4k chars
                # against a 1.4k budget, and the old code then fell through to the summary
                # note — sending the model 194 chars instead of the answer. Sending one whole
                # doc beats sending three truncated ones, and beats a note by any measure.
                meta = {k: result.get(k) for k in ("app_version", "app_spec_date", "match_count")
                        if result.get(k) is not None}
                for count in range(len(docs), 0, -1):
                    candidate = {"app_sections": docs[:count], **meta}
                    candidate_text = json.dumps(candidate, ensure_ascii=False, default=str)
                    if len(candidate_text) <= MAX_TOOL_CHARS:
                        return candidate_text
                # Even one doc is too big: the doc is still the answer, so send it alone.
                return json.dumps({"app_sections": docs[:1]}, ensure_ascii=False, default=str)
        slick = {k: v for k, v in result.items() if k != "params"}
        # **Project from the sections, never from a pre-split flat list.** The model is handed
        # `nodes` and `messages` as separate lists so it sees what the Viewer shows
        # (`SCRATCH-template-scheme` §1), and each list is trimmed to fit. A message-only
        # return simply has an empty `nodes` list; a node-heavy one has the opposite.
        if isinstance(slick.get("sections"), dict):
            sec = slick["sections"]
            nodes = [r for r in (sec.get("nodes") or []) if isinstance(r, dict)]
            messages = [r for r in (sec.get("messages") or []) if isinstance(r, dict)]
            base = {k: v for k, v in slick.items() if k != "sections"}
            base["count"] = {"nodes": len(nodes), "messages": len(messages)}
            # Trim messages first: they are the bulky rows and the evidence the model cites.
            for keep in (len(messages), 6, 5, 4, 3):
                if keep > len(messages):
                    continue
                projected = {
                    **base,
                    "sections": {
                        "nodes": [_project_row(r) for r in nodes],
                        "messages": [_project_row(r) for r in messages[:keep]],
                    },
                }
                if keep < len(messages):
                    projected["shown"] = {"nodes": len(nodes), "messages": keep}
                    projected["note"] = (
                        f"showing all {len(nodes)} nodes and the top {keep} of "
                        f"{len(messages)} messages; the rest rank lower."
                    )
                projected_text = json.dumps(projected, ensure_ascii=False, default=str)
                if len(projected_text) <= MAX_TOOL_CHARS:
                    return projected_text
        for key in ("hits", "rows"):
            value = slick.get(key)
            if isinstance(value, list) and value:
                # **Trim rows before cutting fields.** Measured on `search_vector`: a projected
                # row is ~270 chars (the `msg` key and the thread title dominate), so 9 rows are
                # 2,423 against a 1,200 budget. Sending 4 complete rows beats sending 9 rows with
                # their identity stripped — a model that cannot name a message cannot cite one.
                for keep in (len(value), 6, 5, 4, 3):
                    if keep > len(value):
                        continue
                    projected = {**slick, key: [_project_row(r) for r in value[:keep]]}
                    if keep < len(value):
                        projected["shown"] = keep
                        projected["note"] = (
                            f"showing the top {keep} of {len(value)} hits; the rest rank lower."
                        )
                    projected_text = json.dumps(projected, ensure_ascii=False, default=str)
                    if len(projected_text) <= MAX_TOOL_CHARS:
                        return projected_text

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
                summary[f"{key}_sample"] = [_project_row(r) for r in value[:5]]
        kept = len(summary.get("hits_sample") or summary.get("rows_sample") or [])
        summary["note"] = (
            f"result was {len(text)} chars; {kept} of them are shown in short form. "
            "Ask a narrower question if you need more."
        )
    return json.dumps(summary, ensure_ascii=False, default=str)


def _project_row(row: Any) -> Any:
    """One row, reduced to what a model can use. **A message row says it is a message.**

    This is the whole finding of 2026-12-02: the Viewer collapses a conversation to one row on
    purpose (`MSG_CAP`), and the model was handed that same row — `thread_key` first, a snippet,
    a score — so it read the hit as *the conversation* and could not say which message matched.
    The projection keeps the message identity (`node`, `msg`) and its context (`thread`,
    `from`, `at`, `about` for `:MENTIONS`), so a model can cite one message and say what it was
    about.

    Non-message rows (a Thread, a Correspondent, an entity) are reduced to their name and key,
    because that is all a follow-up call needs.
    """
    if not isinstance(row, dict):
        return row

    if row.get("node") == "Message" or row.get("match") == "body":
        corr = row.get("thread_corr") or []
        if not corr:
            # **Template message rows name the thread in `thread`/`thread_title` and the
            # sender in `sender`** (aliases the search tools never emit), so both spellings
            # are read here — otherwise a template message row feeds no identity at all.
            for source in ("thread_corr", "correspondents"):
                value = row.get(source)
                if value:
                    corr = value if isinstance(value, list) else [value]
                    break
        out = {
            "node": "Message",
            "thread": row.get("in_thread") or row.get("thread_title"),
            # **`thread_key` is the openable id, and it was missing.** `_shown_node` verifies a
            # SHOW against the keys the tools returned; a message row offered only `msg`, so a
            # model asked for "the thread that mentions X" held a message key and either SHOWed
            # nothing or opened a single message. Measured 2026-12-08: `search_vector` returned
            # 8 message rows and the 4B never SHOWed once, on either turn.
            "thread_key": row.get("thread_key"),
            # A model quoting a message needs the message key, which is how a later
            # `message_view` call names it.
            "msg": row.get("key"),
            # **`with` is who the conversation is with.** The owner's own messages carry a
            # placeholder `sender_name` (an account name, a bare phone number) and read
            # as a wrong person; measured 2026-12-04 on the Nando sauce turns, where the
            # model concluded "Chad Greer is not among the senders" partly because the
            # fed rows named placeholder senders. The thread's correspondents are the
            # identity a user (and the reply) should name.
            "with": corr,
            "from": row.get("sender_name") or ("me" if row.get("is_self") else "them"),
            "is_self": bool(row.get("is_self")),
        }
        if row.get("ts_utc"):
            out["at"] = str(row["ts_utc"])[:16]
        if row.get("mentions"):
            out["about"] = row["mentions"]
        if row.get("replied_to"):
            out["re"] = row["replied_to"]
        body = row.get("snippet") or row.get("body") or ""
        out["text"] = body[:160]
        if row.get("score") is not None:
            out["score"] = round(float(row["score"]), 3)
        return out

    return {
        k: v for k, v in row.items()
        if k in ("type", "kind", "label", "title", "name", "key", "thread_key",
                 "platform", "snippet", "score", "match", "mentions", "count")
    }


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
