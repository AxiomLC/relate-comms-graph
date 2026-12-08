"""Probe the LIVE chat on one model — does it work, and is the surface legible?

**Not a bench.** No sampling, no seed, no statistics: five fixed probes through the real
`POST /api/chat`, so every rule the app enforces (pin line, one tool round, `MAX_TOOL_CHARS`,
`SHOW:` verification, two-turn history) is the app's and not a copy. A copy drifts; that is
exactly how `search_bench` stopped measuring the Viewer.

**What each probe answers.**

  1. cold "hello"      — does the model load and answer at all, and what does it cost
  2. warm "what is this app?" — can it read its own system prompt (lucidity)
  3. pin `kb`          — does it pick the right section for a real user question
  4. pin `search_vector` — does a message row turn into a SHOWed Thread in the Viewer
  5. pin `run_cypher_template` — does it pick the template and fill the slot

**Two turns is allowed, and it is the app's design, not a workaround.** `_run_turn` does one
tool round per request; the browser then sends the transcript back. So probe 4 is sent twice:
turn 1 may call the tool and answer, turn 2 is "the keys are in history, SHOW one". A model
that needs two turns is not failing — a model that never SHOWs is.

Usage:
    python -m tools.probe_chat --model qwen3.5:4b
    python -m tools.probe_chat --model lfm2.5:8b --unload-first
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

import httpx

APP = "http://127.0.0.1:8100"
OLLAMA = "http://127.0.0.1:11434"
TIMEOUT = 120.0


def _unload(model: str) -> None:
    """Drop the model so probe 1 is a real cold load.

    Without this "cold" measures whichever model Ollama happened to still hold, which for
    the second model of a run is always instant — a measurement of nothing.
    """
    try:
        httpx.post(
            f"{OLLAMA}/api/chat",
            json={"model": model, "messages": [], "keep_alive": 0},
            timeout=30.0,
        )
    except Exception:  # noqa: BLE001 - unloading is best-effort
        pass


def _turn(
    model: str,
    message: str,
    *,
    tool: str | None = None,
    history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """One real chat turn. Records the trace and the wall clock, never raises."""
    started = time.perf_counter()
    try:
        resp = httpx.post(
            f"{APP}/api/chat",
            json={"model": model, "message": message, "tool": tool,
                  "messages": history or []},
            timeout=TIMEOUT,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001 - a dead turn is a result to record
        return {
            "ok": False, "error": f"{type(exc).__name__}: {exc}",
            "ms": round((time.perf_counter() - started) * 1000),
            "reply": "", "calls": [], "shown": None,
        }
    payload["ok"] = True
    payload["ms"] = round((time.perf_counter() - started) * 1000)
    # **`tool_calls` is the route's field.** Reading `calls` returns nothing and grades every
    # turn as "no tool" while the tool ran — which is what the first run of this probe did.
    payload["calls"] = payload.get("tool_calls") or []
    return payload


def _summarise(run: dict[str, Any]) -> dict[str, Any]:
    """What a grader needs, out of the app's own trace.

    **The route's field is `tool_calls`; the trace row's is `calls`.** Reading the wrong one
    returns nothing and grades every turn "no tool" while the tool ran — which happened twice
    before this line existed.
    """
    calls = run.get("tool_calls") or run.get("calls") or []
    first = calls[0] if calls else {}
    return {
        "ok": run.get("ok", False),
        "error": run.get("error"),
        "ms": run.get("ms"),
        "reply": (run.get("reply") or "")[:400],
        "tool": first.get("name"),
        "args": first.get("args"),
        "n": first.get("n"),
        "ok_call": first.get("ok"),
        "refused": first.get("refused"),
        "shown": run.get("shown"),
        "shown_by": run.get("shown_by"),
        "viewer": run.get("viewer"),
        "ms_call": first.get("ms"),
    }


def _probe_hello(model: str, *, cold: bool) -> dict[str, Any]:
    if cold:
        _unload(model)
        time.sleep(1.0)
    run = _turn(model, "hello")
    return {"probe": "1 cold hello" if cold else "1b warm hello", **_summarise(run)}


def _probe_app(model: str) -> dict[str, Any]:
    run = _turn(model, "what is this app?")
    return {"probe": "2 what is this app?", **_summarise(run)}


def _probe_kb(model: str) -> dict[str, Any]:
    run = _turn(model, "How do I export my mobile SMS text messages?", tool="kb")
    got = _summarise(run)
    args = got.get("args") if isinstance(got.get("args"), dict) else {}
    section = args.get("section")
    reply = (got.get("reply") or "").lower()
    # **Two separate failures, graded separately.** A right section with a vague answer is a
    # different defect from a blank section, and collapsing them hid which one to fix.
    got["section"] = section
    got["mentions_tool"] = "sms backup" in reply
    if section == "sms-export" and got["mentions_tool"]:
        got["graded"] = "PASS"
    elif section == "sms-export":
        got["graded"] = "right section, vague answer"
    else:
        got["graded"] = f"SECTION={section!r}"
    return {"probe": "3 pin kb / sms export", **got}


def _probe_vector(model: str) -> dict[str, Any]:
    """Two turns by design: find, then SHOW.

    Turn 1 asks for the answer; turn 2 hands the transcript back and says the keys are in
    history. The chat allows five history turns, so this is the app's own two-turn path.
    """
    q = "Find the Thread with the most messages that mentions food."
    first = _turn(model, q, tool="search_vector")
    got = _summarise(first)
    out: dict[str, Any] = {"probe": "4a pin search_vector / find food thread", **got}

    if got.get("shown"):
        out["graded"] = "PASS (shown on turn 1)"
        return out

    history = [
        {"role": "user", "content": q},
        {"role": "assistant", "content": first.get("reply") or ""},
    ]
    second = _turn(
        model,
        "Now open the best matching Thread in the Viewer. Reply with SHOW:<its key> "
        "and nothing else.",
        tool="search_vector",
        history=history,
    )
    got2 = _summarise(second)
    out["turn2"] = got2
    out["graded"] = "PASS (turn 2)" if got2.get("shown") else "NO SHOW"
    return out


def _probe_template(model: str) -> list[dict[str, Any]]:
    out = []
    for q, expect_topic in (
        ("Who have I talked to about kitchen appliances?", "kitchen"),
        ("Who did I talk to about my car more recently?", "car"),
    ):
        run = _turn(model, q, tool="run_cypher_template")
        got = _summarise(run)
        args = got.get("args") if isinstance(got.get("args"), dict) else {}
        template = args.get("template")
        topic = args.get("topic") or ""
        rows = got.get("n") or 0
        # **A bare id, not `who_topic_h(topic)`.** The parenthesis form was the 4B's habit and
        # it means the model is reading the id out of the prose rather than the schema.
        bare = isinstance(template, str) and "(" not in template
        ok = bare and template == "who_topic_h" and expect_topic in topic.lower() and rows > 0
        got["graded"] = (
            "PASS" if ok
            else f"template={template!r} topic={topic!r} rows={rows}"
        )
        out.append({"probe": f"5 {q}", **got})
    return out


def _probe_show(model: str) -> list[dict[str, Any]]:
    """Two SHOW questions, each allowed two turns. **Different words, same intent.**

    The user's own phrasing ("show me", "chatted with") is what the prompt has to survive —
    a question shaped like the tool's schema tests nothing a user would type.
    """
    out: list[dict[str, Any]] = []
    for q in (
        "Show me top hit of chats about food",
        "Show me who i chatted with about European travel?",
    ):
        first = _turn(model, q, tool="search_vector")
        got = _summarise(first)
        row: dict[str, Any] = {"probe": f"SHOW {q}", **got}
        if got.get("shown"):
            row["graded"] = "PASS (turn 1)"
            out.append(row)
            continue
        history = [
            {"role": "user", "content": q},
            {"role": "assistant", "content": first.get("reply") or ""},
        ]
        second = _turn(
            model,
            "Open the best one in the Viewer. Reply with SHOW:<its thread key> only.",
            tool="search_vector",
            history=history,
        )
        got2 = _summarise(second)
        row["turn2"] = got2
        # **A second tool call is still a SHOW attempt** — grade the marker, not the path.
        row["graded"] = "PASS (turn 2)" if got2.get("shown") else "NO SHOW"
        out.append(row)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--unload-first", action="store_true")
    ap.add_argument("--only-show", action="store_true",
                    help="just the two SHOW probes")
    ap.add_argument("--out", default=None, help="JSON file to write (default: stdout only)")
    args = ap.parse_args()

    if args.only_show:
        results = _probe_show(args.model)
    else:
        results = [
            _probe_hello(args.model, cold=True),
            _probe_hello(args.model, cold=False),
            _probe_app(args.model),
            _probe_kb(args.model),
            *_probe_show(args.model),
            *_probe_template(args.model),
        ]

    for row in results:
        print(json.dumps(row, ensure_ascii=False))
        sys.stdout.flush()

    if args.out:
        with open(args.out, "w", encoding="utf-8") as handle:
            json.dump({"model": args.model, "results": results}, handle, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
