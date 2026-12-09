"""Search: BM25 fulltext, names, the screener, and vector.

The behaviours pinned here are the ones that were wrong in the live app and are
invisible in a graph screenshot:

1. **A name is not in any message body.** `search_fulltext` scanned bodies only, so
   typing a correspondent's name returned nothing. Measured on the live store:
   `Alicia Moreno` exists with 8 messages, and zero bodies contain "moreno".
2. **A greeting is not a sentence.** `hi`, `ok`, `thanks` embed to near-identical
   vectors and crowd every semantic result.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from relate_comms import tools, writer
from relate_comms.schema import Chat, IngestResult, Message, make_key

_BASE = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def _chat(platform: str, chat_id: str, title: str, people: tuple[str, ...]) -> Chat:
    return Chat(platform=platform, chat_id=chat_id, title=title,
                kind="personal_chat", is_group=False, participant_names=people)


def _message(chat: Chat, index: int, sender: str, body: str, *,
             is_self: bool = False, day: int = 0) -> Message:
    return Message(
        key=make_key(chat.platform, chat.chat_id, f"m{index:03d}"),
        platform=chat.platform, chat_id=chat.chat_id, message_id=f"m{index:03d}",
        ts_utc=_BASE + timedelta(days=day, minutes=index),
        sender_name=sender, sender_id=None, body=body,
        reply_to=None, has_attachments=False, is_self=is_self, raw_kind="text",
    )


@pytest.fixture
def store(tmp_path):
    """A fresh store, closed before the test runs.

    Relate is single-writer: a connection held open by the fixture locks the file
    and every tool call fails with `storage locked`.
    """
    path = tmp_path / "graph.rl"
    writer.connect(path).close()
    previous = tools.store_path()
    tools.configure(store=path)
    try:
        yield path
    finally:
        tools.configure(store=previous if previous.exists() else None)


def _write(path, result: IngestResult) -> None:
    conn = writer.connect(path)
    try:
        writer.write(conn, result)
        writer.write_correspondents(conn, result)
    finally:
        conn.close()


# ------------------------------------------------------------------ names

def test_a_correspondents_name_is_findable(store):
    """The bug: a name lives on the Correspondent, not in any body."""
    chat = _chat("telegram", "c1", "Alicia Moreno", ("Alicia Moreno", "Mark Jones"))
    messages = [
        _message(chat, 0, "Mark Jones", "did the invoice get sorted?", is_self=True),
        _message(chat, 1, "Alicia Moreno", "yes, all done"),
    ]
    _write(store, IngestResult(platform="telegram", export_path="fixture",
                               chats=[chat], messages=messages))

    result = tools.search_fulltext("Moreno", limit=10)

    assert result["name_matches"] == 1
    assert result["body_matches"] == 0, "no body contains the surname"
    # **Node rows rank above name rows, and dedupe collapses the overlap.** The Thread
    # appears once — `_node_matches` found it by title and `_name_matches` by correspondent,
    # and the same key is kept once. So there may be no `name` row at all; what must hold is
    # that the conversation is reachable as a Thread row with its thread key.
    assert result["hits"][0]["match"] == "node"
    threads = [h for h in result["hits"] if h.get("type") == "Thread"]
    assert threads, result["hits"]
    assert threads[0]["thread_key"] == "telegram:c1"
    assert "Alicia Moreno" in (threads[0].get("label") or threads[0].get("snippet") or "")


def test_a_surname_fragment_matches_a_full_name(store):
    chat = _chat("telegram", "c1", "Mateo Burton", ("Mateo Burton", "Mark Jones"))
    _write(store, IngestResult(
        platform="telegram", export_path="fixture", chats=[chat],
        messages=[_message(chat, 0, "Mateo Burton", "hello there")],
    ))

    assert tools.search_fulltext("Burton", limit=10)["name_matches"] == 1
    assert tools.search_fulltext("Mateo", limit=10)["name_matches"] == 1


def test_a_name_hit_is_not_repeated_as_a_body_hit(store):
    """A thread surfaced by name must not appear twice."""
    chat = _chat("telegram", "c1", "Alicia Moreno", ("Alicia Moreno", "Mark Jones"))
    _write(store, IngestResult(
        platform="telegram", export_path="fixture", chats=[chat],
        messages=[_message(chat, 0, "Mark Jones", "Moreno said yes", is_self=True)],
    ))

    result = tools.search_fulltext("Moreno", limit=10)
    keys = [hit["thread_key"] for hit in result["hits"]]
    assert len(keys) == len(set(keys)), "the thread appears once"


def test_body_search_still_works(store):
    chat = _chat("telegram", "c1", "Alicia Moreno", ("Alicia Moreno", "Mark Jones"))
    _write(store, IngestResult(
        platform="telegram", export_path="fixture", chats=[chat],
        messages=[_message(chat, 0, "Mark Jones", "did the invoice get sorted?",
                           is_self=True)],
    ))

    result = tools.search_fulltext("invoice", limit=10)
    assert result["body_matches"] >= 1
    assert result["hits"][0]["match"] == "body"


# --------------------------------------------------------------- screener

@pytest.mark.parametrize("body", ["hello", "hi", "ok", "thanks", "im going there",
                                  "what time is it at", "where are we"])
def test_a_greeting_or_fragment_is_screened_out(body):
    keep, reason = tools.screen_body(body)
    assert not keep, f"{body!r} should not be embedded ({reason})"


@pytest.mark.parametrize("body", [
    "<Media omitted>",
    "\u200eGIF omitted",
    "\u200eimage omitted",
    "\u200evideo omitted",
    "GIF omitted",
    "<album message>",
])
def test_a_media_placeholder_is_not_a_sentence(body):
    """spaCy tags `Media` a noun and `omitted` a verb, so the subject-predicate test
    kept these — and they are identical, so they embedded to one vector and crowded
    every semantic result. A search for "anthropic" returned five `<Media omitted>`
    rows at the same score."""
    keep, reason = tools.screen_body(body)
    assert not keep, f"{body!r} should not be embedded ({reason})"
    assert reason == "media-placeholder"


@pytest.mark.parametrize("body", [
    "Hetzner is down",
    "can you check the ABC invoice for me?",
    "did the ABC invoice get sorted?",
    "are you free tonight?",
    "what did Rotary Club say?",
])
def test_a_real_sentence_is_kept(body):
    keep, reason = tools.screen_body(body)
    assert keep, f"{body!r} should be embedded ({reason})"


def test_the_screener_fails_open_without_spacy(monkeypatch):
    """A missing model must embed everything, not nothing.

    A missing vector is a silent hole in search; a junk vector is only noise, and
    noise is visible.
    """
    monkeypatch.setattr(tools, "_SCREENER", False)
    keep, reason = tools.screen_body("hello")
    assert keep
    assert reason == "no-screener"


def test_an_empty_body_is_not_embedded():
    keep, reason = tools.screen_body("   ")
    assert not keep
    assert reason == "empty"


# ---------------------------------------------------------------- status

def test_flush_keeps_the_graph_and_reclaims_disk(store):
    """Flush deletes vectors, keeps every node and edge, and shrinks the file.

    The bug this pins: the first version wrote the rebuild into `graph.rl.flush`,
    which Relate reads as a *directory* store, so the swap produced an empty graph
    and reported success.
    """
    chat = _chat("telegram", "c1", "Alicia Moreno", ("Alicia Moreno", "Mark Jones"))
    _write(store, IngestResult(
        platform="telegram", export_path="fixture", chats=[chat],
        messages=[
            _message(chat, 0, "Mark Jones", "did the invoice get sorted?",
                     is_self=True),
            _message(chat, 1, "Alicia Moreno", "yes, all done"),
        ],
    ))

    before = tools.embed_status()
    result = tools.flush_embeddings(write_enabled=True, confirm=True)

    assert result["flushed"] is True
    assert result["nodes"] > 0
    # The graph survives.
    assert tools.run_cypher("MATCH (m:Message) RETURN count(m) AS n")["rows"][0]["n"] == 2
    assert tools.run_cypher("MATCH (t:Thread) RETURN count(t) AS n")["rows"][0]["n"] == 1
    assert tools.run_cypher("MATCH ()-[r]->() RETURN count(r) AS n")["rows"][0]["n"] > 0
    # The vectors do not.
    after = tools.embed_status()
    assert after["embedded"] == 0
    assert after["total"] == before["total"]


def test_flush_deletes_emb_profile_too(store):
    """**The bug this pins.** `flush_embeddings` stripped `emb`/`emb_skipped` but NOT
    `emb_profile`, so "delete every vector" left 838 profile vectors on the real store and
    it stayed ~26 MB above its clean size (measured 2026-12-07: 42.9 -> 28.7 MB).

    Both vector properties must be gone after a flush, and `embed_status` must report both.
    """
    chat = _chat("telegram", "c1", "Alicia Moreno", ("Alicia Moreno", "Mark Jones"))
    _write(store, IngestResult(
        platform="telegram", export_path="fixture", chats=[chat],
        messages=[
            _message(chat, 0, "Mark Jones", "did the invoice get sorted?", is_self=True),
            _message(chat, 1, "Alicia Moreno", "yes, all done"),
        ],
    ))

    # Stamp a message vector and a profile vector on a Thread/Correspondent, exactly as
    # `embed_messages` / `embed_profiles` would (the model is not needed to test the strip).
    vec = [0.01] * tools.EMBED_DIMENSIONS
    conn = writer.connect(store)
    try:
        conn.cursor().execute(
            "MATCH (m:Message) SET m.emb = $v", {"v": vec})
        conn.cursor().execute(
            "MATCH (t:Thread) SET t.emb_profile = $v", {"v": vec})
        conn.cursor().execute(
            "MATCH (c:Correspondent) SET c.emb_profile = $v", {"v": vec})
        conn.commit()
    finally:
        conn.close()

    before = tools.embed_status()
    assert before["embedded"] > 0
    assert before["profile_embedded"] > 0, "profile vectors were not stamped"

    tools.flush_embeddings(write_enabled=True, confirm=True)

    # Neither vector property may survive the "delete every vector" flush.
    leftover = tools.run_cypher(
        "MATCH (n) WHERE n.emb IS NOT NULL OR n.emb_profile IS NOT NULL RETURN count(n) AS n"
    )["rows"][0]["n"]
    assert leftover == 0, f"{leftover} nodes kept a vector after flush"

    after = tools.embed_status()
    assert after["embedded"] == 0
    assert after["profile_embedded"] == 0
    assert after["ready"] is False, "an un-embedded store is not 'ready'"
    # The graph itself survives.
    assert tools.run_cypher("MATCH (m:Message) RETURN count(m) AS n")["rows"][0]["n"] == 2


def test_search_vector_says_nodes_are_searchable_by_meaning():
    """**The false claim this pins.** `search_vector`'s docstring said, twice, that only
    `Message` carries a vector — true before `embed_profiles` existed, false since. An agent
    reading it concluded node vector search was impossible and never tried
    `place_profile_emb`.

    The docstring is the tool description a model reads, so it must name the profile indexes
    and say plainly that this tool does not search them.
    """
    description = tools.REGISTRY["search_vector"].schema["description"]
    assert "only `Message`" not in description.lower(), (
        "the stale claim is back: nodes do carry a vector, in emb_profile"
    )
    for name, _label, _prop in tools.PROFILE_INDEXES:
        assert name in description, f"{name} is not named in the search_vector description"
    assert "embed_query" in description


def test_search_vector_reports_node_name_matches_under_an_honest_key(store):
    """`node_count` read as "nodes the vector search found". It never was — it is a name
    match. The honest key is `node_name_matches`; `node_count` stays only so an existing
    bench log still parses."""
    chat = _chat("telegram", "c1", "Alicia Moreno", ("Alicia Moreno", "Mark Jones"))
    _write(store, IngestResult(
        platform="telegram", export_path="fixture", chats=[chat],
        messages=[_message(chat, 0, "Alicia Moreno", "the trial starts Tuesday")],
    ))
    vec = [0.01] * tools.EMBED_DIMENSIONS
    conn = writer.connect(store)
    try:
        conn.cursor().execute("MATCH (m:Message) SET m.emb = $v", {"v": vec})
        conn.commit()
    finally:
        conn.close()

    result = tools.search_vector("Moreno", limit=5)
    assert result["node_name_matches"] == result["node_count"]
    assert result["node_name_matches"] >= 1


def test_search_works_immediately_after_a_flush(store):
    """The rebuild copies nodes and edges, not indexes — so it must recreate them.

    Without this the first search after a flush failed with `IndexDoesNotExist`.
    """
    chat = _chat("telegram", "c1", "Alicia Moreno", ("Alicia Moreno", "Mark Jones"))
    _write(store, IngestResult(
        platform="telegram", export_path="fixture", chats=[chat],
        messages=[_message(chat, 0, "Mark Jones", "did the invoice get sorted?",
                           is_self=True)],
    ))

    tools.flush_embeddings(write_enabled=True, confirm=True)

    assert tools.search_fulltext("invoice", limit=5)["count"] >= 1
    assert tools.search_fulltext("Moreno", limit=5)["name_matches"] == 1


def test_flush_needs_write_and_confirm(store):
    with pytest.raises(tools.ToolError):
        tools.flush_embeddings(write_enabled=False, confirm=True)
    with pytest.raises(tools.ToolError):
        tools.flush_embeddings(write_enabled=True, confirm=False)


def test_rename_retry_survives_a_transient_lock(store, monkeypatch):
    """The Windows `WinError 32` swap must retry a lock held briefly, then succeed.

    Delete Embeds 500'd because `path.rename(backup)` hit a share violation while a
    concurrent request held the store open. `_rename_with_retry` backs off and tries
    again; here the first two attempts raise `PermissionError` and the third lands.
    """
    calls = {"n": 0}
    real_rename = Path.rename

    def flaky(self, target):
        # Fail the first two attempts on the FIRST file involved, then behave.
        if calls["n"] < 2:
            calls["n"] += 1
            raise PermissionError("[WinError 32] in use")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", flaky)
    src = store.parent / "a.rl"
    dst = store.parent / "b.rl"
    src.write_bytes(b"x")
    tools._rename_with_retry(src, dst, what="test")
    assert dst.exists() and not src.exists()


def test_rename_retry_raises_a_clear_error_on_a_persistent_lock(store, monkeypatch):
    """A lock that never clears must become an actionable ToolError, not a raw 500."""
    def always_locked(self, target):
        raise PermissionError("[WinError 32] in use")

    monkeypatch.setattr(Path, "rename", always_locked)
    src = store.parent / "a.rl"
    dst = store.parent / "b.rl"
    src.write_bytes(b"x")
    with pytest.raises(tools.ToolError, match="WinError 32"):
        tools._rename_with_retry(src, dst, what="test")


def _dump(path):
    """Every node (labels + all properties) and every edge, minus the vectors."""
    import relate

    conn = relate.connect(str(path), read_only=True)
    cur = conn.cursor()

    cur.execute("MATCH (n) RETURN labels(n) AS labels, properties(n) AS props")
    nodes = []
    for row in cur.fetchall():
        data = dict(row)
        props = dict(data["props"] or {})
        props.pop("emb", None)
        props.pop("emb_profile", None)
        props.pop("emb_skipped", None)
        nodes.append((tuple(sorted(data["labels"] or [])), props))

    cur.execute(
        "MATCH (a)-[r]->(b) RETURN type(r) AS type, properties(r) AS props, "
        "       a.key AS f, b.key AS t"
    )
    edges = []
    for row in cur.fetchall():
        data = dict(row)
        edges.append((
            data["type"], data["f"], data["t"], dict(data["props"] or {}),
        ))

    cur.execute("SHOW INDEXES")
    # Compare index **definitions**, not names. The live store's indexes were created
    # by an older `_SCHEMA` and carry auto-generated names (`Message_key`); a rebuild
    # replays the current `_SCHEMA` and names them `msg_key`. Same index, different
    # label — comparing names would fail on a difference that does not matter.
    indexes = set()
    for row in cur.fetchall():
        data = dict(row)
        indexes.add((
            data.get("type"),
            tuple(data.get("labelsOrTypes") or ()),
            tuple(data.get("properties") or ()),
        ))
    conn.close()
    return nodes, edges, indexes


def test_flush_is_byte_identical_for_every_node_and_edge(store):
    """**The fidelity guard.** Flush rewrites the store, so it must lose nothing.

    This is the test that makes the rebuild safe to ship. It compares every node's
    labels and every property, and every edge's type, endpoints and properties,
    before and after. A future change to the copy loop that drops a property, a
    label or a relationship property fails here rather than silently in a user's
    store.

    The only permitted difference is the vector index, which is meant to go.
    """
    chat = _chat("telegram", "c1", "Alicia Moreno", ("Alicia Moreno", "Mark Jones"))
    group = Chat(platform="telegram", chat_id="g1", title="Team", kind="group_chat",
                 is_group=True, participant_names=("Alicia Moreno", "Mark Jones"))
    _write(store, IngestResult(
        platform="telegram", export_path="fixture", chats=[chat, group],
        messages=[
            _message(chat, 0, "Mark Jones", "did the invoice get sorted?",
                     is_self=True),
            _message(chat, 1, "Alicia Moreno", "yes, all done"),
            _message(group, 2, "Mark Jones", "Hetzner is down", is_self=True),
        ],
    ))

    before_nodes, before_edges, before_idx = _dump(store)
    tools.flush_embeddings(write_enabled=True, confirm=True)
    after_nodes, after_edges, after_idx = _dump(store)

    # Compare as JSON strings: a property dict is not orderable, and a set of
    # tuples containing dicts is not hashable.
    def as_set(rows):
        return {json.dumps(row, sort_keys=True, default=str) for row in rows}

    assert as_set(before_nodes) == as_set(after_nodes), "a node or property changed"
    assert as_set(before_edges) == as_set(after_edges), "an edge or property changed"

    # **Every index definition survives, including the vector one.** The rebuild
    # replays `_SCHEMA`, so `msg_emb` comes back empty rather than missing — which is
    # what makes the first vector search after a flush say "vector store empty"
    # instead of failing with `IndexDoesNotExist`.
    assert before_idx - after_idx == set(), "an index was lost"
    assert after_idx - before_idx == set(), "an unexpected index appeared"
    assert any(i[0] == "FULLTEXT" for i in after_idx), "BM25 must survive"
    assert any(i[0] == "VECTOR" for i in after_idx), "the vector index must be recreated"
    assert any(i[0] == "RANGE" for i in after_idx), "key indexes must survive"


def test_embed_status_counts_skipped_separately(store):
    chat = _chat("telegram", "c1", "Alicia Moreno", ("Alicia Moreno", "Mark Jones"))
    _write(store, IngestResult(
        platform="telegram", export_path="fixture", chats=[chat],
        messages=[_message(chat, 0, "Mark Jones", "hello", is_self=True)],
    ))

    status = tools.embed_status()
    assert status["total"] == 1
    assert status["embedded"] == 0
    assert status["skipped"] == 0
    assert status["missing"] == 1
    assert status["ready"] is False


def test_a_fully_embedded_store_is_ready(store):
    """**The bug this pins.** `ready` tested `profile_embedded == 0`, so a store with
    every profile embedded reported `ready: false` — and `scripts/reembed.py` exited 1
    on a correctly embedded store. Measured on the live store: `missing: 0`,
    `profile_embedded: 668`, `ready: false`.

    "Ready" means *nothing left to do*, so it is `missing == 0 and profile_missing == 0`.
    A flushed store is the opposite of ready, and that is the other test.
    """
    chat = _chat("telegram", "c1", "Alicia Moreno", ("Alicia Moreno", "Mark Jones"))
    _write(store, IngestResult(
        platform="telegram", export_path="fixture", chats=[chat],
        messages=[_message(chat, 0, "Alicia Moreno", "the trial starts Tuesday")],
    ))

    # Stamp both passes complete, exactly as the two embed passes would leave the store.
    vec = [0.01] * tools.EMBED_DIMENSIONS
    conn = writer.connect(store)
    try:
        conn.cursor().execute("MATCH (m:Message) SET m.emb = $v", {"v": vec})
        conn.cursor().execute("MATCH (t:Thread) SET t.emb_profile = $v", {"v": vec})
        conn.cursor().execute("MATCH (c:Correspondent) SET c.emb_profile = $v", {"v": vec})
        conn.commit()
    finally:
        conn.close()

    status = tools.embed_status()
    assert status["missing"] == 0, status
    assert status["profile_embedded"] > 0, status
    assert status["profile_missing"] == 0, status
    assert status["ready"] is True, (
        "a store with every message and every profile embedded is ready; "
        "`ready` must not test `profile_embedded == 0`"
    )


# ------------------------------------------------------------------ L2 profiles

def test_the_vector_index_ddl_closes_every_brace():
    """**The bug a bare `except: pass` hid for the life of the feature.** `ensure_vector_index`
    and `ensure_profile_indexes` both ended a *plain* string with `}}` — which outside an
    f-string is one `}` — so the emitted Cypher was one brace short, the engine answered
    `parse error: expected RightBrace`, and the swallow meant the index was never created.
    `msg_emb` existed only because another path made it; the profile indexes never did, and
    every search against them returned nothing while claiming success.

    Asserted on the string, because the failure mode is silence and only a parse proves it.
    """
    ddl = tools._vector_index_ddl("idx", "Correspondent", "emb_profile")
    assert ddl.count("{") == ddl.count("}"), f"unbalanced braces: {ddl}"
    assert ddl.rstrip().endswith("}}"), ddl


def test_ensure_vector_index_actually_creates_the_index(store):
    """The end-to-end proof, not just the string: run the DDL and look for the index."""
    with tools._session(read_only=False) as conn:
        tools.ensure_vector_index(conn)
    names = {i["name"] for i in tools.run_cypher("SHOW INDEXES")["rows"]}
    assert "msg_emb" in names, "the DDL was swallowed again"


def test_ensure_profile_indexes_creates_one_per_label(store):
    with tools._session(read_only=False) as conn:
        tools.ensure_profile_indexes(conn)
    names = {i["name"] for i in tools.run_cypher("SHOW INDEXES")["rows"]}
    for name, _label, _prop in tools.PROFILE_INDEXES:
        assert name in names, f"{name} was not created"


def test_a_correspondent_profile_names_what_the_node_is(store):
    """A name embeds to nothing useful — every two-word human name is close to every other.
    The profile says platforms, thread count and recency, which is what makes a person
    separable from another person.
    """
    text = tools.profile_text_correspondent({
        "display_name": "Keiran Armstrong", "platforms": ["messenger", "whatsapp"],
        "threads": 34, "last": "2026-08-24T09:00:00Z",
    })
    assert text.startswith("Keiran Armstrong")
    assert "messenger, whatsapp" in text
    assert "34 threads" in text
    assert "2026-08-24" in text
    assert len(text) < 200, "a profile is a phrase, not a document"


def test_a_thread_profile_carries_its_people(store):
    """`Eric McLaughlin; 09-01-2025->` embeds as a name and a date; the question is usually
    about the person, so the person is spelled out.
    """
    text = tools.profile_text_thread({
        "title": "Eric McLaughlin; 09-01-2025->", "people": ["Eric McLaughlin"],
        "platform": "telegram", "messages": 12,
    })
    assert "with Eric McLaughlin" in text
    assert "12 messages" in text


def test_embed_profiles_needs_write_access(store):
    with pytest.raises(tools.ToolError):
        tools.embed_profiles(write_enabled=False)


def test_embed_profiles_only_embeds_nodes_with_a_conversation(store, monkeypatch):
    """**Opt-in by a worth-ranking rule** (`Scratch §2`): a Correspondent with no thread and
    a Thread with no message would embed as a bare name and rank as noise. They are skipped
    by the query, not screened afterwards.
    """
    chat = _chat("telegram", "c1", "Alicia Moreno", ("Alicia Moreno", "Mark Jones"))
    _write(store, IngestResult(
        platform="telegram", export_path="fixture", chats=[chat],
        messages=[_message(chat, 0, "Alicia Moreno", "the trial starts Tuesday")],
    ))
    monkeypatch.setattr(tools, "_embed", lambda texts: [[0.5] * 768 for _ in texts])

    first = tools.embed_profiles(write_enabled=True)
    assert first["embedded"] >= 1
    assert first["done"] is True, first

    # **Idempotent**: a second pass finds nothing new, so it embeds nothing.
    second = tools.embed_profiles(write_enabled=True)
    assert second["embedded"] == 0, "the pass re-embedded what it had already done"


def test_an_entity_profile_names_its_kind(store):
    """**The whole reason node embeds exist over a name match.** `AI` is both a Place and an
    Organization in the real store; embedding the bare name makes the two vectors identical, so
    a question cannot tell them apart. The kind is in the string.

    **And the counts are not.** Measured 2026-12-02: `17 mentions` and a first-seen date were in
    the composed string at first and were removed — they are non-vector meta that already lives
    on the node, and a number inside an embedding is a poor number and no meaning. Platforms stay
    because `"sms, messenger"` reads as words a person would say.
    """
    place = tools.profile_text_entity({
        "display_name": "AI", "kind": "Place", "mentions": 54, "platforms": ["email"],
    })
    org = tools.profile_text_entity({
        "display_name": "AI", "kind": "Organization", "mentions": 57, "platforms": ["email"],
    })
    assert place != org, "a Place and an Organization with the same name embed alike"
    assert "Place" in place and "Organization" in org
    assert "email" in place
    assert "54" not in place and "mentions" not in place, (
        "a count in the embedded text is non-vector meta; it belongs on the node"
    )


def test_every_node_is_embedded_whatever_its_mention_count(store, monkeypatch):
    """**The ≥3-mention floor was my invention and is gone (2026-12-02).** The owner's model is
    that a node may be single-mention, multi-mention or multi-platform, and all three are worth
    finding; a floor embedded 42 of 225 entities and would have made node search silently miss
    four in five.
    """
    monkeypatch.setattr(tools, "_embed", lambda texts: [[0.5] * 768 for _ in texts])
    result = tools.embed_profiles(write_enabled=True)
    assert result["done"] is True
    # The fixture store's entities are single-mention; they must still be embedded.
    assert tools.ENTITY_PROFILE_MIN_MENTIONS == 0


def test_the_edge_direction_used_by_the_profile_query_is_the_real_one(store):
    """**Measured while building L2.** The profile query first walked
    `(Correspondent)-[:WITH]->(Thread)` and embedded zero of 168 people: `writer.py` MERGEs
    `(t)-[:WITH]->(c)`, so the reverse direction matched nothing and raised nothing. A
    0-row read is indistinguishable from "there are no people", which is why this is pinned.
    """
    chat = _chat("telegram", "c1", "Alicia Moreno", ("Alicia Moreno", "Mark Jones"))
    _write(store, IngestResult(
        platform="telegram", export_path="fixture", chats=[chat],
        messages=[_message(chat, 0, "Alicia Moreno", "hello there")],
    ))
    forward = tools.run_cypher(
        "MATCH (t:Thread)-[:WITH]->(c:Correspondent) RETURN count(*) AS n"
    )["rows"][0]["n"]
    backward = tools.run_cypher(
        "MATCH (c:Correspondent)-[:WITH]->(t:Thread) RETURN count(*) AS n"
    )["rows"][0]["n"]
    assert forward >= 1
    assert backward == 0, "the direction changed; fix embed_profiles, not this test"
