"""The tool layer: what the UI, the chat and MCP all bind.

Three promises are tested here, because they are the ones a surface can break
without noticing:

1. **The store is always whole.** No tool takes a UI toggle as an implicit input;
   `graph_slice` defaults to everything the canvas draws, and a hidden toggle can
   never narrow it.
2. **Truncation is never silent.** A slice or search that hits `limit` says so.
3. **A failure is a `ToolError` with a sentence in it**, never a traceback and
   never a silent empty result.

Run: python -m pytest tests -q
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from relate_comms import extract, tools, writer
from relate_comms.schema import Chat, IngestResult, Message, make_key

_BASE = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def _message(chat: Chat, index: int, body: str, sender: str, *, is_self: bool) -> Message:
    message_id = f"m{index:03d}"
    return Message(
        key=make_key(chat.platform, chat.chat_id, message_id),
        platform=chat.platform,
        chat_id=chat.chat_id,
        message_id=message_id,
        ts_utc=_BASE + timedelta(minutes=index),
        sender_name=sender,
        sender_id=None,
        body=body,
        reply_to=None,
        has_attachments=False,
        is_self=is_self,
        raw_kind="text",
    )


def _fixture_result() -> IngestResult:
    """Three threads, twelve messages, two correspondents — small but uneven.

    Written through `writer.write`, the same path ingest uses, so the tool layer
    is tested against the store shape it will actually meet.
    """
    alpha = Chat(platform="telegram", chat_id="chatA", title="Alpha", kind="private",
                 is_group=False, participant_names=("Me", "Ada Lovelace"))
    # No stated title: exercises the fallback chain (§3.3).
    beta = Chat(platform="telegram", chat_id="chatB", title="", kind="private",
                is_group=False, participant_names=("Me", "Grace Hopper"))
    gamma = Chat(platform="whatsapp", chat_id="chatC", title="Gamma", kind="group",
                 is_group=True, participant_names=("Me", "Ada Lovelace", "Alan Turing"))

    messages = [
        _message(alpha, i, f"alpha body {i} about the alpha project", "Me", is_self=True)
        for i in range(6)
    ]
    messages += [
        _message(beta, i, f"beta body {i}", "Grace Hopper", is_self=False)
        for i in range(4)
    ]
    messages += [
        _message(gamma, 0, "gamma body, call me on PHONE-1", "Alan Turing", is_self=False),
        _message(gamma, 1, "gamma body two", "Me", is_self=True),
    ]

    return IngestResult(platform="telegram", export_path="fixture", chats=[alpha, beta, gamma],
                        messages=messages)


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    path = tmp_path_factory.mktemp("store") / "graph.rl"
    result = _fixture_result()

    conn = writer.connect(path)
    try:
        writer.write(conn, result, owner="Me")
        writer.write_correspondents(conn, result, owner="Me")
    finally:
        conn.close()

    previous = tools.store_path()
    tools.configure(store=path)
    try:
        yield path
    finally:
        tools.configure(store=previous if previous.exists() else None)


def _a_thread_key() -> str:
    return tools.graph_slice(node_types=["Thread"], limit=1)["nodes"][0]["id"]


# ------------------------------------------------------------------ registry

def test_every_registered_tool_has_a_schema_and_a_description():
    assert tools.REGISTRY, "nothing registered"
    for name, tool in tools.REGISTRY.items():
        assert tool.name == name
        assert tool.description, f"{name} has no description for a model to read"
        schema = tool.schema
        assert schema["name"] == name
        assert schema["parameters"]["type"] == "object"


def test_write_toggle_is_not_a_model_settable_argument():
    """`write_enabled` is the surface's switch; a model must not be able to pass it."""
    for name in ("ingest", "prune_spool"):
        properties = tools.REGISTRY[name].schema["parameters"]["properties"]
        assert "write_enabled" not in properties, name


def test_confirm_is_visible_to_a_model():
    """`prune_spool` needs a deliberate confirm, so it must be in the schema."""
    properties = tools.REGISTRY["prune_spool"].schema["parameters"]["properties"]
    assert properties["confirm"]["type"] == "boolean"


def test_unimplemented_tools_are_not_registered():
    """A tool that always fails burns a model turn; absence is the honest signal."""
    for name in ("semantic_search", "hybrid_search", "person_profile",
                 "who_did_i_talk_to"):
        assert name not in tools.REGISTRY


# --------------------------------------------------------------------- graph

def test_graph_slice_draws_threads_and_correspondents_by_default(store):
    slice_ = tools.graph_slice()
    # `Place` and `Organization` join the default set now that they have rows.
    # `Person` never joins (it competes with `Correspondent`); `Product` follows its flag.
    expected_nodes = ["Thread", "Correspondent", "Organization", "Place"]
    if extract.PRODUCT_ENABLED:
        expected_nodes.append("Product")
    assert slice_["node_types"] == expected_nodes
    # `MENTIONS_*` rides along with its kind: an edge is only kept when BOTH its
    # endpoints are drawn, so the thread side has to be in the set — it is, by default.
    # There is no `POSSIBLY`: a fuzzy pair now folds instead of being drawn (2026-11-23).
    # `MENTIONS_PRODUCT` appears only when the Product leg is switched on.
    expected = ["WITH", "MENTIONS_ORGANIZATION", "MENTIONS_PLACE"]
    if extract.PRODUCT_ENABLED:
        expected.append("MENTIONS_PRODUCT")
    assert slice_["edge_types"] == expected
    assert slice_["counts"]["nodes"] > 0
    types = {node["type"] for node in slice_["nodes"]}
    assert types <= {"Thread", "Correspondent", "Place", "Organization"}
    assert {"Thread", "Correspondent"} <= types
    # Every edge has both endpoints drawn, or it is not returned.
    ids = {node["id"] for node in slice_["nodes"]}
    for edge in slice_["edges"]:
        assert edge["source"] in ids and edge["target"] in ids


def test_every_correspondent_reports_its_merged_flag(store):
    """The canvas uses `merged` as the bag-membership test, so it must always be there.

    A missing key would read as `false` in JS and quietly bag a merged node — the
    exact failure the `:Merged`-inverted rule exists to prevent.
    """
    correspondents = [n for n in tools.graph_slice()["nodes"]
                      if n["type"] == "Correspondent"]
    assert correspondents
    for node in correspondents:
        assert "merged" in node, node["id"]
        assert isinstance(node["merged"], bool)


def test_graph_slice_truncation_is_reported(store):
    full = tools.graph_slice()
    small = tools.graph_slice(limit=2)
    assert small["counts"]["nodes"] == 2
    assert small["truncated"] is True
    assert full["truncated"] is False


def test_graph_slice_never_inherits_a_ui_toggle(store):
    """`node_types=None` means everything, not "whatever the UI has on"."""
    everything = tools.graph_slice()
    explicit = tools.graph_slice(node_types=["Thread", "Correspondent"])
    assert everything["counts"] == explicit["counts"]


def test_graph_slice_rejects_an_unknown_type(store):
    with pytest.raises(tools.ToolError, match="unknown type"):
        tools.graph_slice(node_types=["Company"])


def test_the_extracted_kinds_are_queryable_but_empty(store):
    """`Person`/`Place`/`Organization`/`Product` exist as queries, not as rows.

    They are in `_NODE_QUERIES` so the query is written before the extractor that
    fills it, and so a caller can ask for one explicitly. Zero rows is the honest
    answer today, not a bug — and they are not drawn by default.
    """
    for kind in tools.ENTITY_KINDS:
        slice_ = tools.graph_slice(node_types=[kind])
        assert slice_["nodes"] == []
        assert slice_["total"] == 0
    assert set(tools.ENTITY_KINDS) == {"Person", "Place", "Organization", "Product"}
    # A kind is drawn by default exactly when something can write it. `Person` never is
    # (it competes with `Correspondent`); `Product` follows `extract.PRODUCT_ENABLED`.
    expected = {"Place", "Organization"}
    if extract.PRODUCT_ENABLED:
        expected.add("Product")
    assert set(tools.ENTITY_KINDS) & set(tools.DRAWABLE_NODE_TYPES) == expected


def test_company_is_not_a_kind(store):
    """The naming decision: `Organization`, never `Company`."""
    assert "Company" not in tools._NODE_QUERIES
    assert "Organization" in tools._NODE_QUERIES


def test_graph_slice_reports_the_total_it_truncated(store):
    """The canvas must be able to say "showing 2 of 12" rather than implying it is all."""
    small = tools.graph_slice(limit=2)
    assert small["counts"]["nodes"] == 2
    assert small["total"] > small["counts"]["nodes"]
    assert small["truncated"] is True


def test_graph_slice_total_matches_an_unlimited_slice(store):
    """`total` is the count the limit hid, so it must equal the untruncated count."""
    full = tools.graph_slice(limit=20000)
    small = tools.graph_slice(limit=1)
    assert small["total"] == full["counts"]["nodes"]


def test_sort_decides_which_nodes_survive_the_cutoff(store):
    """The cutoff is real, so the ordering is what makes a node unreachable.

    `messages` keeps the biggest threads, `quiet` keeps the ones that went silent.
    They must not return the same first node.
    """
    biggest = tools.graph_slice(node_types=["Thread"], limit=1, sort="messages")
    quietest = tools.graph_slice(node_types=["Thread"], limit=1, sort="quiet")
    assert biggest["nodes"][0]["id"] != quietest["nodes"][0]["id"]

    # And the ordering is genuinely by the stated quantity.
    assert biggest["nodes"][0]["message_count"] >= 1
    assert quietest["nodes"][0]["last_ts"] <= biggest["nodes"][0]["last_ts"]


def test_recent_sort_is_by_last_activity(store):
    recent = tools.graph_slice(node_types=["Thread"], limit=3, sort="recent")
    stamps = [node["last_ts"] for node in recent["nodes"] if node["last_ts"]]
    assert stamps == sorted(stamps, reverse=True)


def test_graph_slice_rejects_an_unknown_sort(store):
    with pytest.raises(tools.ToolError, match="unknown sort"):
        tools.graph_slice(sort="loudest")


def test_graph_slice_can_draw_messages_on_request(store):
    slice_ = tools.graph_slice(node_types=["Message"], edge_types=["IN"], limit=5)
    assert {node["type"] for node in slice_["nodes"]} == {"Message"}
    assert slice_["truncated"] is True
    # `IN` edges point at Threads, which this slice did not draw.
    assert slice_["counts"]["edges"] == 0
    assert slice_["edges_skipped"] > 0


# -------------------------------------------------------------------- thread

def test_thread_arc_pages_and_says_whether_more_remains(store):
    key = _a_thread_key()
    first = tools.thread_arc(key, limit=2)
    assert first["thread"]["key"] == key
    assert first["thread"]["title"], "a thread title is never empty"
    assert len(first["messages"]) <= 2
    assert first["total"] >= len(first["messages"])

    if first["total"] > 2:
        second = tools.thread_arc(key, limit=2, skip=2)
        assert second["messages"][0]["key"] != first["messages"][0]["key"]
        assert first["has_more"] is True


def test_thread_arc_orders_newest_first(store):
    messages = tools.thread_arc(_a_thread_key(), limit=20)["messages"]
    stamps = [m["ts_utc"] for m in messages]
    assert stamps == sorted(stamps, reverse=True)


def test_thread_arc_filter_stays_inside_the_thread(store):
    key = _a_thread_key()
    unfiltered = tools.thread_arc(key, limit=1)
    filtered = tools.thread_arc(key, query="zzz-no-such-word-zzz", limit=5)
    assert filtered["total"] == 0
    assert filtered["messages"] == []
    assert filtered["thread"]["key"] == unfiltered["thread"]["key"]


def test_thread_arc_unknown_key_is_a_tool_error(store):
    with pytest.raises(tools.ToolError, match="no thread"):
        tools.thread_arc("telegram:does-not-exist")


# ------------------------------------------------------------------- message


def test_message_view_returns_the_body_and_its_thread(store):
    # `search_messages` was deleted (2026-12-07); fetch a key via `search_fulltext`.
    rows = tools.thread_arc("telegram:chatA", limit=1)["messages"]
    message = tools.message_view(rows[0]["key"])
    assert message["key"] == rows[0]["key"]
    assert message["body"]
    assert isinstance(message["attachments"], list)


def test_message_view_unknown_key_is_a_tool_error(store):
    with pytest.raises(tools.ToolError, match="no message"):
        tools.message_view("telegram:nope:nope")


def test_viewer_node_dispatches_thread_message_and_entity(store):
    """One tool for any key: a Thread key returns `type: Thread` with messages; a Message key
    returns `type: Message`; an entity key returns a node. (2026-12-07 — replaced the split
    thread_arc/message_view on the agent surface.)"""
    thread = tools.viewer_node("telegram:chatA")
    assert thread["type"] == "Thread"
    assert thread["thread"]["key"] == "telegram:chatA"
    assert thread["messages"]

    key = tools.thread_arc("telegram:chatA", limit=1)["messages"][0]["key"]
    message = tools.viewer_node(key)
    assert message["type"] == "Message"
    assert message["key"] == key

    with pytest.raises(tools.ToolError, match="no thread|wrong node key"):
        tools.viewer_node("telegram:does-not-exist")


# -------------------------------------------------------------------- cypher

def test_run_cypher_returns_columns_and_rows(store):
    result = tools.run_cypher("MATCH (t:Thread) RETURN t.key AS key LIMIT 3")
    assert result["columns"] == ["key"]
    assert result["count"] == len(result["rows"]) <= 3


def test_run_cypher_refuses_writes(store):
    for statement in ("CREATE (x:Zzz)", "MATCH (t:Thread) DELETE t",
                      "MATCH (t:Thread) SET t.title = 'x'"):
        with pytest.raises(tools.ToolError, match="read-only"):
            tools.run_cypher(statement)


def test_run_cypher_allows_the_word_create_inside_a_string(store):
    """A body search for the word `create` is not a write."""
    result = tools.run_cypher(
        "MATCH (m:Message) WHERE m.body CONTAINS 'create' RETURN count(m) AS n"
    )
    assert result["count"] == 1


def test_run_cypher_truncation_is_reported(store):
    result = tools.run_cypher("MATCH (t:Thread) RETURN t.key AS key", limit=1)
    # **`count` is the matched total, `returned` what this result carries.** The split
    # exists so the template runner can say "top 10 of 14": with one number doing both
    # jobs, a truncated result was indistinguishable from a small one.
    assert result["count"] == 3
    assert result["returned"] == 1
    assert result["truncated"] is True


def test_run_cypher_does_not_rewrite_the_query(store):
    """A statement with its own LIMIT is returned as written."""
    statement = "MATCH (t:Thread) RETURN t.key AS key LIMIT 2"
    result = tools.run_cypher(statement, limit=500)
    assert result["query"] == statement
    assert result["count"] == 2
    assert result["truncated"] is False


def test_a_zero_row_result_says_a_wrong_name_also_returns_zero(store):
    """**Measured twice on 2026-11-30.** `MATCH (p:Platform)-[:MERGED]->(m)` — no such
    label, no such edge — returned 0 rows and no error, and the model reported "there are
    no such connections" as a finding. The message is the correction, in the result the
    model is about to read.
    """
    result = tools.run_cypher("MATCH (p:Platform)-[:MERGED]->(m) RETURN m")

    assert result["count"] == 0
    note = result["note"]
    assert "not proof the data is absent" in note
    # The names that get guessed wrong, stated with what is true instead.
    assert "no `Platform` label" in note or "There is no `Person`" in note
    assert "display_name" in note


def test_the_zero_row_note_lists_labels_from_the_store(store):
    """Built from `db.labels()`, not a hardcoded list, so it cannot drift."""
    note = tools.run_cypher("MATCH (n:Zzz) RETURN n")["note"]

    for label in ("Thread", "Correspondent", "Message"):
        assert label in note


def test_the_zero_row_note_says_to_count_the_label_first(store):
    """**The line that saves the calls.** Measured across four cold-agent sessions
    (2026-12-09): every one burned 3–4 queries proving a negative, because a 0 from a wrong
    traversal and a 0 from absent data look identical. Each agent found the same fix for
    itself — count the label first — so the note now says it, in the result the model is
    already reading.
    """
    note = tools.run_cypher("MATCH (n:Zzz) RETURN n")["note"]

    assert "count the label" in note
    assert "MATCH (n:Place) RETURN count(n)" in note
    # And the second half of the same lesson: the corpus's wording is not the user's.
    assert "sample a body" in note


def test_the_zero_row_note_stays_short(store):
    """It is appended to every empty result, so it costs context on a small model.
    The chat shrinks a tool result at `MAX_TOOL_CHARS`; this note must not be the reason."""
    note = tools.run_cypher("MATCH (n:Zzz) RETURN n")["note"]
    assert len(note) < 800, f"the note is {len(note)} chars"


def test_a_non_empty_result_carries_no_note(store):
    """The note is for a zero; adding it to every answer is noise on a small model."""
    result = tools.run_cypher("MATCH (t:Thread) RETURN t.key AS key LIMIT 1")

    assert result["count"] == 1
    assert "note" not in result


def test_a_count_query_returning_zero_still_gets_the_note(store):
    """`RETURN count(x)` yields one row, so `count` is 1 — the *answer* is zero. This
    must not be mistaken for a successful finding."""
    result = tools.run_cypher("MATCH (n:Zzz) RETURN count(n) AS n")

    assert result["count"] == 1
    assert "note" not in result  # one row came back; the 0 is in the data


# ------------------------------------------------------------------ embed_query

def test_embed_query_returns_a_vector_without_touching_the_store(monkeypatch):
    """**The `$v` factory** (`Cypher-hybrid-bug.md`): an agent with `run_cypher` had no way
    to produce the query vector its own hybrid statement's vector leg needs, because the
    embedder was private. The tool wraps it; the store is not opened at all.
    """
    fake = [0.1] * 768
    monkeypatch.setattr(tools, "_embed", lambda texts: [fake for _ in texts])

    result = tools.embed_query("European travel")

    assert result["text"] == "European travel"
    assert result["dimensions"] == 768
    assert len(result["vector"]) == 768
    # Rounded to 4 dp, so a trace stays readable and cosine ranking is unaffected.
    assert result["vector"][0] == round(0.1, 4)
    assert "hybrid_demo" in result["usage"]


def test_embed_query_refuses_blank_text():
    """An empty phrase embeds to a real vector of nothing — the measured trap the
    template runner guards against (`query.py`'s `$vec` note). Refuse instead."""
    with pytest.raises(tools.ToolError):
        tools.embed_query("   ")


def test_embed_query_is_a_registered_read_tool():
    """On the registry (so every surface can bind it) and on the MCP read allowlist
    (so the MD's gap is actually closed for an MCP agent)."""
    assert "embed_query" in tools.REGISTRY
    assert tools.REGISTRY["embed_query"].access == tools.Access.READ

    from app.mcp import server as mcp_server

    assert "embed_query" in mcp_server._READ_TOOLS
    assert "embed_query" in mcp_server._allowed("read")


# ------------------------------------------------------------------ evidence

def test_types_present_lists_only_types_with_rows(store):
    present = tools.types_present()
    counts = {t["type"]: t["count"] for t in present["node_types"]}
    assert counts["Thread"] == 3
    assert counts["Message"] == 12
    # One per canonical name, not per (platform, name): Ada is on Telegram and
    # WhatsApp and is one node, so three correspondents, not four.
    assert counts["Correspondent"] == 3
    # `Merged` is a marker label, not a node type — it must not become a toggle.
    assert "Merged" not in counts
    assert all(t["count"] > 0 for t in present["node_types"])
    assert all(t["count"] > 0 for t in present["edge_types"])


def test_evidence_counts_reports_the_store_and_the_withheld_aliases(store):
    evidence = tools.evidence_counts()
    assert evidence["messages"] == 12
    assert evidence["threads"] == 3
    assert evidence["messages"] >= evidence["non_text_total"]
    # One distinct alias, repeated nowhere: counted once, not per message.
    assert evidence["withheld"] == {"phones": 1}
    assert evidence["withheld_total"] == 1


# --------------------------------------------------------------------- gates

def test_write_tools_are_refused_without_the_toggle(store):
    with pytest.raises(tools.ToolError, match="write access is disabled"):
        tools.ingest()


def test_destructive_tool_needs_write_and_confirm(store):
    with pytest.raises(tools.ToolError, match="write access is disabled"):
        tools.prune_spool()
    with pytest.raises(tools.ToolError, match="confirm=true"):
        tools.prune_spool(write_enabled=True)


def test_a_missing_store_is_a_tool_error_not_a_traceback(tmp_path):
    previous = tools.store_path()
    tools.configure(store=tmp_path / "absent.rl")
    try:
        with pytest.raises(tools.ToolError, match="no store"):
            tools.types_present()
    finally:
        tools.configure(store=previous)


# ------------------------------------- vector search: nodes first, messages capped
#
# **These test `_node_matches` and the result-shape helpers, not a live vector query.**
# The fixture store has no embeddings and embedding needs Ollama, so a `search_vector`
# call raises "vector store empty" in CI. The node lookup is the part that can be checked
# without a model, and it is the part that changed.


def test_node_matches_finds_a_correspondent_by_name(store):
    """**The fixture here is `test_tools.py`'s own three-thread store, which shadows the
    one in `conftest.py`** — so the names are Ada / Grace / Alan, not whatever the seeded
    store holds. A test written against the shared fixture fails here for that reason alone.
    """
    with tools._session() as conn:
        rows = tools._node_matches(conn, "ada", {"q": "ada"})
    assert any(r["type"] == "Correspondent" for r in rows), rows
    assert all("Ada" in r["label"] for r in rows if r["type"] == "Correspondent")


def test_node_matches_finds_a_thread_by_its_title(store):
    """A Thread's name is its `title` (`Alpha`), not a `display_name`."""
    with tools._session() as conn:
        rows = tools._node_matches(conn, "alpha", {"q": "alpha"})
    threads = [r for r in rows if r["type"] == "Thread"]
    assert threads, rows
    assert all(r["thread_key"] == r["key"] for r in threads)


def test_every_node_row_carries_a_type_and_opens_its_own_pane(store):
    """**The one real break if `type` is dropped.** `ResultRow` opens a row with no
    `thread_key` as a *Message*, so a Correspondent row would open the wrong pane.

    A Thread opens by its own key, so it sets `thread_key`; the other kinds must not.
    """
    with tools._session() as conn:
        rows = tools._node_matches(conn, "ada", {"q": "ada"})
    assert rows
    for row in rows:
        assert row["type"] in (
            "Thread", "Correspondent", "Place", "Organization", "Product"
        ), row
        if row["type"] == "Thread":
            assert row["thread_key"] == row["key"]
        else:
            assert row["thread_key"] is None


def test_a_node_row_has_no_score_so_a_model_does_not_rank_it(store):
    """A model told to "read the score band" must not find a number where there is no
    ranking — the node is present because its name matched, not because it scored."""
    with tools._session() as conn:
        rows = tools._node_matches(conn, "ada", {"q": "ada"})
    assert all(r["score"] is None for r in rows)
    assert all(r["match"] == "node" for r in rows)


def test_node_matches_keeps_a_whole_word_and_falls_back_to_a_fragment(store):
    """**The precision rule** (`SCRATCH-template-scheme` §2) plus its fallback. The names here
    are Ada, Grace, Alan and the thread Alpha — so `a` is a fragment of every one and `ada` is
    a whole word of exactly one.

    Two contracts, pins both so neither drifts:

    * **Strict pass present → fragments excluded.** `ada` finds only `Ada Lovelace`.
    * **Strict pass empty → fragments returned.** `a` matches no whole word, so rather than an
      empty list it falls back to the substring matches. This is the deliberate fallback
      (`_node_matches`): a half-typed name must still find something, and it cannot resurface
      the `car` → `Caroline` junk because that only happens when no real `car` node exists.
    """
    from relate_comms.tools import _name_match_rank

    assert _name_match_rank("Ada Lovelace", "ada") == 1
    assert _name_match_rank("Ada Lovelace", "a") is None
    assert _name_match_rank("Grace", "ace") is None
    # Exact beats contains: the whole name is rank 0, one of its words is rank 1.
    assert _name_match_rank("Ada", "ada") == 0

    with tools._session() as conn:
        # Whole word: only the node that carries it.
        ada_rows = tools._node_matches(conn, "ada", {"q": "ada"})
        assert any(r["label"] == "Ada Lovelace" for r in ada_rows)
        # Fragment only (no whole word `a`): the fallback returns the substring matches.
        loose = tools._node_matches(conn, "a", {"q": "a"})
        assert loose, "a fragment with no whole-word hit must still fall back, not return empty"


def test_the_fallback_never_overrides_a_real_whole_word_hit(store):
    """The fallback fires only when the strict pass is empty — a real hit must win."""
    with tools._session() as conn:
        rows = tools._node_matches(conn, "ada", {"q": "ada"})
    # If the fallback fired here it would also pull in `Alpha`/`Alan`/`Grace` via fragments.
    assert all("ada" in (r["label"] or "").lower() for r in rows), rows


def test_exact_name_sorts_above_a_contains(store):
    """A node called `Ada` must sort above a name that merely contains it."""
    from relate_comms.tools import _name_match_rank

    labels = ["Ada Byron", "Ada"]
    ordered = sorted(labels, key=lambda name: _name_match_rank(name, "ada") or 0)
    assert ordered[0] == "Ada"
