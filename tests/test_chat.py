"""The chat surface — the parts that do not need Ollama.

`app/routers/chat.py` had no tests at all, which is how the empty-reply bug survived:
`_strip_thinking` correctly returns `""` for a reply that is nothing but a thinking
block, and `chat()` returned that as a successful answer. The UI then appended an
assistant turn with no content — a blank bubble, no error, indistinguishable from the
app being broken.

Nothing here talks to Ollama. `_run_turn` is stubbed, because the bug is in what
`chat()` does with its return value, not in how the value was produced.
"""
from __future__ import annotations

import pytest

from app.routers import chat as chat_module
from relate_comms import kb as kb_module
from relate_comms import tools


@pytest.fixture(autouse=True)
def _no_real_trace(tmp_path, monkeypatch):
    """**Never write the real chat trace from a test.**

    `chat()` records every turn to `store/profile/chat.activity.jsonl`. Without this the
    suite fills the user's own trace with `stub:model` rows, which is both a privacy
    leak into their log and a lie about what the app did.
    """
    from relate_comms import paths

    monkeypatch.setattr(paths, "profile_dir", lambda: tmp_path)


def _request(message: str = "hello") -> chat_module.ChatRequest:
    return chat_module.ChatRequest(message=message)


def test_an_empty_reply_is_an_error_not_a_blank_bubble(monkeypatch):
    """The bug: a thinking-only reply strips to `""` and was returned as success."""
    monkeypatch.setattr(chat_module, "_run_turn", lambda *a, **kw: "")
    monkeypatch.setattr(chat_module.models, "pick", lambda *a, **kw: "stub:model")

    with pytest.raises(tools.ToolError) as caught:
        chat_module.chat(_request())

    # The message has to be actionable — "no answer" alone leaves the user stuck.
    assert "no answer" in str(caught.value)
    assert "pin a tool" in str(caught.value)


def test_a_whitespace_only_reply_is_also_empty(monkeypatch):
    """`_strip_thinking` strips, but a model can still emit bare newlines."""
    monkeypatch.setattr(chat_module, "_run_turn", lambda *a, **kw: "  \n\t ")
    monkeypatch.setattr(chat_module.models, "pick", lambda *a, **kw: "stub:model")

    with pytest.raises(tools.ToolError):
        chat_module.chat(_request())


def test_a_real_reply_passes_through_unchanged(monkeypatch):
    """The guard must not touch a normal answer, including its tool trace."""
    trace = [{"name": "kb", "args": {}, "result": {"stats": {"messages": 3}}}]
    monkeypatch.setattr(
        chat_module, "_run_turn", lambda *a, **kw: "You have 3 messages."
    )
    monkeypatch.setattr(chat_module.models, "pick", lambda *a, **kw: "stub:model")

    result = chat_module.chat(_request())

    assert result["reply"] == "You have 3 messages."
    assert result["model"] == "stub:model"
    assert result["tool_calls"] == []


def test_the_guard_covers_the_pinned_path(monkeypatch):
    """The guard is in `chat()`, so a pinned turn that returns nothing also errors.

    This is the reason it is not inside `_run_turn`: that function has two return
    points (pinned and normal) and a guard on one of them is a guard on neither.
    """
    monkeypatch.setattr(chat_module, "_run_turn", lambda *a, **kw: "")
    monkeypatch.setattr(chat_module.models, "pick", lambda *a, **kw: "stub:model")

    with pytest.raises(tools.ToolError):
        chat_module.chat(_request("anything").model_copy(update={"tool": "kb"}))


# ------------------------------------------------------- the pinned tool list


def _capture_allowed(monkeypatch) -> dict:
    """Record the `allowed` list `_run_turn` is handed, and the messages it sees."""
    seen: dict = {}

    def fake_run_turn(model, messages, allowed, trace, timings=None):
        seen["allowed"] = list(allowed)
        seen["messages"] = list(messages)
        return "ok"

    monkeypatch.setattr(chat_module, "_run_turn", fake_run_turn)
    monkeypatch.setattr(chat_module.models, "pick", lambda *a, **kw: "stub:model")
    return seen


def test_a_pin_narrows_the_tool_list_to_one(monkeypatch):
    """The pin is a one-item allowlist, not a separate code path."""
    seen = _capture_allowed(monkeypatch)

    chat_module.chat(_request("messages about the invoice").model_copy(
        update={"tool": "run_query"}))

    assert seen["allowed"] == ["run_query"]


def test_auto_leaves_every_tool_available(monkeypatch):
    """`auto` and `None` must both mean "the model chooses"."""
    for value in ("auto", None):
        seen = _capture_allowed(monkeypatch)
        chat_module.chat(_request().model_copy(update={"tool": value}))
        assert seen["allowed"] == list(chat_module._CHAT_TOOLS)


def test_a_pin_the_chat_does_not_offer_is_refused(monkeypatch):
    """A UI that sends a stale or invented name gets a clear error, not a silent call."""
    _capture_allowed(monkeypatch)

    with pytest.raises(tools.ToolError) as caught:
        chat_module.chat(_request().model_copy(update={"tool": "thread_arc"}))

    assert "not available" in str(caught.value)


def test_a_pinned_turn_tells_the_model_which_tool_to_use(monkeypatch):
    """A weak model offered one tool may still answer in prose unless told."""
    seen = _capture_allowed(monkeypatch)

    chat_module.chat(_request("who did I talk to in March").model_copy(
        update={"tool": "search_fulltext"}))

    last = seen["messages"][-1]
    assert last["role"] == "system"
    assert "search_fulltext" in last["content"]
    assert "Call it now" in last["content"]
    # Measured: qwen3:1.7b wrote the Cypher into the reply instead of calling the tool.
    assert "Do not print the arguments" in last["content"]


def test_a_query_printed_instead_of_called_is_an_error(monkeypatch):
    """qwen3:1.7b with a structural tool pinned made zero calls and printed the query.

    The user reads a query they cannot run, no rows reach the Viewer, and the trace says
    the turn succeeded. That is a failure, not an answer. The guard is about *printing*
    rather than calling, so it matters for any tool — not only Cypher.
    """
    monkeypatch.setattr(
        chat_module, "_run_turn",
        lambda *a, **kw: "MATCH (c:Correspondent) RETURN c LIMIT 10",
    )
    monkeypatch.setattr(chat_module.models, "pick", lambda *a, **kw: "stub:model")

    with pytest.raises(tools.ToolError) as caught:
        chat_module.chat(_request("who did Bernard connect with").model_copy(
            update={"tool": "run_query"}))

    assert "wrote a query instead of running it" in str(caught.value)


def test_a_reply_that_quotes_its_own_query_is_fine(monkeypatch):
    """The guard only fires when nothing was called.

    A model that ran the query and then showed it in the explanation is answering, not
    dodging — and that is the transparency the trace exists for.
    """
    def fake_run_turn(model, messages, allowed, trace, timings=None):
        trace.append({"name": "run_cypher", "args": {"query": "MATCH (n) RETURN n"},
                      "result": {"rows": []}, "ms": 1.0, "ok": True})
        return "I ran MATCH (n) RETURN n and it returned nothing."

    monkeypatch.setattr(chat_module, "_run_turn", fake_run_turn)
    monkeypatch.setattr(chat_module.models, "pick", lambda *a, **kw: "stub:model")

    result = chat_module.chat(_request("anything"))

    assert "returned nothing" in result["reply"]
    assert len(result["tool_calls"]) == 1


def test_an_unpinned_turn_adds_no_extra_instruction(monkeypatch):
    """The pin hint must not leak into the normal path.

    The last message is no longer the user turn: an unpinned turn still appends the
    `SHOW:` instruction when the model is capable of using it. What must not appear is
    the **pin** hint.
    """
    seen = _capture_allowed(monkeypatch)

    chat_module.chat(_request())

    joined = " ".join(m["content"] for m in seen["messages"])
    assert "The user has chosen" not in joined
    assert "Do not print the query" not in joined


def test_the_chat_offers_run_query_and_not_run_cypher():
    """**The swap, 2026-11-30.** Measured: a general 8B wrote Cypher four times and invented
    a label, an edge or a property every time — each returning zero rows and raising nothing,
    so the model reported missing data over facts that existed. `run_query` picks a
    pre-written query instead, which makes those mistakes impossible.

    `run_cypher` stays in the registry and on MCP; it is simply not offered to a model that
    demonstrably cannot use it.
    """
    assert set(chat_module._CHAT_TOOLS) == {
        "kb", "search_fulltext", "search_vector", "run_query",
    }
    assert "run_cypher" not in chat_module._CHAT_TOOLS
    # Still available to every other surface.
    assert "run_cypher" in tools.REGISTRY
    assert "thread_arc" not in chat_module._CHAT_TOOLS
    assert "message_view" not in chat_module._CHAT_TOOLS


def test_the_prompt_does_not_mention_a_tool_the_chat_cannot_call():
    """The prompt and the tool list must agree, or the model asks for a 404."""
    for absent in ("thread_arc", "message_view", "graph_slice", "types_present"):
        assert absent not in chat_module.SYSTEM_PROMPT


# ------------------------------------------------------------------ the KB wiring


def test_every_chat_tool_is_registered():
    """A name in `_CHAT_TOOLS` that is not in the registry is a 404 at call time."""
    for name in chat_module._CHAT_TOOLS:
        assert name in tools.REGISTRY, f"{name} is offered but not registered"


def test_the_prompt_lists_every_kb_topic():
    """The model names the section on its first call, so the ids must be in the prompt."""
    for entry in kb_module.index():
        assert entry["id"] in chat_module.SYSTEM_PROMPT


def test_the_prompt_topic_list_is_generated_not_typed():
    """Adding a section to `kb.py` must reach the prompt without a second edit."""
    assert chat_module._KB_TOPICS == ", ".join(e["id"] for e in kb_module.index())


def test_the_prompt_stays_small():
    """A weak local model has ~8k context and a thinking chain; the prompt is routing.

    2,300 is the ceiling for the base prompt. It was 1,900 until the schema corrections
    (`:Person` does not exist; entities carry `display_name`), and the `shown` paragraph
    is gated *outside* it. The prompt is not the budget problem — the answer pass is, at
    ~5,600 chars before the tool result. See `MAX_TOOL_CHARS`.
    """
    assert len(chat_module.SYSTEM_PROMPT) < 2300


def test_the_prompt_explains_the_two_pass_round_trip():
    """**The model must know there is a second pass and no third.** Without this a model
    plans two tool calls it will never get to make, or re-calls to "check" — burning the
    one round it has. The code enforces one round; only the prompt can explain it.
    """
    prompt = chat_module.SYSTEM_PROMPT
    assert "HOW A TURN WORKS" in prompt
    assert "One round of tool calls" in prompt
    assert "second pass" in prompt


def test_the_prompt_says_the_pane_shows_the_rows():
    """Measured: the model re-listed every hit in prose, duplicating what the Viewer
    already showed and spending tokens on the answer pass."""
    assert "do not repeat rows in your reply" in chat_module.SYSTEM_PROMPT.lower()


def test_the_prompt_says_to_ask_when_the_subject_is_unclear():
    """The app-vs-data ambiguity is the one case the model must not guess at."""
    assert "ask one short question" in chat_module.SYSTEM_PROMPT


def test_the_prompt_no_longer_teaches_cypher():
    """**The schema block was 600 chars of guidance the model did not follow.** With
    `run_query` the model never writes Cypher, so telling it the labels and edges is dead
    weight in the one place where chars are scarce. It also removes a temptation: a model
    that knows the schema will try to use it."""
    prompt = chat_module.SYSTEM_PROMPT
    assert "run_cypher" not in prompt
    assert "MATCH (" not in prompt
    # What replaced it: the template contract.
    assert "RUN_QUERY" in prompt
    assert "You do not write Cypher".lower() in prompt.lower()


def test_the_prompt_says_a_template_miss_is_a_refusal_not_a_guess():
    """**The load-bearing instruction for templates.** With free Cypher a near-miss looked
    obviously wrong; with a template it returns plausible rows about the wrong thing, which
    is worse than saying nothing."""
    prompt = " ".join(chat_module.SYSTEM_PROMPT.lower().split())
    assert "do not approximate" in prompt
    assert "0 rows is a finding" in prompt


# ------------------------------------------- the schema claims must be true of the store


def test_the_prompt_does_not_claim_a_person_label():
    """`MATCH (b:Person {name: ...})-[:CONNECTED_TO*]` burned two turns: neither exists. With
    `run_query` the model cannot reach those names at all, which is a stronger guarantee than
    a prompt that tells it not to."""
    prompt = chat_module.SYSTEM_PROMPT
    assert "CONNECTED_TO" not in prompt
    assert ":Person" not in prompt


def test_the_prompt_says_names_are_partial_and_case_insensitive():
    """Three turns wrote `{name: 'Zoom'}` against a `:Product` storing `display_name`.
    Templates lift `CONTAINS` + `lower()` into the slot, so what the model needs to know is
    how to fill a slot, not how the store names properties."""
    prompt = chat_module.SYSTEM_PROMPT.lower()
    assert "partial" in prompt
    assert "case-insensitive" in prompt


def test_the_prompt_prefers_fulltext_for_an_exact_word():
    """`Boberry` is a literal in two email bodies and fulltext ranks it first; vector
    buried it at rank 4 behind `BOVRIL`. The old prompt said "search_vector first",
    which is the wrong default for a name the user typed out."""
    assert "search_fulltext first" in chat_module.SYSTEM_PROMPT


def test_the_prompt_honours_a_capability_gate_on_cypher():
    """`run_cypher` is out of the chat entirely, so no prompt text is needed to police it."""
    assert "run_cypher" not in chat_module._CHAT_TOOLS
    assert "run_cypher" not in chat_module.SYSTEM_PROMPT


# --------------------------------------------------- which model may write Cypher


def test_a_sub_8b_model_is_marked_cypher_incapable():
    """**Measured cost, 2026-11-30.** `qwen3.5:4b` and smaller produced four differently
    wrong Cypher turns in a row (non-existent label, non-existent property, unparseable
    syntax, then giving up), each returning zero rows and no error. The UI warns on the
    pin rather than letting the user discover it from a wrong answer.
    """
    from relate_comms import models as models_module

    assert "qwen3.5:4b" not in models_module.CYPHER_MODELS
    assert models_module.cypher_capable("qwen3.5:4b") is False


def test_the_8b_models_are_cypher_capable():
    from relate_comms import models as models_module

    assert models_module.cypher_capable("lfm2.5:8b") is True
    assert models_module.cypher_capable("qwen3:8b") is True


def test_an_unknown_model_is_trusted_not_refused():
    """A dev who pulled their own text-to-cypher model must not be blocked by a list
    they were never in. The list warns; the server never gates on it."""
    from relate_comms import models as models_module

    assert models_module.cypher_capable("ed-neo4j/t2c-gemma3-4b-it-q8_0-35k") is True
    assert models_module.cypher_capable(None) is True


def test_health_sends_the_cypher_model_list_to_the_ui(monkeypatch):
    """The greyed option is driven by `/api/chat/health`, so the rule lives in one place."""
    from relate_comms import models as models_module

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"models": [{"name": n} for n in models_module.MODELS]}

    monkeypatch.setattr(chat_module.httpx, "get", lambda *a, **kw: _Resp())

    assert chat_module.health()["cypher_models"] == list(models_module.CYPHER_MODELS)


def test_health_reports_the_new_default_set(monkeypatch):
    """`qwen3:1.7b` was removed for failing every tool turn it attempted."""
    from relate_comms import models as models_module

    assert "qwen3:1.7b" not in models_module.MODELS
    assert "qwen3:8b" in models_module.MODELS


# ------------------------------------------------- the `shown` field (one node)


# ------------------------------------------------- the `shown` field (one node)


def test_the_answer_pass_fits_the_context_window():
    """**The arithmetic that was silently broken until 2026-11-30.** The second pass is
    the tight one: system + show instruction + history + message + tool result. At
    `MAX_TOOL_CHARS 4000` and a 3,000-char history that summed to ~8,600 against
    `num_ctx 8192`, so Ollama truncated from the front — dropping the system prompt, the
    one thing telling the model the schema, in exactly the turns with the most hits.

    The trace showed it before this test existed: `answer_chars` 7,462 -> 9,681.
    """
    from relate_comms import models as models_module

    num_ctx = models_module.OPTIONS["num_ctx"]
    history = 2000  # `theme.chat.history.maxChars`, asserted below
    message = 300  # a sentence plus the node hint; generous
    pin_hint = 200  # only on a pinned turn

    worst = (
        len(chat_module.SYSTEM_PROMPT)
        + len(chat_module.SHOW_INSTRUCTION)
        + history
        + message
        + chat_module.MAX_TOOL_CHARS
        + pin_hint
    )

    assert worst <= num_ctx, (
        f"worst-case answer pass {worst} chars exceeds num_ctx {num_ctx}; Ollama will "
        "truncate from the front and drop the system prompt"
    )


def test_the_history_budget_matches_the_arithmetic_above():
    """The JS budget and the Python cap are one number split across two runtimes."""
    import re
    from pathlib import Path

    theme = Path("app/ui/src/config/theme.js").read_text(encoding="utf-8")
    found = re.search(r"maxChars:\s*(\d+)", theme)

    assert found, "maxChars missing from theme.js"
    # 2,000 is what `test_the_answer_pass_fits_the_context_window` assumes.
    assert int(found.group(1)) == 2000


_SHOW_ROWS = [{
    "name": "search_fulltext",
    "result": {
        "query": "Hugo Shaw",
        "hits": [
            {"key": "messenger:9000004", "thread_key": "messenger:9000004",
             "type": "Thread", "title": "Hugo Shaw; 06-08-2026->", "platform": "messenger"},
            {"key": "linkedin:li_1", "thread_key": "linkedin:li_1",
             "type": "Thread", "title": "hugo shaw; 10-06-2026->", "platform": "linkedin"},
        ],
        "count": 2,
    },
}]


def test_a_wrong_tool_under_a_pin_is_not_reported_as_an_empty_reply(monkeypatch):
    """**Measured twice** (20:54, 09:40): pinned to a structural tool, the model called
    `search_vector`, the allowlist refused it, the model answered from an error string and
    produced nothing. The trace said `empty reply`, which points at the answer pass; the
    cause was the choice, and the fix is different."""
    def fake_run_turn(model, messages, allowed, trace, timings=None):
        trace.append({
            "name": "search_vector",
            "args": {"query": "Bernard Williams merged"},
            "result": {"error": "tool 'search_vector' is not available in this session"},
            "ms": 0.0,
            "ok": False,
            "refused": True,
        })
        return ""

    monkeypatch.setattr(chat_module, "_run_turn", fake_run_turn)
    monkeypatch.setattr(chat_module.models, "pick", lambda *a, **kw: "stub:model")

    with pytest.raises(tools.ToolError) as caught:
        chat_module.chat(_request("who did Bernard connect with").model_copy(
            update={"tool": "run_query"}))

    message = str(caught.value)
    assert "search_vector" in message
    assert "run_query" in message
    # The old, wrong message must not be what the user reads.
    assert "cut off mid-reasoning" not in message


def test_a_genuinely_empty_reply_still_says_so(monkeypatch):
    """The wrong-tool branch must not swallow the real empty-reply case."""
    monkeypatch.setattr(chat_module, "_run_turn", lambda *a, **kw: "")
    monkeypatch.setattr(chat_module.models, "pick", lambda *a, **kw: "stub:model")

    with pytest.raises(tools.ToolError) as caught:
        chat_module.chat(_request())

    assert "cut off mid-reasoning" in str(caught.value)


def test_a_verified_marker_opens_that_node():
    """The model names one row and the Viewer gets a node, not a list."""
    node = chat_module._shown_node("Found it.\nSHOW:messenger:9000004", _SHOW_ROWS, True)

    assert node["kind"] == "node"
    assert node["nodeType"] == "Thread"
    assert node["id"] == "messenger:9000004"
    assert node["requested_by"] == "model"


def test_a_hallucinated_key_never_reaches_the_viewer():
    """**The guard that makes the marker safe.** A key the model invented is in no tool
    result, so opening it would show a broken pane. Verification is against the results,
    not against the model's word."""
    assert chat_module._shown_node("Found it.\nSHOW:person:bob smith", _SHOW_ROWS, True) is None


def test_a_marker_from_an_uninstructed_model_is_ignored():
    """A small model is never told about `SHOW:`; a stray one is a coincidence."""
    assert chat_module._shown_node("x\nSHOW:messenger:9000004", _SHOW_ROWS, False) is None


def test_no_marker_means_list_the_rows():
    """The normal case. Two equally good threads must not pick one."""
    assert chat_module._shown_node("Found two threads.", _SHOW_ROWS, True) is None


def test_the_marker_is_stripped_from_the_reply():
    """It is an instruction to the pane, not something the user should read."""
    assert chat_module._strip_show("Found it.\nSHOW:messenger:9000004") == "Found it."


def test_the_marker_is_found_at_the_end_of_a_sentence_too():
    """**Measured on `qwen3:8b`.** Tightened to "in addition to your answer", the model
    appended the marker to the end of its sentence rather than starting a line. A
    line-anchored pattern found nothing and the pane silently fell back to a one-row
    list — the reply looked right and the Viewer was wrong."""
    reply = 'I found "Hugo Shaw; 06-08-2026->" with 6 messages. SHOW:messenger:9000004'

    node = chat_module._shown_node(reply, _SHOW_ROWS, True)

    assert node["id"] == "messenger:9000004"
    assert chat_module._strip_show(reply) == 'I found "Hugo Shaw; 06-08-2026->" with 6 messages.'


def test_a_reply_that_is_only_the_marker_is_not_a_blank_bubble():
    """**Measured on `qwen3:8b`.** Told to add the line but not told "in addition to
    your answer", it emitted the marker as the entire reply: 22 chars, a blank bubble,
    while the pane opened correctly. The reply guard in `chat()` runs on the un-stripped
    text, so it cannot catch this."""
    assert chat_module._strip_show("SHOW:messenger:9000004").strip()


def test_a_message_hit_opens_its_thread():
    """Mirrors `ResultRow`: a body hit is a message but the thread is the node."""
    rows = [{"name": "search_vector", "result": {"hits": [
        {"key": "telegram:1:99", "thread_key": "telegram:1", "platform": "telegram"},
    ]}}]

    node = chat_module._shown_node("SHOW:telegram:1:99", rows, True)

    assert node["id"] == "telegram:1"
    assert node["nodeType"] == "Thread"


def test_the_instruction_is_only_sent_to_a_capable_model(monkeypatch):
    """`qwen3.5:4b` must never see the paragraph, or the extra text is cost with no gain."""
    from relate_comms import models as models_module

    assert models_module.can_show_node("qwen3:8b") is True
    assert models_module.can_show_node("qwen3.5:4b") is False
    # A dev's own stronger model is trusted, like `cypher_capable`.
    assert models_module.can_show_node("some/stronger-model") is True


def test_the_three_outcomes_are_distinguishable_in_the_trace(monkeypatch, tmp_path):
    """A turn that opened a node and a turn that listed rows must not look identical."""
    from app import chat_trace
    from relate_comms import paths

    monkeypatch.setattr(paths, "profile_dir", lambda: tmp_path)
    chat_trace.record(
        model="m", pinned=None, prompt_chars=1, history_turns=0, tools=[],
        calls=[], decision_ms=0, answer_ms=0, total_ms=0, reply_chars=1,
        shown={"id": "telegram:1", "requested_by": "model"},
    )
    row = chat_trace.read()[0]

    assert row["shown"] == "telegram:1"
    assert row["shown_by"] == "model"
