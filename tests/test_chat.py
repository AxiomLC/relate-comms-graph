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


def _capture_allowed(monkeypatch, model: str = "stub:model") -> dict:
    """Record the `allowed` list `_run_turn` is handed, and the messages it sees."""
    seen: dict = {}

    def fake_run_turn(model, messages, allowed, trace, timings=None):
        seen["allowed"] = list(allowed)
        seen["messages"] = list(messages)
        return "ok"

    monkeypatch.setattr(chat_module, "_run_turn", fake_run_turn)
    monkeypatch.setattr(chat_module.models, "pick", lambda *a, **kw: model)
    return seen


def test_a_pin_narrows_the_tool_list_to_one(monkeypatch):
    """The pin is a one-item allowlist, not a separate code path."""
    seen = _capture_allowed(monkeypatch)

    chat_module.chat(_request("messages about the invoice").model_copy(
        update={"tool": "run_cypher_template"}))

    assert seen["allowed"] == ["run_cypher_template"]


def test_auto_leaves_every_tool_available(monkeypatch):
    """`auto` and `None` must both mean "the model chooses".

    **`run_cypher` is appended per turn, not part of the tuple** — the stub model is
    unknown to `models.MODELS`, so it is trusted and the list is the tuple plus the hatch.
    """
    for value in ("auto", None):
        seen = _capture_allowed(monkeypatch)
        chat_module.chat(_request().model_copy(update={"tool": value}))
        assert seen["allowed"] == [*chat_module._CHAT_TOOLS, "run_cypher"]


def test_a_pin_the_chat_does_not_offer_falls_back_and_says_so(monkeypatch):
    """**A stale or invented pin used to `raise` — a 400 before any model call.** The UI
    never saw a reply and stayed busy. Now the turn runs as `-auto-` and the reply is
    prefixed, so the user is told rather than punished.
    """
    seen = _capture_allowed(monkeypatch)

    result = chat_module.chat(_request().model_copy(update={"tool": "thread_arc"}))

    # Ran unpinned, i.e. the full list rather than a one-item list.
    assert len(seen["allowed"]) > 1
    assert "thread_arc" not in seen["allowed"]
    assert result["reply"].startswith("(pin `thread_arc` is not offered")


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
            update={"tool": "run_cypher_template"}))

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


def test_the_pinned_surface_offers_run_cypher_template_and_not_run_cypher():
    """**The swap, 2026-11-30.** Measured: a general 8B wrote Cypher four times and invented
    a label, an edge or a property every time — each returning zero rows and raising nothing,
    so the model reported missing data over facts that existed. `run_cypher_template` picks a
    pre-written query instead, which makes those mistakes impossible.

    **`run_cypher` is not pinnable but is not gone either.** `-auto-` appends it per turn
    for a model `models.cypher_capable` says can write it, so a dev on a stronger model
    keeps the escape hatch. The tuple is the ceiling a pin may name.
    """
    assert set(chat_module._CHAT_TOOLS) == {
        "kb", "search_fulltext", "search_vector", "run_cypher_template",
    }
    assert "run_cypher" not in chat_module._CHAT_TOOLS
    # Still available to every other surface, and to `-auto-` below the tuple.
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


def test_the_prompt_does_not_list_kb_topics():
    """**The 15 ids cost 182 chars on every turn (2026-11-30) and are gone.** They existed
    so the model could name a section on its first call; the first `kb()` returns the index
    anyway, so a model that wants a section asks for it and names it on the round it has.
    ``_KB_TOPICS`` stays defined so this test can prove the list is not creeping back.

    **Checked as the comma-joined list, not id-by-id.** Several ids are ordinary English
    words (`platforms`, `chat`) that a sentence can contain without being the topic list.
    """
    assert chat_module._KB_TOPICS not in chat_module.SYSTEM_PROMPT
    assert ", ".join(e["id"] for e in kb_module.index()) not in chat_module.SYSTEM_PROMPT


def test_the_kb_topic_list_still_tracks_kb_py():
    """If the list is ever restored, it must be generated, not typed out."""
    assert chat_module._KB_TOPICS == ", ".join(e["id"] for e in kb_module.index())


def test_the_prompt_stays_small():
    """**1,894 / 1,900 measured 2026-12-02** after the `run_query` -> `run_cypher_template`
    rename, which cost ~110 chars across four mentions and was paid for by cutting clauses, not
    by raising the ceiling. It was 1,633 / 1,700 on 2026-11-30; the ceiling was 1,300, raised twice, on
    purpose, not by drift. The `:Merged` / bag paragraph costs ~350 chars and is worth it —
    the 20:44 turn read a `platforms` list as a list of connections and answered "connected
    to two platforms" from a row that said nothing of the kind.

    This asserts a number, not a memory of one. If it fails, the question is whether the
    added guidance changes a measured behaviour — quote the turn. If it does not, cut it.
    """
    assert len(chat_module.SYSTEM_PROMPT) <= chat_module.PROMPT_BUDGET


def test_the_show_instruction_names_the_user_named_row_case():
    """**Measured 2026-12-04, the Brenda turn.** The user said "show Brenda" and the model
    refused: `SHOW_INSTRUCTION` said "omit it if several results are equally relevant",
    and five rows matched "refrigerator". But a named row is not one of several equals —
    it is the user pointing at one. The clause is asserted here because the omit rule
    must keep its guard for the genuinely-ambiguous case while this case gets through.
    """
    instruction = chat_module.SHOW_INSTRUCTION
    assert "NAMES one row" in instruction
    assert "even though other rows also matched" in instruction
    # The omit rule survives — it is the rule for an unnamed query, not a dead letter.
    assert "several results are equally relevant" in instruction


def test_the_prompt_has_no_blank_lines():
    """A paragraph break is for a reader. The model does not need one to parse a rule, and
    each one costs two chars of a budget that is spent on every turn."""
    assert "\n\n" not in chat_module.SYSTEM_PROMPT


def test_the_prompt_explains_the_two_pass_round_trip():
    """**The model must know there is a second pass and no third.** Without this a model
    plans two tool calls it will never get to make, or re-calls to "check" — burning the
    one round it has. The code enforces one round; only the prompt can explain it.
    """
    prompt = chat_module.SYSTEM_PROMPT
    assert "TURNS:" in prompt
    assert "ONE tool call" in prompt
    # **A chat turn is not a tool round.** The old wording said both, two lines apart, and a
    # model reading it either skipped the tool on turn 2 or expected a second tool call the
    # server refuses. What matters now: a later user message MAY call a tool again.
    assert "may call a tool" in prompt
    assert "Do not re-run the same call" in prompt


def test_the_prompt_says_the_pane_shows_the_rows():
    """Measured: the model re-listed every hit in prose, duplicating what the Viewer
    already showed and spending tokens on the answer pass."""
    assert "do not repeat them" in chat_module.SYSTEM_PROMPT.lower()


def test_the_prompt_says_to_ask_when_the_subject_is_unclear():
    """The app-vs-data ambiguity is the one case the model must not guess at."""
    assert "one question" in chat_module.SYSTEM_PROMPT


def test_the_prompt_no_longer_teaches_cypher():
    """**The schema block was 600 chars of guidance the model did not follow.** With
    `run_cypher_template` the model never writes Cypher, so telling it the labels and edges is dead
    weight in the one place where chars are scarce. It also removes a temptation: a model
    that knows the schema will try to use it.

    The Cypher rules still exist — `CYPHER_INSTRUCTION` — but are sent only on a turn where
    `run_cypher` was actually offered, which is a capable model under `-auto-`.
    """
    prompt = chat_module.SYSTEM_PROMPT
    # `run_cypher` as a *tool*, not as the prefix of `run_cypher_template`, which is the
    # template tool's name since 2026-12-02.
    # The base prompt no longer teaches the schema...
    assert "MATCH (" not in prompt
    # ...and run_cypher is scoped, not taught: a capable model may reach for it, everyone
    # else never sees the tool and the line is inert.
    assert "if `run_cypher` is among your tools" in prompt
    # What replaced the schema: the template contract.
    assert "run_cypher_template" in prompt
    assert "No Cypher here" in prompt
    # ...and the conditional block is not leaked into the base prompt.
    assert "Thread, Correspondent, Message, Place" not in prompt


def test_the_prompt_says_a_template_miss_is_a_refusal_not_a_guess():
    """**The load-bearing instruction for templates.** With free Cypher a near-miss looked
    obviously wrong; with a template it returns plausible rows about the wrong thing, which
    is worse than saying nothing."""
    prompt = " ".join(chat_module.SYSTEM_PROMPT.lower().split())
    assert "do not approximate" in prompt
    assert "none fits = say so" in prompt


# ------------------------------------------- the schema claims must be true of the store


def test_the_prompt_does_not_claim_a_person_label():
    """`MATCH (b:Person {name: ...})-[:CONNECTED_TO*]` burned two turns: neither exists. With
    `run_cypher_template` the model cannot reach those names at all, which is a stronger guarantee than
    a prompt that tells it not to."""
    prompt = chat_module.SYSTEM_PROMPT
    assert "CONNECTED_TO" not in prompt
    assert ":Person" not in prompt


def test_the_prompt_says_names_are_resolved_not_fuzzy():
    """Three turns wrote `{name: 'Zoom'}` against a `:Product` storing `display_name`.
    Templates lift `CONTAINS` + `lower()` into the slot, so what the model needs to know is
    how to fill a slot, not how the store names properties.

    **"Partial and case-insensitive" was the wrong contract and is gone.** A slot is a
    literal `toLower(display_name) CONTAINS $value`: a real spelling or a fragment of one
    matches.

    **Amended 2026-12-02: a typo IS now matched, just not by the template.** After a literal
    miss, `query._nearest_name` retries the name as a full-text `~1` term. The template still
    does not fuzz — the substitution happens in the resolver, which either binds the real
    spelling or raises with what was close. The prompt saying "a misspelling is 0 rows" became
    false, and a wrong line in the prompt is worse than none.

    **Rewritten 2026-12-02: the rule is now name-vs-key, not "exact, not fuzzy".** The line the
    model actually needs is that a slot takes what the Viewer shows. A key (`organization:abc`)
    is refused by `query._require_name`, and a display name is not a substring of its own key, so
    a pasted key was a guaranteed 0 rows read as missing data.
    """
    prompt = " ".join(chat_module.SYSTEM_PROMPT.lower().split())
    # **The rule is name-vs-key, however it is phrased.** A slot takes what the Viewer
    # shows; a pasted key is refused by `query._require_name` and reads as missing data.
    assert "never a key" in prompt
    assert "near miss is resolved" in prompt
    # **The old line "a misspelling is 0 rows" is gone, and must not come back.** It is no longer
    # true — `_nearest_name` resolves a near miss — and a prompt that states a false contract is
    # worse than one that says nothing, because the model then reports 0 rows as missing data.
    assert "misspelling is 0" not in prompt
    assert "near miss is resolved" in prompt
    assert "case-insensitive" not in prompt


def test_the_prompt_prefers_fulltext_for_an_exact_word():
    """`Boberry` is a literal in two email bodies and fulltext ranks it first; vector
    buried it at rank 4 behind `BOVRIL`. The old prompt said "search_vector first",
    which is the wrong default for a name the user typed out."""
    assert "search_fulltext" in chat_module.SYSTEM_PROMPT


def test_run_cypher_is_offered_under_auto_only_to_a_capable_model(monkeypatch):
    """**The escape hatch, without the trap.** Under `-auto-` a model in `RAW_CYPHER_MODELS` gets
    `run_cypher` alongside the templates; a model not in it does not, because a wrong query
    returns zero rows and raises nothing, so it would answer confidently from no data.

    **`RAW_CYPHER_MODELS` is empty on this machine on purpose** — every model installed here is
    small, and each one mangles raw Cypher. A fork adds its own capable model to that tuple
    and this test covers both directions from whatever the tuple holds.
    """
    from relate_comms import models as models_module

    capable = models_module.RAW_CYPHER_MODELS[0] if models_module.RAW_CYPHER_MODELS else None
    cases = [("some/dev-model", True), ("qwen3.5:4b", False)]
    if capable:
        cases.append((capable, True))
    for model, expected in cases:
        seen = _capture_allowed(monkeypatch, model=model)
        chat_module.chat(_request())
        assert ("run_cypher" in seen["allowed"]) is expected, model
        # Always present, whatever the model.
        assert "run_cypher_template" in seen["allowed"]


def test_a_pin_the_session_cannot_serve_falls_back_instead_of_locking(monkeypatch):
    """**Measured 2026-11-30: this was a hard 400 and a locked panel.** A UI build still
    listing `run_cypher` sent it as a pin; the server raised before any model call, so
    there was no reply and the panel stayed busy until a browser refresh.

    `run_cypher` is the exact value that did it: it is in the registry and on MCP but is
    not pinnable, so it is the realistic stale value. The turn must run.
    """
    seen = _capture_allowed(monkeypatch)

    result = chat_module.chat(
        _request().model_copy(update={"tool": "run_cypher"}),
    )

    # Unpinned: the whole list, not the one-item pin.
    assert len(seen["allowed"]) > 1
    assert result["reply"].startswith("(pin `run_cypher` is not offered")


# --------------------------------------------------- which model may write Cypher


def test_a_sub_8b_model_is_marked_cypher_incapable():
    """**Measured cost, 2026-11-30.** `qwen3.5:4b` and smaller produced four differently
    wrong Cypher turns in a row (non-existent label, non-existent property, unparseable
    syntax, then giving up), each returning zero rows and no error. This is what keeps
    `run_cypher` out of a 4B's `-auto-` tool list.

    ⚠️ The list is a caution calibrated on this box, not a rule about model size: a dev
    re-measures and edits `RAW_CYPHER_MODELS`. Nothing else in the server depends on it.
    """
    from relate_comms import models as models_module

    assert "qwen3.5:4b" not in models_module.RAW_CYPHER_MODELS
    assert models_module.cypher_capable("qwen3.5:4b") is False


def test_the_installed_models_are_not_cypher_capable():
    """Every model shipped in `MODELS` is a small local one, and every one of them mangles
    raw Cypher — so none is offered it under `-auto-`. `RAW_CYPHER_MODELS` is empty here.

    **A fork replaces both tuples.** Add a proven model to `RAW_CYPHER_MODELS` and it gets the
    tool; nothing else changes and no UI pin is greyed.
    """
    from relate_comms import models as models_module

    for model in models_module.MODELS:
        assert models_module.cypher_capable(model) is False, model
    assert models_module.RAW_CYPHER_MODELS == ()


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

    assert chat_module.health()["cypher_models"] == list(models_module.RAW_CYPHER_MODELS)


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
            update={"tool": "run_cypher_template"}))

    message = str(caught.value)
    assert "search_vector" in message
    assert "run_cypher_template" in message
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


def test_a_key_not_in_this_turns_results_still_opens():
    """**Measured 2026-12-01 09:47: this was the bug.** The model made no tool call and
    re-emitted a real key from the previous turn; the strict rule dropped it, so the reply
    said "here is the node" and the pane never moved.

    The key's shape now decides, not its presence in a result. Whether it exists is the
    Viewer's problem — `thread_arc` answers `wrong node key` and the pane shows that.
    """
    node = chat_module._shown_node("That one.\nSHOW:whatsapp:wa_5cfc", [], True)

    assert node is not None
    assert node["nodeType"] == "Thread"
    assert node["id"] == "whatsapp:wa_5cfc"


def test_an_invented_key_still_cannot_open_the_pane():
    """**The remaining guard, and it is deliberately cheap.** A string that is not shaped
    like a node key at all never reaches the Viewer, so a hallucination costs nothing. A
    well-shaped key that does not exist gets as far as the pane and fails there — a rare,
    visible, self-correcting miss rather than a query on every turn."""
    assert chat_module._shown_node("Found it.\nSHOW:bob smith", [], True) is None
    assert chat_module._shown_node("Found it.\nSHOW:nope:1", [], True) is None
    # A Correspondent is a real key shape, so it passes — and `api`/the pane handles a miss.
    assert chat_module._shown_node("Found it.\nSHOW:person:bob smith", [], True) is not None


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


def test_a_person_row_opens_a_correspondent_not_a_message():
    """**Measured 2026-12-04, the `Brandon Steinhart` turn.** `search_fulltext` returned
    a Correspondent row (`key: person:brandon steinhart`, no `thread_key`), the model
    emitted `SHOW:person:brandon steinhart`, and the old three-way fall-through labelled
    it a Message — the pane fetched it as a message and reported "no message with key",
    while the four openable rows never reached the Viewer.
    """
    rows = [{"name": "search_fulltext", "result": {"hits": [
        {"key": "person:brandon steinhart", "type": "Correspondent",
         "label": "Brandon Steinhart", "platform": "email"},
        {"key": "linkedin:li_f828", "thread_key": "linkedin:li_f828",
         "type": "Thread", "label": "brandon steinhart", "platform": "linkedin"},
    ]}}]

    node = chat_module._shown_node("SHOW:person:brandon steinhart", rows, True)

    assert node is not None
    assert node["nodeType"] == "Correspondent"
    assert node["id"] == "person:brandon steinhart"


def test_a_person_shaped_key_falls_through_to_the_pane_as_a_correspondent():
    """The shape-only path: a `person:` key with no matching row is still a
    Correspondent, never a Message. The entity prefixes route the same way."""
    cases = [
        ("person:brandon steinhart", "Correspondent"),
        ("product:panel patch", "Product"),
        ("place:biscuit", "Place"),
        ("organization:abc corp", "Organization"),
    ]
    for key, node_type in cases:
        node = chat_module._shown_node(f"SHOW:{key}", [], True)
        assert node is not None, key
        assert node["nodeType"] == node_type, key
        assert node["id"] == key


def test_the_instruction_is_sent_to_every_model():
    """**The per-model gate is gone (2026-11-30).** It cost `qwen3.5:4b` a wired feature:
    measured in the log, it copied `messenger:9000004` verbatim and was never asked. Safety
    is `_shown_node`'s verification against the real results, not a model list.
    """
    from relate_comms import models as models_module

    assert not hasattr(models_module, "SHOW_NODE_MODELS")
    assert not hasattr(models_module, "can_show_node")


def test_every_model_is_told_about_the_marker(monkeypatch):
    """Behavioural, not a list check: the paragraph must reach the model, any model."""
    for model in ("qwen3.5:4b", "qwen3:8b", "some/dev-model"):
        seen = _capture_allowed(monkeypatch, model=model)
        chat_module.chat(_request())
        assert any(
            "SHOW:<key>" in m.get("content", "") for m in seen["messages"]
        ), model


def test_a_kb_answer_is_cited_with_the_section_title():
    """**Which section answered is a server fact, not something to ask the model.**

    `kb.search` already ranked the sections, so the head of the list is the one worth naming.
    Reading it from the tool result means the citation cannot disagree with the docs the
    model was actually given — the failure a model-written "according to the ingest section"
    would have.
    """
    from relate_comms import kb as kb_module

    result = kb_module.kb(query="how do I turn on embeddings")
    assert chat_module._kb_citation([{"name": "kb", "result": result}]) == "How ingesting works"


def test_there_is_no_citation_to_make_when_nothing_matched():
    """A no-match `kb` returns the index; an index entry has no `doc`, so nothing is cited.

    Giving the model's honest "I could not find this" a section heading would invent the
    provenance the answer does not have.
    """
    from relate_comms import kb as kb_module

    result = kb_module.kb(query="zzzz qqqq wwww")
    assert chat_module._kb_citation([{"name": "kb", "result": result}]) is None
    # And a search turn never cites a section.
    assert chat_module._kb_citation([{"name": "search_vector", "result": {"rows": []}}]) is None


def test_a_kb_query_answer_reaches_the_model_whole(monkeypatch):
    """**A `kb` answer is prose the user asked for; it must arrive intact.**

    Measured 2026-12-08 from the live log: `kb` returned `{stats, app_sections}`, which
    matched neither `_for_model` branch, so the model received a 154-char "ask a narrower
    question" note instead of the doc — and invented "look in the settings for an Ollama
    option" to fill the gap. The user's own UI test caught what the bench did not.

    Now the routing is done by `kb.search()`, so what comes back is one to three sections
    with their docs. Those must survive `_for_model` verbatim.
    """
    from relate_comms import kb as kb_module

    result = kb_module.kb(query="how do I turn on embeddings")
    fed = chat_module._for_model("kb", result)

    assert "truncated_for_model" not in fed
    doc = result["app_sections"][0]["doc"]
    # The instruction the user needs, in the words the KB actually uses.
    assert "Embed Ingest" in fed
    assert "Ingest modal" in fed or "Ingest modal" in doc


def test_the_kb_index_still_reaches_the_model_as_a_list():
    """With no query and no section the caller gets the index — as readable lines.

    Still needed: it is what a no-match query falls back to, and what a model asks for
    when it does not know the vocabulary.
    """
    from relate_comms import kb as kb_module

    fed = chat_module._for_model("kb", kb_module.kb())

    assert "truncated_for_model" not in fed
    for section in kb_module.index():
        assert section["id"] in fed, section["id"]


def test_a_kb_document_reaches_the_model_whole(monkeypatch):
    """**A KB section is prose, not rows — it must not be summarised away.**

    Measured 2026-12-08 from the live log: pinning `kb` on the `ollama-models` section sent
    the model **154 chars** (`{"tool":"kb","truncated_for_model":true,...}`) instead of the
    1,027-char doc, and it answered "look in the settings for an Ollama option" — bland
    advice invented to fill the gap. The user's own test caught what the bench did not.

    A how-to answer is only correct if the model can see the steps, the exact tuple names and
    the file it names. Assert the *content* survives, not just the length.
    """
    from relate_comms import kb as kb_module

    doc = kb_module.section("ollama-models")["doc"]
    fed = chat_module._for_model("kb", {
        "stats": {"messages": 1},
        "app_sections": [{"id": "ollama-models", "title": "Your Ollama models", "doc": doc,
                          "gist": "g"}],
        "app_version": "2.1",
        "app_spec_date": "2026-12-06",
    })

    assert "truncated_for_model" not in fed
    for needle in ("RAW_CYPHER_MODELS", "relate_comms/models.py", "probe_chat"):
        assert needle in fed, needle


def test_the_prompt_tells_the_model_to_quote_the_kb(monkeypatch):
    """The instruction that makes a pinned kb turn reproduce the doc rather than paraphrase."""
    seen = _capture_allowed(monkeypatch, model="qwen3.5:4b")
    chat_module.chat(chat_module.ChatRequest(message="hello", tool="kb"))
    joined = " ".join(m.get("content", "") for m in seen["messages"])
    assert "ARE the answer" in joined
    assert "do not invent" in joined.lower()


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
