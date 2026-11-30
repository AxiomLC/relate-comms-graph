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

router = APIRouter(prefix="/api/chat", tags=["chat"])

OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
TIMEOUT = httpx.Timeout(connect=3.0, read=180.0, write=10.0, pool=3.0)

# Tools the chat may call. **Four, and every one of them is self-sufficient.**
#
# Fewer tools, better selection: a local 8B model given seven overlapping options picks
# the wrong one; given four distinct ones it mostly does not.
#
# **`thread_arc` and `message_view` are deliberately absent.** Both need a key from a
# previous call, which the chat's single tool round cannot supply — the model would have
# to invent a `thread_key`. Opening a thread is the Viewer's job: a result row already
# calls `/api/thread/{key}` on click, deterministically, with no model in the path. MCP
# keeps both, because an IDE agent has its own loop and its own history (§11).
#
# `graph_slice` is absent for a different reason: it is the canvas payload (1,546 nodes),
# not something an 8B model can read. `run_cypher` covers structural questions.
# `types_present` is absent because the prompt never mentions it.
_CHAT_TOOLS = (
    "kb", "search_vector", "search_fulltext", "run_cypher",
)

# Tool results are fed back to the model as text. A 1,546-node slice or 200 message
# bodies will blow the context and the model starts answering a different question.
MAX_TOOL_CHARS = 4000

# **The KB topic ids, in the prompt.** The chat allows one tool round, so the model
# cannot call `kb()` for the index and then `kb(section=...)` for the document — it has
# to name the section on the first call. Listing the ids costs ~150 chars and removes
# the need for a second round entirely.
#
# Built from `kb.index()` rather than typed out, so adding a section to `kb.py` cannot
# leave the prompt pointing at a topic that no longer exists.
_KB_TOPICS = ", ".join(entry["id"] for entry in kb_module.index())

SYSTEM_PROMPT = f"""You answer questions about the user's own message history, which is \
stored as a graph in a local database.

WHICH TOOL
- about the APP (how to export, what is scrubbed, is it safe, how to start) -> kb
  topics: {_KB_TOPICS}
  pass section=<id> to read one in full; no section returns the index plus store stats
- about the DATA (who, when, how many, show me) -> search_vector first
- an exact word or phrase, or search_vector says no embeddings -> search_fulltext
- anything structural the tools cannot do -> run_cypher

search_vector matches meaning ("money I owe someone"); search_fulltext matches exact \
words. Prefer search_vector unless it fails.

THE GRAPH (for run_cypher)
Nodes: Thread, Correspondent, Message, Attachment, Place, Organization, Product.
Edges: (Message)-[:IN]->(Thread); (Thread)-[:WITH]->(Correspondent); \
(Message)-[:MENTIONS]->(Place|Organization|Product).
:Merged = folded across platforms. Filter on `platforms` (a list), never `platform`.
is_self = the owner. Never match sender_name — it varies (You, Dave, Mark Jones).
Thread title: "<name | phone | subject>; MM-DD-YYYY[->]".
Correspondent = the other party, key person:<name>. Person extraction is NOT wired, \
so a person's name has no MENTIONS edge — only Place, Organization, Product do.

RULES
- Use the tools. Do not guess at counts, names or dates.
- The store is whole. A UI filter does not hide anything from you.
- If a tool returns truncated: true, say the answer is partial and give the number you \
saw.
- Aliases like PHONE-1 are redacted values, not typos.
- If you cannot tell whether the user means the app or their data, ask one short \
question.
- Be brief. The user is looking at a graph, not reading an essay."""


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

    messages: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
    messages += [{"role": m.role, "content": m.content} for m in request.messages]
    messages.append({"role": "user", "content": request.message})
    if pinned:
        # Without this a weak model offered a single tool may still answer in prose,
        # because it never found a tool to *choose*.
        #
        # **"Do not print the query" is not padding.** Measured: `qwen3:1.7b` with
        # `run_cypher` pinned made **zero** tool calls and wrote the Cypher into the
        # reply instead — 109 chars of prose, no rows, no Viewer update. The tool was
        # offered and the model answered as if it were a text completion.
        messages.append({
            "role": "system",
            "content": (
                f"The user has chosen `{pinned}`. Call it now, with arguments written "
                "from their message. Do not print the query or the arguments in your "
                "answer — call the tool, then answer from its result."
            ),
        })

    trace: list[dict[str, Any]] = []
    timings: dict[str, float] = {}
    turn_started = time.perf_counter()
    prompt_chars = sum(len(m.get("content") or "") for m in messages)

    def _record(error: str | None = None, reply_chars: int = 0) -> None:
        """One line per turn. Never raises — see `chat_trace.record`."""
        chat_trace.record(
            model=model,
            pinned=pinned,
            prompt_chars=prompt_chars,
            history_turns=len(request.messages),
            tools=allowed,
            calls=[
                {"name": c["name"], "args": c["args"], "ms": c.get("ms", 0),
                 "ok": c.get("ok", True)}
                for c in trace
            ],
            decision_ms=timings.get("decision_ms", 0.0),
            answer_ms=timings.get("answer_ms", 0.0),
            total_ms=(time.perf_counter() - turn_started) * 1000,
            reply_chars=reply_chars,
            error=error,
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
        _record("empty reply")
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
        _record("cypher in reply, no tool call", reply_chars=len(reply))
        raise tools.ToolError(
            "The model wrote a query instead of running it. Try again, or switch to "
            "a model that calls tools (lfm2.5:8b)."
        )

    _record(reply_chars=len(reply))
    return {"reply": reply, "tool_calls": trace, "model": model}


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
        trace.append({
            "name": name,
            "args": arguments,
            "result": result,
            "ms": round((time.perf_counter() - call_started) * 1000, 1),
            "ok": not (isinstance(result, dict) and "error" in result),
        })
        messages.append({
            "role": "tool",
            "content": _for_model(name, result),
        })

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
