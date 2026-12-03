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
    python -m tools.llm_template_bench --choose     # score the CHOICE, not a pinned slot

**Pinned, not `-auto-`.** Pinning the template measures whether a small model can *fill a
slot it is given* — that is what a blank `--choose`-less run does. Choosing between the four
chat tools *and* the 20 template ids is the harder question, and it is what `--choose`
measures: the same prompts, all four chat tools offered, scored against a hand label.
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
#
# **`expect` is the choice-level label, used by `--choose` only.** Pinned mode ignores it: the
# template is dictated there, so a wrong `expect` would be a wrong test. In `--choose` the
# model is offered all four chat tools and `expect` says which should have won — a
# hand-labelled answer, because "which template fits" is a judgement and the point of the
# run is to find where a 4B's judgement differs from ours. `expect_template` is the id when
# the answer is a template; `None` means "one of the non-template tools fits better".
#
# **The first run of `--choose` corrected two labels.** Both non-template cases were set to
# `search_fulltext` / `kb`; the model answered `entity_mentions` for "every message
# mentioning Boberry", which is what that template is *for*, and `search_body` ("messages
# containing exact words") fits the phrasing better still. A label that disagrees with the
# enum is a benchmark error, not a model error — read the enum before calling a miss a miss.
CASES: tuple[dict[str, Any], ...] = (
    {
        "template": "hybrid_entities",
        "slot": "query",
        "prompt": "what sort of things do I talk about buying or drinking?",
        "expect_tool": "run_cypher_template", "expect_template": "hybrid_entities",
    },
    {
        "template": "hybrid_entities",
        "slot": "query",
        "prompt": "any companies or brands that keep coming up in my messages?",
        "expect_tool": "run_cypher_template", "expect_template": "hybrid_entities",
    },
    {
        "template": "hybrid_with_subject",
        "slot": "query",
        "prompt": "anything about getting my car fixed?",
        "expect_tool": "run_cypher_template", "expect_template": "hybrid_with_subject",
    },
    {
        "template": "hybrid_with_subject",
        "slot": "query",
        "prompt": "did I ever mention an invoice that needed chasing?",
        "expect_tool": "run_cypher_template", "expect_template": "hybrid_with_subject",
    },
    {
        "template": "merged_nodes_near_entity",
        "slot": "name",
        "prompt": "which merged nodes show up near Coke?",
        "expect_tool": "run_cypher_template", "expect_template": "merged_nodes_near_entity",
    },
    {
        "template": "hybrid_messages",
        "slot": "query",
        "prompt": "find messages about vehicles and servicing",
        "expect_tool": "run_cypher_template", "expect_template": "hybrid_messages",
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
        "expect_tool": "run_cypher_template", "expect_template": "drifted_contacts",
    },
    # **The three non-template answers, and why they exist.** A bench that only asks template
    # questions cannot catch the opposite failure: a model that answers *everything* with
    # `hybrid_entities`, which looks like a perfect score on template prompts alone.
    {
        "template": "hybrid_with_subject",
        "slot": "query",
        "prompt": "what does this app actually do?",
        "expect_tool": "kb", "expect_template": None,
    },
    {
        "template": "hybrid_messages",
        "slot": "query",
        "prompt": "show me every message mentioning Boberry",
        "expect_tool": "run_cypher_template", "expect_template": "search_body",
    },

    # **Written the way a person types: lowercase, no punctuation, no enum vocabulary.** The
    # tidy sentences above leak the enum's own words ("mention", "messages about") — a real
    # user says "whos gone quiet on me" and expects it to work.
    {
        "template": "drifted_contacts", "slot": "query",
        "prompt": "whos gone quiet on me",
        "extra": {"since": "2026-06-01"},
        "expect_tool": "run_cypher_template", "expect_template": "drifted_contacts",
    },
    {
        "template": "hybrid_with_subject", "slot": "query",
        "prompt": "any chance i owe anyone money",
        "expect_tool": "run_cypher_template", "expect_template": "hybrid_with_subject",
    },

    # **One question with no template answer at all.** Catches a model that answers every
    # prompt with a template; the honest reply here is `kb`.
    {
        "template": "", "slot": "",
        "prompt": "is my data sent anywhere?",
        "expect_tool": "kb", "expect_template": None,
    },
)


# **The wide set — opt-in with `--wide`, not run by default.** These cover the remaining 15
# template ids and four messy prompts. Worth running after a description change, per
# template (`--only find_person`), but not on every pass: two dozen calls at any speed is a
# person waiting, and the nine above already caught the only failure this bench has found.
#
# **Every remaining template gets a case, so a template no model can reach is visible.** The
# narrow set covered 5 of 20 ids; one absent from the denominator cannot fail. One case each
# cannot tell "picks it 50% of the time" from "never", but it does prove the id is reachable
# from English, which is the question.
WIDE_CASES: tuple[dict[str, Any], ...] = (
    {
        "template": "find_person", "slot": "person",
        "prompt": "everything I've got with Jacqueline Pace",
        "expect_tool": "run_cypher_template", "expect_template": "find_person",
    },
    {
        "template": "find_entity", "slot": "entity",
        "prompt": "what do my messages say about Deutsche Bank?",
        "expect_tool": "run_cypher_template", "expect_template": "find_entity",
    },
    {
        "template": "threads_with_person", "slot": "person",
        "prompt": "which chats did I have with Milton?",
        "expect_tool": "run_cypher_template", "expect_template": "threads_with_person",
    },
    {
        "template": "messages_with_person", "slot": "person",
        "prompt": "recent messages from Miguel Mitchell",
        "expect_tool": "run_cypher_template", "expect_template": "messages_with_person",
    },
    {
        "template": "messages_between", "slot": "person",
        "prompt": "what did I say to Mary Olver last summer?",
        "expect_tool": "run_cypher_template", "expect_template": "messages_between",
    },
    {
        "template": "thread_detail", "slot": "thread",
        "prompt": "open up that conversation about the n8n hackathon",
        "expect_tool": "run_cypher_template", "expect_template": "thread_detail",
    },
    {
        "template": "thread_entities", "slot": "thread",
        "prompt": "what subjects came up in the hackathon thread?",
        "expect_tool": "run_cypher_template", "expect_template": "thread_entities",
    },
    {
        "template": "person_entities", "slot": "person",
        "prompt": "what does Milton actually talk to me about?",
        "expect_tool": "run_cypher_template", "expect_template": "person_entities",
    },
    {
        "template": "unanswered_threads", "slot": "",
        "prompt": "who's waiting on a reply from me?",
        "expect_tool": "run_cypher_template", "expect_template": "unanswered_threads",
    },
    {
        "template": "entity_mentions", "slot": "entity",
        "prompt": "every time Coke comes up",
        "expect_tool": "run_cypher_template", "expect_template": "entity_mentions",
    },
    {
        "template": "entities_alongside", "slot": "entity",
        "prompt": "what else gets mentioned whenever Coke does?",
        "expect_tool": "run_cypher_template", "expect_template": "entities_alongside",
    },
    {
        "template": "bridge_entities", "slot": "platform_a",
        "prompt": "which people or companies do I have on both Telegram and WhatsApp?",
        "expect_tool": "run_cypher_template", "expect_template": "bridge_entities",
    },
    {
        "template": "merged_correspondents", "slot": "person",
        "prompt": "who do I reach on more than one platform?",
        "expect_tool": "run_cypher_template", "expect_template": "merged_correspondents",
    },
    {
        "template": "attachment_threads", "slot": "",
        "prompt": "any conversations where someone sent me a file?",
        "expect_tool": "run_cypher_template", "expect_template": "attachment_threads",
    },

    # ---------------------------------------------- prompts written the way people type
    # **Lowercase, unpunctuated, ungrammatical.** The narrow set is all tidy sentences with a
    # capital and a question mark, which no real user types into a chat box. These are the
    # shape a person actually sends — and the enum's own vocabulary is deliberately absent
    # from them, so a model matching on words rather than meaning fails here.
    {
        "template": "drifted_contacts", "slot": "query",
        "prompt": "who did i talk to bout money n stopped",
        "extra": {"since": "2026-06-01"},
        "expect_tool": "run_cypher_template", "expect_template": "drifted_contacts",
    },
    {
        "template": "hybrid_with_subject", "slot": "query",
        "prompt": "any chance i owe anyone money",
        "expect_tool": "run_cypher_template", "expect_template": "hybrid_with_subject",
    },
    {
        "template": "drifted_contacts", "slot": "query",
        "prompt": "whos gone quiet on me",
        "extra": {"since": "2026-06-01"},
        "expect_tool": "run_cypher_template", "expect_template": "drifted_contacts",
    },
    {
        "template": "hybrid_messages", "slot": "query",
        "prompt": "stuff about my car",
        "expect_tool": "run_cypher_template", "expect_template": "hybrid_messages",
    },

    # ------------------------------------------ questions NO template answers, on purpose
    # **A model that always picks a template scores well on template prompts.** These ask
    # for something one template cannot do, so `kb` is the honest answer. Labelling them
    # `None` makes "picks a template anyway" a miss.
    {
        "template": "", "slot": "",
        "prompt": "how many people do I know in total?",
        "expect_tool": "kb", "expect_template": None,
    },
    {
        "template": "", "slot": "",
        "prompt": "is my data sent anywhere?",
        "expect_tool": "kb", "expect_template": None,
    },
    {
        "template": "", "slot": "",
        "prompt": "export everything to a spreadsheet for me",
        "expect_tool": "kb", "expect_template": None,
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

    from relate_comms import models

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
                  #
                  # **The rest of `models.OPTIONS` and `models.KEEP_ALIVE` matter for speed.**
                  # Sending `temperature` alone made each call ~37 s (no `num_thread`, no
                  # `num_predict`, and the model unloading between calls); the app sends all
                  # of it, so a bench that does not is not measuring the app.
                  "think": models.THINK, "keep_alive": models.KEEP_ALIVE,
                  "options": models.OPTIONS},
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


def _chat_schemas() -> list[dict[str, Any]]:
    """The four tool schemas the chat offers under `-auto-`, in Ollama's shape.

    **Imported from the router, not restated.** If `_CHAT_TOOLS` changes, this bench must
    change with it — a copy drifts and starts measuring a surface the app no longer has.
    """
    from app.routers.chat import _CHAT_TOOLS, _ollama_tool

    return [_ollama_tool(name) for name in _CHAT_TOOLS]


def _choose(model: str, prompt: str) -> dict[str, Any]:
    """Offer all four chat tools; record which was called and with what.

    **No pin, no hint about templates.** The system prompt is a short, honest version of
    what `SYSTEM_PROMPT` tells a real turn ("you have tools, use one"), not the 1,900-char
    production prompt: this measures *selection given the schemas*, and the production
    prompt's routing summary would do part of the choosing for it. That is a deliberate
    narrowing — it can only make the model look worse, so a pass here is a real pass.

    **The options and `keep_alive` come from `models`, the same module the chat uses.**
    Measured 2026-12-02: with only `temperature: 0` each call took ~37 s, because the
    model had no `num_thread`, no `num_predict`, and unloaded between calls; a 30-prompt
    run took 18 minutes and was switched off. The app sends `OPTIONS` + `KEEP_ALIVE`, so a
    bench that omits them does not measure the app — it measures a cold model reloading.

    **A turn that produces no tool call is the slow one, by an order of magnitude.** Measured
    on this box: a tool call is 54 generated tokens (~8-20 s), while a prose answer is ~835
    tokens (~103 s). So the *duration* of a trial is itself a signal — a 90-second trial is
    a model that explained instead of searching, and the average run time rises exactly when
    the model fails. Do not read a slow run as a bench problem before checking for this.
    """
    import httpx

    from relate_comms import models

    messages = [
        {"role": "system", "content": (
            "You answer questions about the user's own messages and about this app. "
            "You have tools — call one before answering. Never answer from memory and "
            "never claim you lack access."
        )},
        {"role": "user", "content": prompt},
    ]
    started = time.perf_counter()
    try:
        response = httpx.post(
            f"{OLLAMA}/api/chat",
            json={"model": model, "messages": messages, "tools": _chat_schemas(),
                  "stream": False, "think": models.THINK,
                  "keep_alive": models.KEEP_ALIVE, "options": models.OPTIONS},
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
        return {"called": False, "reason": "answered in prose, no tool call",
                "reply": (message.get("content") or "")[:200], "ms": ms}

    fn = calls[0].get("function") or {}
    args = fn.get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {}
    args = args if isinstance(args, dict) else {}

    # The template id, from either the flat or the labelled-enum form. `None` for any
    # tool that is not `run_cypher_template`, so the trial records a *tool* choice.
    raw = str(args.get("template") or "").split(":")[0].split("(")[0].strip()
    return {
        "called": True, "name": fn.get("name"), "args": args,
        "template": raw or None, "ms": ms,
    }


def _choose_trial(model: str, case: dict[str, Any]) -> dict[str, Any]:
    """One unpinned turn, scored against the hand label."""
    call = _choose(model, case["prompt"])
    want_tool = case["expect_tool"]
    want_tpl = case["expect_template"]
    got_tool = call.get("name")
    got_tpl = call.get("template")

    chose_right_tool = got_tool == want_tool
    # A template answer is only right if the *id* is right too; `None` on either side of
    # a non-template tool means the id is not part of the question.
    chose_right_template = (
        True if want_tpl is None and got_tool != "run_cypher_template"
        else got_tpl == want_tpl
    )
    return {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "model": model,
        "mode": "choose",
        "prompt": case["prompt"],
        "expected_tool": want_tool,
        "expected_template": want_tpl,
        "called": call.get("called", False),
        "got_tool": got_tool,
        "got_template": got_tpl,
        "args": call.get("args"),
        "chose_right_tool": chose_right_tool,
        "chose_right_template": chose_right_template,
        "no_call_reason": call.get("reason"),
        "prose_reply": call.get("reply"),
        "ms": round(call.get("ms") or 0, 1),
    }


def _print_choice_summary(trials: list[dict[str, Any]], model: str) -> None:
    n = len(trials)
    tool_ok = sum(1 for t in trials if t["chose_right_tool"])
    tpl_ok = sum(1 for t in trials if t["chose_right_template"])
    no_call = sum(1 for t in trials if not t["called"])
    print(f"\nmodel {model} · {n} prompts · UNPINNED (all four chat tools)\n")
    print(f"  right tool      {tool_ok}/{n}   ({tool_ok / n:.0%})")
    print(f"  right template  {tpl_ok}/{n}   ({tpl_ok / n:.0%})")
    print(f"  no tool call    {no_call}/{n}")

    # **Split the scoreboard by what the answer should have been.** One overall number hides
    # the difference between "it never picks a template" and "it never picks `kb`" — the two
    # have different fixes, and the first pass of this bench could not tell them apart.
    templated = [t for t in trials if t["expected_template"]]
    plain = [t for t in trials if not t["expected_template"]]
    if templated:
        ok = sum(1 for t in templated if t["chose_right_tool"] and t["chose_right_template"])
        print(f"\n    template wanted   {ok}/{len(templated)}")
    if plain:
        ok = sum(1 for t in plain if t["chose_right_tool"])
        print(f"    no template fits  {ok}/{len(plain)}   (kb / plain search — catches 'always template')")

    misses = [t for t in trials if not (t["chose_right_tool"] and t["chose_right_template"])]
    if misses:
        print("\n--- misses")
        for t in misses:
            want = t["expected_template"] or t["expected_tool"]
            got = t["got_template"] or t["got_tool"] or "(no call)"
            print(f"  {t['prompt'][:52]!r}\n    want {want}  got {got}")

    print(
        "\nright tool       the tool the label says fits was the one called.\n"
        "right template   for a template answer, the id was the labelled one.\n"
        "Two non-template prompts are included so an 'always hybrid_entities' model\n"
        "scores below 100%."
    )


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
    parser.add_argument(
        "--choose", action="store_true",
        help="offer all four chat tools and score the CHOICE, not a pinned slot",
    )
    parser.add_argument(
        "--wide", action="store_true",
        help="with --choose, run all 30 cases instead of the fast 12 (slow: ~30 calls)",
    )
    args = parser.parse_args(argv)

    seed = args.seed if args.seed is not None else random.randrange(1_000_000)
    pool = CASES + (WIDE_CASES if args.wide else ())
    cases = [
        c for c in pool
        if not args.only or c["template"] in args.only or c["expect_template"] in args.only
    ]
    if not cases:
        print("no matching cases", file=sys.stderr)
        return 2

    if args.choose:
        trials = []
        for case in cases:
            # **Print before the call.** A 20-minute silent run is indistinguishable from a
            # hang; the fix is not the timeout, it is that a person can see it moving.
            label = case.get("expect_template") or case.get("expect_tool")
            print(f"  ... {case['prompt'][:52]!r} -> {label}", flush=True)
            trial = _choose_trial(args.model, case)
            trials.append(trial)
            mark = "ok " if (trial["chose_right_tool"] and trial["chose_right_template"]) else "!! "
            got = trial["got_template"] or trial["got_tool"] or "(no call)"
            print(f"  {mark}{trial['ms']:>7.0f} ms  got {got}", flush=True)
        out = paths.profile_dir() / "llm_choice_bench.jsonl"
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("a", encoding="utf-8") as handle:
            for trial in trials:
                handle.write(json.dumps(trial, ensure_ascii=False, default=str) + "\n")
        _print_choice_summary(trials, args.model)
        print(f"\nfull results: {out}")
        return 0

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
