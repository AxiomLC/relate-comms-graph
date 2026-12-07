"""The template map — every query runs, and no template repeats a known mistake.

**Why a test file for data rather than code.** A template is a Cypher string, so a typo in one
is not a type error: it returns zero rows and raises nothing. The only way to know a template
works is to run it. These tests run against the fixture store, which has the same schema as the
real one.

The lint tests at the bottom are the valuable ones. They encode mistakes that were made on the
live store and cost real turns — a template cannot regress to a `key` match or a single-token
`:MENTIONS` binding without a test failing.
"""
from __future__ import annotations

import re

import pytest

from relate_comms import query
from relate_comms import templates as tpl
from relate_comms import tools


# ------------------------------------------------------------------ structure

def test_every_template_has_the_fields_the_runner_needs():
    for entry in tpl.TEMPLATES:
        assert entry["id"], "a template without an id cannot be selected"
        assert entry.get("about"), f"{entry['id']}: no `about`, so it cannot be routed to"
        assert entry.get("cypher"), f"{entry['id']}: no query"
        assert re.match(r"^[a-z][a-z0-9_]*$", entry["id"]), f"{entry['id']}: bad id shape"


def test_template_ids_are_unique():
    ids = [t["id"] for t in tpl.TEMPLATES]
    assert len(ids) == len(set(ids))


def test_the_map_is_eight():
    """**20 → 6 → 7 → 8.** The six demo shapes (`SCRATCH-template-scheme` §7), plus
    `bridged_threads_h` (§9) — the one template that proves a two-hop join no single-index
    search can do — plus `entity_neighbours` (2026-12-04): "which product is 2 hops from
    ABC Corp?" had no template, and the model answered from `search_vector` rows that rank
    messages, not relationships. The count is asserted so a re-add is a decision made in a
    test, not a drift.
    """
    assert len(tpl.TEMPLATES) == 8
    assert set(tpl.TEMPLATE_BY_ID) == {
        "who_topic_h", "entity_topic_h", "messages_topic_h",
        "merged_people", "entity_alongside", "silent_people",
        "bridged_threads_h", "entity_neighbours",
    }
    # The retired ids must not linger — a stale id is a bench label that can never pass.
    for gone in (
        "find_person", "find_entity", "threads_with_person", "messages_with_person",
        "messages_between", "thread_detail", "thread_entities", "person_entities",
        "unanswered_threads", "entity_mentions", "entities_alongside", "bridge_entities",
        "hybrid_messages", "hybrid_entities", "hybrid_with_subject",
        "merged_nodes_near_entity", "merged_correspondents", "drifted_contacts",
        "search_body", "attachment_threads",
    ):
        assert gone not in tpl.TEMPLATE_BY_ID, f"{gone} was meant to be removed"


def test_every_about_is_a_short_tag():
    """`about` goes into the tool schema on every turn, so it is written for matching:
    a noun phrase, no article, no verb, ≤ 40 chars. Prose here is the single largest cost
    in the `-auto-` budget.
    """
    for entry in tpl.TEMPLATES:
        about = entry["about"]
        assert len(about) <= 40, f"{entry['id']}: {len(about)} chars: {about!r}"
        assert about[0].islower(), f"{entry['id']}: starts with an article: {about!r}"


def test_no_two_templates_share_a_tag():
    """Two entries that read alike are one entry with two names — the model cannot choose
    between them, it guesses."""
    tags = [t["about"] for t in tpl.TEMPLATES]
    assert len(tags) == len(set(tags))


# **`name` and `query` are alias-free slots**; the runner binds what the template declares and
# nothing more. The check is therefore per-template, not "every slot name appears globally".
_SLOT_ALIASES = {"name": "name", "query": "query"}


def test_every_declared_slot_appears_in_the_cypher():
    """A slot the query never uses is an argument the model fills for nothing."""
    for entry in tpl.TEMPLATES:
        for slot in (entry.get("slots") or {}):
            assert f"${slot}" in entry["cypher"], (
                f"{entry['id']}: slot {slot!r} is declared but ${slot} is not in the query"
            )


def test_a_runner_slot_is_never_declared():
    """**`$vec` is the runner's, not the model's.** `hybrid_messages` fuses a BM25 list with a
    vector list, and the vector is the embedding of the same `query` the model typed. A model
    cannot produce 768 floats, and a slot it cannot fill is an argument it fills with noise.
    """
    assert "$vec" in tpl.TEMPLATE_BY_ID["messages_topic_h"]["cypher"]
    for entry in tpl.TEMPLATES:
        assert "vec" not in (entry.get("slots") or {}), (
            f"{entry['id']}: declares `vec`; the runner binds it"
        )


def test_the_limit_slot_is_always_available():
    """Every template may use `$limit` — `run_cypher_template` always binds it."""
    for entry in tpl.TEMPLATES:
        if "$limit" in entry["cypher"]:
            assert "limit" not in (entry.get("slots") or {}), (
                f"{entry['id']}: declares `limit` as a slot; the runner owns it"
            )


def test_every_about_is_a_question_not_a_description():
    """**Measured.** The model's only decision is choosing between neighbours, so `about` has
    to read as the question being asked. A description ("returns nodes joined to...") is
    indistinguishable from the template next to it, and the choice stops being informative.
    """
    for entry in tpl.TEMPLATES:
        about = entry["about"].lower()
        assert not about.startswith(("returns", "gets", "finds", "queries", "selects")), (
            f"{entry['id']}: `about` describes the query, not the question: {about!r}"
        )


def test_about_text_is_distinguishable_between_templates():
    """Two templates with the same `about` are one template with two names."""
    seen: dict[str, str] = {}
    for entry in tpl.TEMPLATES:
        first = entry["about"].lower().split(",")[0].strip()
        assert first not in seen, (
            f"{entry['id']} and {seen[first]} both read {first!r} — "
            "the model cannot choose between them"
        )
        seen[first] = entry["id"]


# ------------------------------------------------------------------ the mistakes

def test_no_template_matches_by_key():
    """**The lint that matters.** Keys are `canon`-generated — `product:linked in` has a space,
    `person:bernard williams (441)` has a bracket — so a guessed key returns 0 rows and raises
    nothing. On 2026-11-30 a lookup by `key` silently found nothing while `display_name`
    found the row.

    A `{key: $param}` binding is allowed where the *user* supplied the key from a previous
    row (a thread); a hardcoded key literal never is.
    """
    for entry in tpl.TEMPLATES:
        cypher = entry["cypher"]
        assert not re.search(r"\{\s*key\s*:\s*['\"]", cypher), (
            f"{entry['id']}: hardcodes a key — it will return 0 rows silently"
        )
        # Every entity/person lookup must go through display_name.
        if "Correspondent" in cypher or any(lbl in cypher for lbl in ("Place", "Organization", "Product")):
            assert "display_name" in cypher or "key: $thread" in cypher, (
                f"{entry['id']}: matches an entity but not on display_name"
            )


def test_mentions_twice_in_one_pattern_is_allowed_and_works():
    """**Corrected 2026-11-30.** I first recorded this shape as broken and wrote a lint
    against it. It is not broken: `(p)<-[:MENTIONS]-(m)-[:MENTIONS]->(e)` returns LinkedIn's
    co-mentions correctly (Boberry, AI, Instagram). The 0 rows I saw came from a wrong *key*
    (`product:linkedin` instead of `product:linked in`), and I blamed the pattern.

    Kept as a test because the false belief is worth pinning: this pattern is legal, and a
    future reader should not “fix” a working template.
    """
    alongside = tpl.TEMPLATE_BY_ID["entity_alongside"]["cypher"]
    assert alongside.count("MENTIONS") == 2
    # The self-match guard is the thing that actually matters here.
    assert "a.key <> b.key" in alongside


def test_no_template_chains_through_attachment():
    """`Attachment` has no `:IN` edge — verified 0 rows on the live store. Two patterns off the
    Message, never `(a:Attachment)-[:IN]->(t:Thread)`.

    The check looks for `Attachment` appearing **before** a `:IN` edge in the same pattern,
    which is what the broken chain looked like. `attachment_threads` legitimately contains
    both a `:IN` edge and an `Attachment` label; they are on separate `MATCH` clauses.
    """
    for entry in tpl.TEMPLATES:
        cypher = entry["cypher"]
        chained = re.search(r"\(a:Attachment\)[^M]*-\[:IN\]-", cypher)
        assert not chained, (
            f"{entry['id']}: chains Attachment -> :IN, an edge that does not exist"
        )


def test_no_template_filters_by_the_platform_string():
    """`platforms` is the list; `platform` is one string and hides multi-platform rows.

    Verified on the live store: filtering Products by `platform` found 18, by `platforms`
    found 21. Three entities are invisible to the string.
    """
    for entry in tpl.TEMPLATES:
        assert "e.platform =" not in entry["cypher"], (
            f"{entry['id']}: filters entities by the platform string, not the list"
        )


# ------------------------------------------------------------------ normalisation

@pytest.mark.parametrize(
    "raw,expect",
    [
        ("LINKEDIN", "linkedin"),
        ("LinkedIn", "linkedin"),
        ("linked in", "linkedin"),
        ("  TELEGRAM ", "telegram"),
        ("whats_app", "whatsapp"),
    ],
)
def test_platform_slots_accept_any_case_or_spacing(raw, expect):
    assert tpl.normalise_platform(raw) == expect


def test_an_unknown_platform_is_none_not_a_guess():
    assert tpl.normalise_platform("myspace") is None
    assert tpl.normalise_platform("") is None
    assert tpl.normalise_platform(None) is None


def test_entity_slots_lower_case_and_trim_but_do_not_rewrite():
    """`adidas` must match `Adidas Samba` through CONTAINS; the store did the shortening, so
    the slot must not stem or expand — it would produce a term the store never wrote."""
    assert tpl.normalise_entity("  Adidas  ") == "adidas"
    assert tpl.normalise_entity("Eleanor") == "eleanor"
    assert tpl.normalise_entity("") is None


# ------------------------------------------------------------------ the runner

def test_an_unknown_template_names_the_alternatives():
    with pytest.raises(Exception) as caught:
        query.run_cypher_template("no_such_template")
    message = str(caught.value)
    assert "no_such_template" in message
    assert "who_topic_h" in message  # so the model can correct itself on the same turn


def test_a_missing_slot_names_the_slot_and_its_kind():
    with pytest.raises(Exception) as caught:
        query.run_cypher_template("who_topic_h", {})
    message = str(caught.value)
    assert "topic" in message
    assert "needs" in message


def test_an_undeclared_slot_is_refused_not_ignored():
    """A silently ignored argument is how a wrong answer looks like a right one."""
    with pytest.raises(Exception) as caught:
        query.run_cypher_template("who_topic_h", {"topic": "x", "limit": 5, "bogus": 1})
    assert "bogus" in str(caught.value)


def test_an_optional_date_coerces_to_empty_not_an_error():
    """**The new rule (SCRATCH §7).** `from`/`to` are filters; an absent date binds `""` and the
    template's Cypher skips the bound. `_coerce` must accept empty for a date, and for any slot
    the caller already decided is optional."""
    from relate_comms.query import _coerce

    assert _coerce("from", "date", "") == ""
    assert _coerce("from", "date", None) == ""
    # A non-empty date is still validated.
    assert _coerce("from", "date", "2026-06-01") == "2026-06-01"
    with pytest.raises(Exception):
        _coerce("from", "date", "last tuesday")
    # An optional person filter also tolerates empty; a required one is caught as "missing"
    # before `_coerce` is reached, so empty here simply means "anyone".
    assert _coerce("person", "person", "") == ""


def test_limit_cannot_exceed_top_n():
    """The answer pass has ~8k total; a 200-row result truncates the system prompt."""
    import inspect

    default = inspect.signature(query.run_cypher_template).parameters["limit"].default
    assert default == tpl.TOP_N
    assert tpl.TOP_N <= 10


def test_a_bad_date_is_refused_with_the_expected_format():
    """Repointed 2026-12-03 at `silent_people`, which carries the `since` date slot."""
    with pytest.raises(Exception) as caught:
        query.run_cypher_template(
            "silent_people", {"topic": "money", "since": "last tuesday"}
        )
    assert "YYYY-MM-DD" in str(caught.value)


def test_a_thread_slot_still_resolves_a_title_to_its_key(store):
    """**No shipped template has a `thread` slot now** — §7's questions are topic- or
    person-based, not thread-key-based. But `_require_thread` still runs before any template
    that declares one, so the resolution contract is pinned against the helper directly rather
    than through a template that no longer exists.

    The behaviour being kept: a title (`Eric McLaughlin; 09-01-2025->`) is turned into its key,
    because a model reading its own previous answer has the title, not the key, and a 0-row
    result from a title cannot be told apart from missing data.
    """
    from relate_comms.query import _require_thread

    key = tools.run_cypher("MATCH (t:Thread) RETURN t.key AS k, t.title AS t LIMIT 1")["rows"][0]
    assert _require_thread(key["t"], tools) == key["k"]
    # A real key passes through unchanged.
    assert _require_thread(key["k"], tools) == key["k"]


def test_an_unknown_thread_key_is_refused_with_an_example_key(store):
    """The generic miss, when the string is not a title either."""
    from relate_comms.query import _require_thread

    with pytest.raises(Exception) as caught:
        _require_thread("a ledger that has never been drawn", tools)
    message = str(caught.value)
    assert "no thread with key" in message
    assert "telegram:" in message or "email:" in message


def test_the_parser_accepts_every_labelled_form(store):
    """**The description-first id rule (`SCRATCH-template-scheme` §5).** A model may emit the
    full label, the bare `id(slots)`, or the plain id — all must resolve to `merged_people`.
    The id is the text after the *last* `:`, because the description itself can contain one.
    """
    fn = tools.REGISTRY["run_cypher_template"].fn
    for form in (
        "people on several platforms: merged_people(min_platforms)",
        "merged_people(min_platforms)",
        "merged_people",
    ):
        result = fn(template=form, min_platforms=1)
        assert result["template"] == "merged_people", form


def test_every_label_leads_with_the_description():
    """The enum a model reads puts the words first and the id last, per §5."""
    enum = tools.REGISTRY["run_cypher_template"].schema["parameters"]["properties"]["template"]["enum"]
    for label in enum:
        head, _, tail = str(label).partition(":")
        assert head and " " in head, f"{label!r} does not begin with a description"
        # The id is a snake_case token in the tail.
        assert any(
            tid in tail for tid in tpl.TEMPLATE_BY_ID
        ), f"{label!r} has no template id after the colon"


def test_every_hybrid_vector_leg_is_gated():
    """**The relevance hook — the floor AND corroboration (2026-12-07).** A vector `SEARCH`
    returns a score with no relevance floor. Two gates now exist, and every `VECTOR INDEX`
    leg must carry both:

    1. `WHERE ... >= $floor` — the *explicit* abstain hook. `$floor` is 0.0 by default (off),
       but keeping the clause is how a caller opts into a real cutoff; dropping it would
       silently ignore a `floor` a caller passed.
    2. The **corroboration** `WHERE 'words' IN legs OR ('meaning' IN legs AND best_rank = 1)` —
       the real default gate. Measured 2026-12-07 on nomic: vector ranks 2..N are noise and no
       absolute cosine separates real from noise, so a vector hit drives the hop only if it is
       the leg's top-1 or is also word-matched (`Embed_Debug.md` §6.4).
    """
    gated = 0
    for entry in tpl.TEMPLATES:
        cypher = entry["cypher"]
        legs = cypher.count("VECTOR INDEX")
        if not legs:
            continue
        gates = cypher.count(">= $floor")
        assert gates == legs, f"{entry['id']}: {legs} vector legs but {gates} gates"
        gated += 1
    assert gated >= 4, "the hybrid templates should exercise this"


def test_union_templates_corroborate_the_vector_leg():
    """**The corroboration gate on the set-union templates (2026-12-07).** `who_topic_h`,
    `entity_topic_h`, `silent_people` and `bridged_threads_h` union the legs and then
    `DISTINCT m`, so — unlike the RRF template — an ungated 200-deep vector window would dump
    its whole noise cloud into the hop (measured: a nonsense topic returned ten people). Each
    must keep a message only if it is word-matched OR is the vector leg's top-1.
    """
    for tid in ("who_topic_h", "entity_topic_h", "silent_people", "bridged_threads_h"):
        cypher = tpl.TEMPLATE_BY_ID[tid]["cypher"]
        assert cypher.count("'words' AS leg") == 1, f"{tid}: words leg must be tagged"
        assert cypher.count("'meaning' AS leg") == 1, f"{tid}: vector leg must be tagged"
        assert (
            "WHERE 'words' IN legs OR ('meaning' IN legs AND best_rank = 1)" in cypher
        ), f"{tid}: missing the corroboration gate"


def test_union_templates_run_against_a_vectorised_store(store):
    """The corroboration Cypher must actually execute, not just read correctly.

    Seeds a vector on every message (so the vector leg is live) and runs the four templates.
    The assertion is execution, not result content: the gate filters *which* rows survive, and a
    parse/sema error here would make every hybrid query fail in production while the static test
    above stayed green.
    """
    vec = [0.01] * 768
    with tools._session(read_only=False) as conn:
        conn.cursor().execute(
            "MATCH (m:Message) SET m.emb = $v", {"v": vec}
        )
        conn.commit()

    for tid, slots in (
        ("who_topic_h", {"topic": "kensington"}),
        ("entity_topic_h", {"topic": "kensington"}),
        ("silent_people", {"topic": "kensington", "since": "2000-01-01"}),
        ("bridged_threads_h", {"entity": "Kensington", "topic": "invoice"}),
    ):
        result = query.run_cypher_template(tid, slots)
        assert isinstance(result["rows"], list), f"{tid} did not return rows"


def test_the_floor_is_bound_and_not_echoed(store):
    """The runner binds `$floor` (it is a runner slot, never a model argument) and it must not
    appear in the slots echoed back — it is not something the model passed.

    **0.0 by default since 2026-12-07.** The 0.75 cut was measured to fail: after task prefixes
    the real and noise bands overlap (real 0.658–0.736, noise 0.593–0.711), so no single cosine
    separates them (`Embed_Debug.md` §2). The gate is off; relevance comes from the fusion rank.
    A caller may still pass `floor` explicitly for an abstain path.
    """
    assert "floor" in query._RUNNER_BOUND
    from relate_comms import templates as t

    assert t.VECTOR_FLOOR == 0.0  # off by default — bands overlap, 0.75 retired 2026-12-07
    assert "floor" not in t.TEMPLATE_BY_ID["messages_topic_h"]["slots"]


def test_min_platforms_below_one_is_refused():
    """**Measured 2026-12-01.** `min_platforms: 0` returned ten arbitrary people — every
    correspondent spans `>= 0` platforms — and the model read them as the answer to a question
    about spanning platforms. `merged_people` takes the slot again, so the guard is live."""
    for bad in (0, -3):
        with pytest.raises(Exception) as caught:
            query.run_cypher_template("merged_people", {"min_platforms": bad})
        assert "2 or more" in str(caught.value) or "platforms" in str(caught.value)


# ------------------------------------------------------------------ entity_neighbours

def test_entity_neighbours_finds_products_sharing_threads(store):
    """**Measured 2026-12-04, the ABC Corp turn.** "Which product is 2 hops from ABC Corp?"
    had no template: the model (not cypher-capable) spent its round on `search_vector`,
    which ranks *messages*, and answered from nothing. The relationship the user was
    pointing at is structural — two entities whose threads overlap — and only Cypher
    walks it. On the fixture store the measured pair is Kensington (Place, in both
    messages) and Grafana (Product, in the invoice message).
    """
    result = query.run_cypher_template("entity_neighbours", {"entity": "Kensington"})
    rows = result["rows"]
    assert isinstance(rows, list)
    assert any("Grafana" in str(r.get("entity")) for r in rows), rows
    for row in rows:
        assert row.get("entity")
        assert row.get("key")
        assert row.get("kind") in ("Place", "Organization", "Product")
        assert row.get("shared") >= 1
        assert row.get("threads") >= 1


def test_entity_neighbours_never_returns_the_anchor_itself(store):
    """`other <> anchor` is the self-match guard — without it the top row is always the
    thing you asked about, ranked first by its own mentions."""
    result = query.run_cypher_template("entity_neighbours", {"entity": "Kensington"})
    for row in result["rows"]:
        assert "kensington" not in str(row.get("entity", "")).lower(), row


# ------------------------------------------------------------------ hybrid

def test_hybrid_fuses_two_legs_with_rrf():
    """**The statement, not the plumbing.** The shape is the 1.5.0 guide's: two `CALL ()`
    branches each number themselves by `collect` + `UNWIND range`, and the outer `sum`
    fuses them. Asserted statically because the fixture store has no vectors, and the
    property that matters is structural: both legs are numbered, and both ranks are returned.
    """
    cypher = tpl.TEMPLATE_BY_ID["messages_topic_h"]["cypher"]
    assert cypher.count("SEARCH m IN") == 2, "both legs must search"
    assert "FULLTEXT INDEX" in cypher and "VECTOR INDEX" in cypher
    assert "sum(1.0 / (60 + rank))" in cypher, "fusion must be reciprocal-rank, not score"
    assert "collect(leg) AS legs" in cypher, (
        "which leg found a row is the evidence that fusion did anything"
    )


def test_hybrid_binds_the_vector_from_the_query(store, monkeypatch):
    """The model supplies one string; the runner supplies the embedding.

    `_embed` is replaced because the fixture store has no Ollama and no vectors — the
    question here is *plumbing*, and a real embed call would test the model, not this code.
    """
    monkeypatch.setattr(query, "_embed_query", lambda text: [0.1, 0.2, 0.3])
    captured = {}

    def fake_run(cypher, params, **kwargs):
        captured.update(params)
        return {"rows": [], "count": 0}

    monkeypatch.setattr(tools, "run_cypher", fake_run)
    query.run_cypher_template("messages_topic_h", {"topic": "car service"})

    assert captured["topic"] == "car service", "case preserved: an embedding sees it"
    assert captured["vec"] == [0.1, 0.2, 0.3]
    assert captured["limit"] == tpl.TOP_N


def test_hybrid_refuses_an_empty_topic():
    with pytest.raises(Exception) as caught:
        query.run_cypher_template("messages_topic_h", {"topic": "   "})
    assert "topic" in str(caught.value)


def test_hybrid_says_so_when_the_store_has_no_vectors(store):
    """An empty vector index returns nothing and says nothing — the exact trap a template
    exists to prevent. The refusal names the fix.
    """
    with pytest.raises(Exception) as caught:
        query.run_cypher_template("messages_topic_h", {"topic": "car service"})
    assert "embeds" in str(caught.value)


# ------------------------------------------------------------------ fuzzy names


def _seed_person(store, name: str) -> None:
    """One correspondent with one message, written the same way the ingest does.

    Local rather than imported from `test_search.py`: a helper shared across test files is a
    hidden dependency between them, and this needs three fields.
    """
    import datetime as _dt

    from relate_comms import writer
    from relate_comms.schema import Chat, IngestResult, Message, make_key

    chat = Chat(platform="telegram", chat_id="c1", title=name, kind="personal_chat",
                is_group=False, participant_names=(name, "Mark Jones"))
    message = Message(
        key=make_key("telegram", "c1", "m001"), platform="telegram", chat_id="c1",
        message_id="m001", ts_utc=_dt.datetime(2026, 1, 1, 12, tzinfo=_dt.timezone.utc),
        sender_name=name, sender_id=None, body="see you Tuesday", reply_to=None,
        has_attachments=False, is_self=False, raw_kind="text",
    )
    result = IngestResult(platform="telegram", export_path="fixture",
                          chats=[chat], messages=[message])
    conn = writer.connect(store)
    try:
        writer.write(conn, result)
        writer.write_correspondents(conn, result)
    finally:
        conn.close()


def test_a_misspelt_person_is_resolved_not_silently_empty(store):
    """**The gap in goal 2.** Measured 2026-12-02: `find_person 'Sofya'` returned 0 rows *and
    no error*, which a small model reads as "that person does not exist". The resolver now
    falls back to a full-text `~1` term, binds the real spelling, and the template returns rows.
    """
    _seed_person(store, "Callum Martinez")

    result = query.run_cypher_template("entity_alongside", {"person_a": "Callum Martnez", "person_b": "Mark Jones"})
    # The *binding* is the assertion; row count depends on co-mentions the fixture may lack.
    # **Bound lower-cased**, because every template compares `toLower(display_name) CONTAINS`.
    # Returning the pretty spelling was tried and was a 0-row result.
    assert result["slots"]["person_a"] == "callum martinez"


def test_a_nickname_finds_the_full_name_in_the_store(store):
    """**`larry` → `lawrence`, which `~1` can never reach (four edits apart).**

    `canon.NICKNAMES` has held this table since ingest existed — it folds `Larry Smith` into
    `person:lawrence smith` at write time — but `query.py` never imported `canon`, so a *user*
    typing the short form found nothing. Measured 2026-12-02 on a seeded store: the slot now
    resolves and the template returns the row.
    """
    _seed_person(store, "Lawrence Gibbs")

    result = query.run_cypher_template("entity_alongside", {"person_a": "Larry", "person_b": "Mark Jones"})
    assert result["slots"]["person_a"] == "lawrence gibbs"


def test_the_full_name_also_finds_a_nickname_record(store):
    """The reverse direction: the store may have been written from an export that used the
    short form, so typing the long one must still match."""
    _seed_person(store, "Bob Marley")

    # `bob` is the stored spelling; `Robert` folds to it through the nickname table.
    from relate_comms import canon

    assert canon.NICKNAMES.get("bob") == "robert"
    result = query.run_cypher_template("entity_alongside", {"person_a": "Robert", "person_b": "Mark Jones"})
    assert "bob" in result["slots"]["person_a"]


def test_a_nickname_never_binds_a_different_person(store):
    """**The worst failure shape: a confident wrong name.**

    Measured 2026-12-02. Typing `Margaret` expanded to the nicknames that fold into it
    (`meg`, `peg`, `maggie`) and `CONTAINS 'meg'` matched **`Megan Owen`** — a different
    person. The template then returned 0 rows for a name the store did hold, and nothing in the
    result said why. A nickname candidate must match a whole word.
    """
    _seed_person(store, "Margaret Lynch")
    _seed_person(store, "Megan Owen")

    result = query.run_cypher_template("entity_alongside", {"person_a": "Margaret", "person_b": "Mark Jones"})
    bound = result["slots"]["person_a"]
    assert "margaret" in bound, f"Margaret resolved to {bound!r} — a different person"


def test_an_unresolvable_name_is_refused_not_zero_rows(store):
    """0 rows is indistinguishable from a mistake, so a name that is nothing like anything
    in the store raises, and says what to do instead."""
    _seed_person(store, "Callum Martinez")

    with pytest.raises(Exception) as caught:
        query.run_cypher_template("entity_alongside", {"person_a": "Zzqxv Plmb", "person_b": "Mark Jones"})
    message = str(caught.value)
    assert "not even approximately" in message
    assert "Viewer" in message, "the refusal must say where the real spelling comes from"


def test_an_exact_name_is_never_rewritten_by_the_fuzzy_pass(store):
    """The fuzzy fallback only runs after the literal match failed — an exact name must bind
    its own spelling and must not be spent on a full-text query."""
    _seed_person(store, "Callum Martinez")

    result = query.run_cypher_template("entity_alongside", {"person_a": "Callum Martinez", "person_b": "Mark Jones"})
    assert result["slots"]["person_a"] == "callum martinez"


def test_a_name_too_short_to_fuzz_passes_through_unchanged(store):
    """A token with no letters, or a query-ish one, is not worth an index build and a search.
    It keeps the plain CONTAINS contract."""
    from relate_comms import query as q

    assert q._FUZZY_SAFE.match("a") is not None
    assert q._FUZZY_SAFE.match("+44 7911") is None
    assert q._FUZZY_SAFE.match("*wild") is None


def test_the_result_carries_the_template_that_produced_it():
    """The Viewer label and the trace row both need to say which template ran."""
    result = query.list_templates()
    assert result["count"] == len(tpl.TEMPLATES)
    assert result["limit"] == tpl.TOP_N
    for entry in result["templates"]:
        assert set(entry) == {"id", "about", "slots"}
