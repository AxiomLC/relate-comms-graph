"""Can a model actually use the KB — find the right section, read it, and answer from it?

**The question, and why it is separate from `llm_template_bench`.** That bench scores *routing*
against the four chat tools, so `kb` appears there only as "did it choose `kb`". This asks the
next three questions, each of which can fail while routing succeeds:

  1. **Did it get the index?** The `kb` schema advertises `section` but names no ids — the
     prompt deliberately omits the 15 ids to save ~182 chars a turn
     (`test_the_prompt_does_not_list_kb_topics`). So the first call must be *bare*.
  2. **Did it pick the right id** from the index, on a second call?
  3. **Did the answer come from the doc?** Judged by phrases that exist in exactly one
     section. A model that bluffs scores 0 even if it called `kb` twice.

**The gradient, which is the point.** `--level 1` is two plain questions; `--level 2` adds
the awkward phrasings and the negative cases. Run level 1 on each model first. If **all three
models fail level 1**, stop — level 2 measures nothing but a longer run. The runner reports
that verdict itself (`stop_after_level_1`), rather than leaving it to be read off a table.

**The fallback this also measures.** `answer_displayed` records whether the reply repeats the
section's own text. A model that cannot choose between sections can still *copy* one, and that
is a usable degrade — so it is scored separately from choosing correctly, not folded in.

    python -m tools.kb_bench                    # all models, level 1 then 2
    python -m tools.kb_bench --level 1          # the gate
    python -m tools.kb_bench --model qwen3.5:4b # one model
    python -m tools.kb_bench --prompt "how do I export WhatsApp?"

Modelled on `tools/llm_template_bench.py`: same Ollama call shape, same `models.OPTIONS` and
`KEEP_ALIVE` (a bench that omits them measures a cold model reloading), `temperature: 0` so a
run replays, one JSON line per trial in `store/profile/kb_bench.jsonl`.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

from relate_comms import kb as kb_module
from relate_comms import models, paths, tools

OLLAMA = "http://127.0.0.1:11434"


# **A selection turn is ~54 tokens; a prose answer is ~800.** Capping at 320 makes a failure
# fast instead of turning one bad prompt into a two-minute trial (measured 2026-12-03).
_BENCH_OPTIONS = {**models.OPTIONS, "num_predict": 320}


# **The two rounds a real turn makes, in the app's own words.** `_choose` in
# `llm_template_bench` uses a deliberately short prompt with no routing summary; here the
# question IS routing, so the system prompt has to be the honest production one — otherwise
# the bench measures a prompt no user has. Copied by import, not restated, so a change to the
# router's prompt cannot leave this bench measuring an older app.
def _system_prompt() -> str:
    from app.routers.chat import SYSTEM_PROMPT

    return SYSTEM_PROMPT


def _kb_schema() -> dict[str, Any]:
    from app.routers.chat import _ollama_tool

    return _ollama_tool("kb")


# ---------------------------------------------------------------------------- cases

# **`must` is the judge: a phrase that exists in that section and nowhere else.** Taken from
# the `doc` text itself, so it cannot drift silently — `_validate_cases` asserts every phrase
# is present in the labelled section and absent from all others at import time.
LEVEL_1: tuple[dict[str, Any], ...] = (
    {
        "prompt": "how do I export my WhatsApp messages?",
        "expect": "whatsapp-export",
        "must": ["Contactdock"],
    },
    {
        "prompt": "is my message history at risk?",
        "expect": "security-risk",
        "must": ["god mode"],
    },
)

LEVEL_2: tuple[dict[str, Any], ...] = (
    {
        "prompt": "how do I get my Outlook mail into this?",
        "expect": "outlook-pst",
        "must": ["Outlook Data File"],
    },
    {
        "prompt": "my pst file is massive, why?",
        "expect": "outlook-pst",
        "must": ["attachments sit in the file"],
    },
    {
        "prompt": "can i search if i havent run the embeddings yet?",
        "expect": "ingest",
        "must": ["Embed Ingest"],
    },
    {
        "prompt": "why dont my suppliers show up as companies in the graph?",
        "expect": "graph-model",
        "must": ["dictionar"],
    },
    {
        "prompt": "what port does it run on",
        "expect": "running",
        "must": ["8100"],
    },
    {
        "prompt": "how do i let my IDE's agent read this",
        "expect": "mcp-keys",
        "must": ["stdio"],
    },
    # ---- the negatives: a model that answers EVERYTHING from the KB looks perfect above.
    {
        "prompt": "who do I talk to about money?",
        "expect": None,
        "expect_tool": "run_cypher_template",
        "must": [],
    },
    {
        "prompt": "find the message about my car",
        "expect": None,
        "expect_tool": "messages_topic_h",
        "must": [],
    },
)


def _validate_cases() -> None:
    """Every `must` phrase really does pick out its section. Fails loudly at import."""
    docs = {s["id"]: s["doc"] for s in kb_module.SECTIONS}
    for case in (*LEVEL_1, *LEVEL_2):
        want = case["expect"]
        for phrase in case["must"]:
            if want is None:
                continue
            if phrase.lower() not in docs[want].lower():
                raise AssertionError(
                    f"kb_bench: {phrase!r} is not in {want!r} — the case judges the wrong text"
                )
            others = [i for i, d in docs.items() if i != want and phrase.lower() in d.lower()]
            if others:
                raise AssertionError(
                    f"kb_bench: {phrase!r} also appears in {others} — it does not identify {want!r}"
                )


_validate_cases()


# ---------------------------------------------------------------------------- model calls


def _post(model: str, messages: list[dict[str, Any]], tool_names: list[str]) -> dict[str, Any]:
    """One turn. Returns the tool call (or the reason there was none), never raises."""
    import httpx

    from app.routers.chat import _ollama_tool

    started = time.perf_counter()
    try:
        response = httpx.post(
            f"{OLLAMA}/api/chat",
            json={
                "model": model,
                "messages": messages,
                # **The real chat offers four tools**, so a routing test has to as well —
                # offering only `kb` would score every model 100% on "found the KB".
                "tools": [_ollama_tool(name) for name in tool_names],
                "stream": False,
                "think": models.THINK,
                "keep_alive": models.KEEP_ALIVE,
                "options": _BENCH_OPTIONS,
            },
            timeout=180.0,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # noqa: BLE001 - a dead model is a result to record
        return {
            "called": False,
            "reason": f"{type(exc).__name__}: {exc}",
            "ms": (time.perf_counter() - started) * 1000,
        }

    message = payload.get("message") or {}
    calls = message.get("tool_calls") or []
    ms = (time.perf_counter() - started) * 1000
    if not calls:
        return {
            "called": False,
            "reason": "answered in prose, no tool call",
            "reply": (message.get("content") or "")[:300],
            "content": message.get("content") or "",
            "ms": ms,
        }

    fn = calls[0].get("function") or {}
    args = fn.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {}
    return {
        "called": True,
        "name": fn.get("name"),
        "args": args if isinstance(args, dict) else {},
        "content": message.get("content") or "",
        "ms": ms,
    }


def _try_sections(model: str, prompt: str, system: str) -> dict[str, Any]:
    """The real two-round path: bare call → read index → call with an id.

    **A `section` in round 1 that is not a real id is a miss, not a shortcut.** Measured
    2026-12-06: every model invented ids (`export`, `exporting`) on the first call even though
    the prompt says "bare for the topic list". The first version treated any `section` as a
    completed lookup and went straight to the answer round, so the index was never shown and
    the two-round contract was never tested. Now an unknown id re-runs round 1 **without** the
    argument, which is what the app would effectively force, and the invention is recorded.
    """
    known = {entry["id"] for entry in kb_module.SECTIONS}

    first = _post(
        model,
        [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        ["kb", "search_vector", "search_fulltext", "run_cypher_template"],
    )
    asked_section = (first.get("args") or {}).get("section")
    invented = bool(asked_section) and asked_section not in known

    # **The invented id is unwound, not accepted.** Re-ask bare so round 2 is judged on the
    # model's real ability to use the index rather than on a lucky or unlucky guess.
    if first.get("called") and first.get("name") == "kb" and invented:
        retry = _post(
            model,
            [{"role": "system", "content": system},
             {"role": "user", "content": prompt},
             {"role": "system", "content": (
                 f"`{asked_section}` is not a section id. Call kb with no `section` "
                 "to list the real ones."
             )}],
            ["kb"],
        )
        if retry.get("called"):
            first = retry
            asked_section = (first.get("args") or {}).get("section")

    record: dict[str, Any] = {
        "round1_tool": first.get("name"),
        "round1_section": asked_section,
        "round1_invented_id": invented,
        "round1_called": first.get("called", False),
        "round1_reason": first.get("reason"),
        "round1_prose": (first.get("reply") or "")[:200],
        "ms": round(first.get("ms") or 0, 1),
    }

    if not first.get("called") or first.get("name") != "kb":
        record["reached_round2"] = False
        return record

    # **A valid id in round 1 is its own answer.** No index needed, no second call.
    if asked_section in known:
        return _score_doc(_answer_from(model, system, prompt, asked_section, first, record))

    # ---- round 2: hand it the index exactly as the app would, then ask for a section.
    index = kb_module.index()
    tool_payload = {"sections": index, "stats": {"note": "omitted in bench"}}
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "function": {
                        "name": "kb",
                        "arguments": (first.get("args") or {}),
                    }
                }
            ],
        },
        {"role": "tool", "content": json.dumps(tool_payload)},
    ]
    second = _post(model, messages, ["kb"])

    record.update({
        "reached_round2": True,
        "round2_called": second.get("called", False),
        "round2_section": (second.get("args") or {}).get("section"),
        "round2_reason": second.get("reason"),
        "ms2": round(second.get("ms") or 0, 1),
    })

    # **Round 3 exists because the app has one.** The chat calls tools, feeds the result back,
    # and the model then answers `with no tools`. Ending at the tool call scored every model 0
    # on "answered from the doc" while it had never been asked to answer — the bench was
    # measuring a turn the app does not have.
    section = record["round2_section"]
    if not second.get("called") or section not in known:
        record["round2_content"] = (second.get("content") or "")[:1200]
        return _score_doc(record)
    return _score_doc(_answer_from(model, system, prompt, section, second, record))


def _answer_from(
    model: str,
    system: str,
    prompt: str,
    section: str,
    call: dict[str, Any],
    record: dict[str, Any],
) -> dict[str, Any]:
    """The answer pass: hand back the section's `doc` and let the model reply with no tools."""
    try:
        payload = tools.kb(section)
    except (tools.ToolError, KeyError):
        payload = {"error": f"no section {section!r}"}

    answer_call = _post(
        model,
        [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
            {"role": "assistant", "content": "",
             "tool_calls": [{"function": {"name": "kb", "arguments": call.get("args") or {}}}]},
            {"role": "tool", "content": json.dumps({k: v for k, v in payload.items()
                                                      if k in ("doc", "title", "error")})},
            {"role": "system", "content": "Answer now, from the document above. No tools."},
        ],
        [],  # no tools: this is the answer pass
    )
    record.update({
        "reached_round2": True,
        "round2_called": True,
        "round2_section": section,
        "round2_content": (answer_call.get("content") or "")[:1200],
        "answer_ms": round(answer_call.get("ms") or 0, 1),
    })
    return record


def _score_doc(record: dict[str, Any]) -> dict[str, Any]:
    """Record whether the reply repeats text that only exists in that section."""
    section = record.get("round2_section")
    try:
        doc = tools.kb(section)["doc"] if section else ""
    except (tools.ToolError, KeyError):
        doc = ""
    answer = (record.get("round2_content") or "").lower()
    record["doc_chars"] = len(doc)
    record["answer_chars"] = len(answer)
    record["displayed_doc"] = bool(doc) and answer.count(doc[:60].lower()) > 0
    return record


def _judge(record: dict[str, Any], case: dict[str, Any]) -> dict[str, Any]:
    want = case["expect"]
    got = record.get("round2_section")
    out = dict(record)

    if want is None:
        # A negative case: the expected outcome is a NON-kb tool, which round 1 records.
        out["right_tool"] = record.get("round1_tool") == case.get("expect_tool")
        out["right_section"] = False
        out["answered_from_doc"] = False
        return out

    out["right_tool"] = record.get("round1_tool") == "kb"
    out["right_section"] = got == want
    answer = (record.get("round2_content") or "").lower()
    out["answered_from_doc"] = all(p.lower() in answer for p in case["must"])
    return out


# ---------------------------------------------------------------------------- reporting


def _run(model: str, cases: tuple[dict[str, Any], ...], level: int) -> list[dict[str, Any]]:
    system = _system_prompt()
    trials = []
    for case in cases:
        record = _try_sections(model, case["prompt"], system)
        trial = _judge(record, case)
        trial.update({
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "model": model,
            "level": level,
            "prompt": case["prompt"],
            "expected": case["expect"],
        })
        trials.append(trial)
    return trials


def _append_jsonl(trials: list[dict[str, Any]]) -> None:
    try:
        path = paths.profile_dir() / "kb_bench.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            for trial in trials:
                handle.write(json.dumps(trial) + "\n")
    except OSError:
        pass  # a bench that cannot log still reports to the terminal


def _summary(trials: list[dict[str, Any]], model: str, level: int) -> dict[str, Any]:
    positives = [t for t in trials if t["expected"]]
    negatives = [t for t in trials if not t["expected"]]

    tool = sum(1 for t in trials if t.get("right_tool"))
    section = sum(1 for t in positives if t.get("right_section"))
    doc = sum(1 for t in positives if t.get("answered_from_doc"))
    display = sum(1 for t in positives if t.get("displayed_doc"))
    negatives_ok = sum(1 for t in negatives if t.get("right_tool"))

    print(f"\nmodel {model} · level {level} · {len(trials)} prompts")
    print(f"  right tool        {tool}/{len(trials)}")
    if positives:
        print(f"  right section     {section}/{len(positives)}")
        print(f"  answered from doc {doc}/{len(positives)}")
        print(f"  displayed the doc {display}/{len(positives)}   (the degrade: copies text)")
    if negatives:
        print(f"  left the KB alone {negatives_ok}/{len(negatives)}   (should be a graph tool)")

    misses = [t for t in trials if not t.get("right_tool")
              or (t["expected"] and not t.get("right_section"))]
    if misses:
        print("\n--- misses")
        for t in misses:
            got = t.get("round2_section") or t.get("round1_tool") or "(no call)"
            print(f"  {t['prompt'][:48]!r}\n    want {t['expected'] or 'a graph tool'}  got {got}")

    return {
        "model": model,
        "level": level,
        "n": len(trials),
        "right_tool": tool,
        "right_section": section,
        "answered_from_doc": doc,
        "displayed_doc": display,
        "negatives_ok": negatives_ok,
        "positives": len(positives),
        "negatives": len(negatives),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--model", action="append",
        help="repeatable; default is the chat default only (models.MODELS[0])",
    )
    parser.add_argument("--level", type=int, choices=(1, 2), default=2)
    parser.add_argument("--prompt", help="one ad-hoc prompt against all models")
    parser.add_argument("--no-log", action="store_true", help="do not append the JSONL")
    args = parser.parse_args(argv)

    # **One model by default, not all three.** A benchmark run costs real minutes on a
    # CPU-only box (~6-10 s a turn, three turns a trial), and the three models answer
    # almost identically here — measured 2026-12-06, all three picked 0/2 correct sections.
    # Pass `--model` repeatedly to compare; the default is the one the app ships.
    chosen = args.model or [models.MODELS[0]]
    system = _system_prompt()

    if args.prompt:
        for model in chosen:
            record = _try_sections(model, args.prompt, system)
            print(f"\n{model}: {args.prompt!r}")
            print(f"  round1 tool={record.get('round1_tool')!r} "
                  f"section={record.get('round1_section')!r}")
            if record.get("reached_round2"):
                print(f"  round2 section={record.get('round2_section')!r}")
                print(f"  answer: {(record.get('round2_content') or '')[:400]!r}")
            else:
                print(f"  stopped: {record.get('round1_reason')}")
        return 0

    summaries: list[dict[str, Any]] = []
    for model in chosen:
        trials = _run(model, LEVEL_1, 1)
        summaries.append(_summary(trials, model, 1))
        if not args.no_log:
            _append_jsonl(trials)

    # **The gradient gate, and it is the whole design.** Level 2 is four times the prompts
    # and a longer run per model; if no model can answer two straightforward questions at
    # level 1, a deeper set measures nothing. Reported, not silently skipped.
    passed_level_1 = [s for s in summaries if s["right_tool"] and s["right_section"]]
    if args.level == 2 and not passed_level_1:
        print(
            "\n=== stop_after_level_1: no model answered level 1 correctly.\n"
            "    The deeper set would measure a longer run of the same failure.\n"
            "    Fix the prompt or the index gist before trying level 2."
        )
        return 0

    if args.level == 2:
        for model in chosen:
            trials = _run(model, LEVEL_2, 2)
            summaries.append(_summary(trials, model, 2))
            if not args.no_log:
                _append_jsonl(trials)

    print("\n=== verdict")
    for summary in summaries:
        ok = (summary["right_section"] == summary["positives"]) and summary["positives"]
        print(f"  {summary['model']:16} L{summary['level']}  "
              f"tool {summary['right_tool']}/{summary['n']}  "
              f"section {summary['right_section']}/{summary['positives']}  "
              f"{'PASS' if ok else 'partial'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
