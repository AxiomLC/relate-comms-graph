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
        update={"tool": "run_cypher"}))

    assert seen["allowed"] == ["run_cypher"]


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
    assert "arguments written from their message" in last["content"]
    # Measured: qwen3:1.7b wrote the Cypher into the reply instead of calling the tool.
    assert "Do not print the query" in last["content"]


def test_cypher_in_the_reply_with_no_tool_call_is_an_error(monkeypatch):
    """qwen3:1.7b with `run_cypher` pinned made zero calls and printed the query.

    The user reads a query they cannot run, no rows reach the Viewer, and the trace
    says the turn succeeded. That is a failure, not an answer.
    """
    monkeypatch.setattr(
        chat_module, "_run_turn",
        lambda *a, **kw: "MATCH (c:Correspondent) RETURN c LIMIT 10",
    )
    monkeypatch.setattr(chat_module.models, "pick", lambda *a, **kw: "stub:model")

    with pytest.raises(tools.ToolError) as caught:
        chat_module.chat(_request("who did Bernard connect with").model_copy(
            update={"tool": "run_cypher"}))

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
    """The pin hint must not leak into the normal path."""
    seen = _capture_allowed(monkeypatch)

    chat_module.chat(_request())

    assert seen["messages"][-1]["role"] == "user"


def test_the_chat_offers_four_self_sufficient_tools():
    """`thread_arc`/`message_view` need a key from a prior call, so they are out.

    This is a guard, not a preference: re-adding either would make the one-round
    limit a real limitation again, and the model would have to invent a key.
    """
    assert set(chat_module._CHAT_TOOLS) == {
        "kb", "search_fulltext", "search_vector", "run_cypher",
    }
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

    1,900 is the ceiling: the graph schema has to be in the prompt because the chat
    allows one tool round, so the model cannot fetch it from `kb` and then query.
    """
    assert len(chat_module.SYSTEM_PROMPT) < 1900


def test_the_prompt_says_to_ask_when_the_subject_is_unclear():
    """The app-vs-data ambiguity is the one case the model must not guess at."""
    assert "ask one short question" in chat_module.SYSTEM_PROMPT


def test_the_prompt_carries_the_graph_schema():
    """One tool round means the schema cannot be fetched from `kb` first.

    Without this the model guesses at property names and does it one query at a time.
    """
    prompt = chat_module.SYSTEM_PROMPT
    for token in (":Merged", "is_self", "platforms", "MENTIONS", "Correspondent"):
        assert token in prompt, f"{token} missing from the prompt"


def test_the_prompt_warns_against_matching_sender_name():
    """The owner appears as `You`, `Dave`, `Mark Jones`, or empty, depending on platform."""
    assert "Never match sender_name" in chat_module.SYSTEM_PROMPT
