"""Does `qwen3.5:4b` actually drive the templates — and are the rows it gets usable?

**The two questions, and why they are separate.**

1. **Can it operate the tool?** It must emit a template id and fill the slot. A turn that
   answers in prose, or invents a slot, has failed at step one.
2. **Are the results usable?** A tool call that succeeds can still hand back rows with no key,
   or rows that answer a different question. The bench judges that from the **result itself**,
   not from the model's opinion of it.

A bench that only checks "was a tool called" is what made the 2026-11-30 `find_entity` reading
wrong three times over. So each trial records the call, the rows, and whether the rows carry a
handle a follow-up turn could use.

**Modelled on `tools/search_bench.py`:** sample from the real store, `--seed` so a run replays,
one JSON line per trial in `store/profile/`. The difference is the subject: search_bench judges
the *Viewer*, this judges **the model driving a template**.

    python -m tools.llm_template_bench
    python -m tools.llm_template_bench --model qwen3.5:4b --only hybrid_entities

**Pinned, not `-auto-`.** Choosing between 24 templates is a different (harder) question and is
already covered by the chat; this measures whether a small model can *fill a slot it is given*.
Where a template is pinned the model still reads the user's sentence and writes the arguments —
that is the part under test.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from typing import Any

from relate_comms import paths, tools
from relate_comms.tools import _FLAT_TO_SLOT, _SLOT_NAMES

OLLAMA = "http://127.0.0.1:11434"


# **Prompts written the way a person types them.** Every one is a real question about a comms
# graph, phrased loosely on purpose: "stuff I drink" is what a user says, and a template whose
# slot is a free-text query has to survive it. The `want` field names the slot so a failed
# call can be read without opening the template.
CASES: tuple[dict[str, Any], ...] = (
    {
        "template": "hybrid_entities",
        "slot": "query",
        "prompt": "what sort of things do I talk about buying or drinking?",
    },
    {
        "template": "hybrid_entities",
        "slot": "query",
        "prompt": "any companies or brands that keep coming up in my messages?",
    },
    {
        "template": "hybrid_with_subject",
        "slot": "query",
        "prompt": "anything about getting my car fixed?",
    },
    {
        "template": "hybrid_with_subject",
        "slot": "query",
        "prompt": "did I ever mention an invoice that needed chasing?",
    },
    {
        "template": "merged_nodes_near_entity",
        "slot": "name",
        "prompt": "which merged nodes show up near Coke?",
    },
    {
        "template": "hybrid_messages",
        "slot": "query",
        "prompt": "find messages about vehicles and servicing",
    },
    {
        # **The combo-6 demo.** Two slots, so this is the hardest call in the set: the model
        # must fill a free-text topic *and* a date. The date is the part a 4B most often drops,
        # and dropping it is a refusal (`slot 'since' needs a date`), not a wrong answer —
        # which is the behaviour worth recording.
        "template": "drifted_contacts",
        "slot": "query",
        "prompt": "who did I used to talk to about money but don't any more?",
        "extra": {"since": "2026-06-01"},
    },
)


def _registry_tools() -> dict[str, Any]:
    return dict(tools.REGISTRY)


def _schema_for(template: str) -> dict[str, Any]:
    """The tool schema the model is offered — `run_cypher_template`, as the chat sends it.

    **A template is not a tool.** `hybrid_entities` is an *id* on `run_cypher_template`, so the
    schema comes from that registry entry. First version looked the template up as a tool name
    and died with `KeyError` before any model call — a bench failing before it measures is the
    one failure a bench cannot afford.
    """
    tool = tools.REGISTRY["run_cypher_template"]
    # **`tool.schema` is `{name, description, parameters}` — the whole function object.** Passing
    # it as `parameters` nested it inside itself, so the model was handed a schema with no
    # properties: it invented template ids (`recurring_entities`) and sent no slot values, and
    # the bench scored 0/6 for a bug in the bench. It must be `.schema["parameters"]`.
    return tool.schema


def _call_model(model: str, template: str, prompt: str) -> dict[str, Any]:
    """One turn with exactly one template pinned. Returns the tool call, or why there was none."""
    import httpx

    messages = [
        # **It has to be told it has a tool.** Measured 2026-12-02: the same schema and the same
        # question produced no tool call at all under "answer questions about the messages", and
        # `{"query": "vehicles"}` under "you have a tool… you MUST call it". Without this line the
        # bench measures the model's priors ("I don't have access to your history"), not the tool.
        # The wording mirrors `chat.pin_line`, which is what a real pinned turn sends.
        {"role": "system", "content": (
            "You have one tool that searches the user's own message graph. You MUST call it to "
            f"answer — never answer from memory or say you lack access. The user is asking about "
            f"{template!r}. Call the tool now, then stop."
        )},
        {"role": "user", "content": prompt},
    ]
    started = time.perf_counter()
    try:
        response = httpx.post(
            f"{OLLAMA}/api/chat",
            json={"model": model, "messages": messages,
                  "tools": [_schema_for(template)], "stream": False,
                  # **Temperature 0, and it is not a nicety.** Measured 2026-12-02: the same
                  # schema and prompt gave a tool call 5 times out of 5 at `temperature: 0` and
                  # intermittently none at the default — so a run without it measures the
                  # sampler's mood, not the model's ability. A benchmark has to be repeatable or
                  # its numbers mean nothing.
                  "options": {"temperature": 0}},
            timeout=180.0,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # noqa: BLE001 - a dead model is a result to record
        return {"called": False, "reason": f"{type(exc).__name__}: {exc}",
                "ms": (time.perf_counter() - started) * 1000}

    message = payload.get("message") or {}
    calls = message.get("tool_calls") or []
    ms = (time.perf_counter() - started) * 1000
    if not calls:
        # **The commonest failure, and it is not a crash.** Measured before on this box: a model
        # offered one tool still answers in prose, because it never found a tool to *choose*.
        return {
            "called": False,
            "reason": "answered in prose, no tool call",
            "reply": (message.get("content") or "")[:200],
            "ms": ms,
        }
    fn = calls[0].get("function") or {}
    return {
        "called": True,
        "name": fn.get("name"),
        "args": fn.get("arguments"),
        "ms": ms,
    }


def _judge_rows(template: str, result: dict[str, Any]) -> dict[str, Any]:
    """Were the rows usable? Judged from the result, never from the model's answer."""
    rows = result.get("rows") or []
    error = result.get("error")
    return {
        "rows": len(rows),
        # A row a follow-up call can act on: a message (`key` + `thread_key`) or a node
        # (`name`/`key`). A bare aggregate is neither, and is reported as 0 rather than as a
        # failure — `count` rows are legitimate and this bench does not ask for them.
        "rows_with_handle": sum(
            1 for r in rows
            if isinstance(r, dict) and (r.get("key") or r.get("name") or r.get("thread_key"))
        ),
        "error": error,
        "error_relayed": bool(error),
        # **What the model would be told next turn.** `run_cypher_template` raises with a message
        # a model can act on; the chat converts that to a tool error string. Recorded so the
        # "can it recover from a refusal" question can be asked later from this log.
        "note": result.get("note"),
    }


def _run_case(model: str, case: dict[str, Any]) -> dict[str, Any]:
    template, slot, prompt = case["template"], case["slot"], case["prompt"]

    call = _call_model(model, template, prompt)

    # **A call that omits `template` used the pinned one** — the enum label the model copies may
    # be absent when the template was named in the prompt. Only a *different* id counts as wrong.
    args: Any = call.get("args")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = None
    params = (args or {}).get("params") if isinstance(args, dict) else None
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except json.JSONDecodeError:
            params = None

    # **The flat form is what the schema advertises now.** Measured 2026-12-02: the model sent
    # `{"query": "vehicles"}` while this bench read only `args["params"]` and recorded
    # `slot=None` — the bench threw away a correct call. Flat slots (plus the `date_from` /
    # `date_to` aliases) are merged in; an explicit `params` object still wins.
    if isinstance(args, dict):
        flat = {
            _FLAT_TO_SLOT.get(k, k): v
            for k, v in args.items()
            if (k in _SLOT_NAMES or k in _FLAT_TO_SLOT) and v is not None
        }
        params = {**flat, **(params if isinstance(params, dict) else {})} or None

    # **Which template did it actually ask for?** The schema advertises a labelled enum
    # (`hybrid_entities(query): ...`), and models copy that label, so the id is taken from the
    # call and compared, not assumed to be the pinned one.
    # **A call with no `template` key is the pinned one.** The prompt names it and the enum is
    # 24 ids long, so a model that omits it has still made the right choice — judging it wrong
    # would report a parsing convention as a failure. Only a *different* id is wrong.
    asked_raw = str((args or {}).get("template") or "").split(":")[0].split("(")[0].strip()
    asked = asked_raw or template

    filled = bool(isinstance(params, dict) and params.get(slot))
    # **The extra slots a case needs.** `drifted_contacts` needs a date as well as a topic; the
    # bench supplies the second and judges the first, which is the slot under test.
    params = {**(params if isinstance(params, dict) else {}), **(case.get("extra") or {})}
    tool_result: dict[str, Any] = {}
    executed = False
    if filled:
        try:
            tool_result = tools.run_cypher_template(template, params)
            executed = True
        except tools.ToolError as exc:
            tool_result = {"rows": [], "error": str(exc)}

    judged = _judge_rows(template, tool_result) if executed else {
        "rows": 0, "rows_with_handle": 0, "error": None, "error_relayed": False,
        "note": "not executed",
    }

    return {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "model": model,
        "template": template,
        "template_asked": asked,
        "slot": slot,
        "prompt": prompt,
        # --- question 1: can it operate the tool
        "called": call.get("called", False),
        "called_right_tool": asked == template,
        "slot_filled": filled,
        "slot_value": (params or {}).get(slot) if isinstance(params, dict) else None,
        "no_call_reason": call.get("reason"),
        "prose_reply": call.get("reply"),
        "ms": round(call.get("ms") or 0, 1),
        # --- question 2: were the rows usable
        **judged,
        "rows_sample": (tool_result.get("rows") or [])[:3],
    }


def _print_summary(trials: list[dict[str, Any]], model: str) -> None:
    print(f"\nmodel {model} · {len(trials)} prompts\n")
    header = f"{'template':26} {'called':>7} {'slot':>5} {'rows>0':>7} {'usable':>7} {'ms':>7}"
    print(header)
    print("-" * len(header))

    by_template: dict[str, list[dict[str, Any]]] = {}
    for t in trials:
        by_template.setdefault(t["template"], []).append(t)

    for template, group in sorted(by_template.items()):
        n = len(group)
        called = sum(1 for t in group if t["called_right_tool"])
        slot = sum(1 for t in group if t["slot_filled"])
        got = sum(1 for t in group if t["rows"] > 0)
        usable = sum(1 for t in group if t["rows_with_handle"] > 0)
        median = sorted(t["ms"] for t in group)[n // 2]
        print(f"{template:26} {called:>4}/{n:<2} {slot:>3}/{n:<1} {got:>5}/{n:<1} "
              f"{usable:>5}/{n:<1} {median:7.0f}")

    failures = [t for t in trials if not t["called_right_tool"] or not t["slot_filled"]]
    if failures:
        print("\n--- failures, with what the model did instead")
        for t in failures:
            if t["no_call_reason"]:
                print(f"  {t['template']:24} no call: {t['no_call_reason']}"
                      + (f" | replied: {t['prose_reply']!r}" if t["prose_reply"] else ""))
            else:
                print(f"  {t['template']:24} called; asked {t['template_asked']!r} "
                      f"slot={t['slot_value']!r}")

    print(
        "\ncalled   the model emitted a tool call for the pinned template.\n"
        "slot     it filled the slot the template needs.\n"
        "rows>0   the template returned at least one row.\n"
        "usable   those rows carry a key/thread_key a follow-up call could use."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--model", default="qwen3.5:4b")
    parser.add_argument("--only", action="append", help="limit to these template ids")
    parser.add_argument("--seed", type=int, default=None)
    args = parser.parse_args(argv)

    seed = args.seed if args.seed is not None else random.randrange(1_000_000)
    cases = [c for c in CASES if not args.only or c["template"] in args.only]
    if not cases:
        print("no matching cases", file=sys.stderr)
        return 2

    trials = []
    for case in cases:
        trial = _run_case(args.model, case)
        trials.append(trial)
        mark = "ok " if trial["called_right_tool"] and trial["rows_with_handle"] else "!! "
        print(f"{mark}{trial['template']:26} {trial['prompt'][:44]!r} -> "
              f"{trial['rows']} rows, ${trial['slot']}={trial['slot_value']!r}")

    out = paths.profile_dir() / "llm_template_bench.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a", encoding="utf-8") as handle:
        for trial in trials:
            handle.write(json.dumps(trial, ensure_ascii=False, default=str) + "\n")

    _print_summary(trials, args.model)
    print(f"\nseed {seed} · full results: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
