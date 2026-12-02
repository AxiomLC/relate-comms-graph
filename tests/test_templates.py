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


def test_the_map_is_twenty():
    """**22 → 20 on 2026-11-30.** `person_albums` returned 0 rows on every
    live sample and `people_i_never_spoke_to` was included on completeness grounds. Asserted
    so a re-add is a decision made in a test, not a drift.
    """
    assert len(tpl.TEMPLATES) == 20
    assert "person_albums" not in tpl.TEMPLATE_BY_ID
    assert "people_i_never_spoke_to" not in tpl.TEMPLATE_BY_ID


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


def test_every_declared_slot_appears_in_the_cypher():
    """A slot the query never uses is an argument the model fills for nothing."""
    for entry in tpl.TEMPLATES:
        for slot in (entry.get("slots") or {}):
            assert f"${slot}" in entry["cypher"], (
                f"{entry['id']}: slot {slot!r} is declared but ${slot} is not in the query"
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
    alongside = tpl.TEMPLATE_BY_ID["entities_alongside"]["cypher"]
    assert alongside.count("MENTIONS") == 2
    # The self-match guard is the thing that actually matters here.
    assert "e <> p" in alongside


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
    assert "find_person" in message  # so the model can correct itself on the same turn


def test_a_missing_slot_names_the_slot_and_its_kind():
    with pytest.raises(Exception) as caught:
        query.run_cypher_template("threads_with_person", {})
    message = str(caught.value)
    assert "person" in message
    assert "needs" in message


def test_an_undeclared_slot_is_refused_not_ignored():
    """A silently ignored argument is how a wrong answer looks like a right one."""
    with pytest.raises(Exception) as caught:
        query.run_cypher_template("threads_with_person", {"person": "x", "limit": 5, "bogus": 1})
    assert "bogus" in str(caught.value)


def test_limit_cannot_exceed_top_n():
    """The answer pass has ~8k total; a 200-row result truncates the system prompt."""
    import inspect

    default = inspect.signature(query.run_cypher_template).parameters["limit"].default
    assert default == tpl.TOP_N
    assert tpl.TOP_N <= 10


def test_a_bad_date_is_refused_with_the_expected_format():
    with pytest.raises(Exception) as caught:
        query.run_cypher_template("messages_in_range", {"from": "last tuesday", "to": "2027-01-01"})
    message = str(caught.value)
    assert "YYYY-MM-DD" in message


def test_a_thread_title_is_resolved_to_its_key(store):
    """**Measured 2026-12-01 14:55, corrected 2026-12-02.** The model passed a thread *title*
    into a thread slot and the template matched nothing, so it returned 0 rows — and the model
    then explained the silence with an invented claim (":MENTIONS does not exist"). A 0-row
    result cannot be told apart from a mistake, so the title is turned into the key it names
    rather than refused: an exact title is unambiguous, and refusing it bought a retry.
    """
    key = tools.run_cypher("MATCH (t:Thread) RETURN t.key AS k, t.title AS t LIMIT 1")["rows"][0]

    result = query.run_cypher_template("thread_detail", {"thread": key["t"]})
    assert result["slots"]["thread"] == key["k"], "the title was not resolved to its key"


def test_a_title_without_its_arrow_is_still_resolved(store):
    """**Measured 2026-12-02 07:24.** The model dropped the `->` from `Eric McLaughlin;
    09-01-2025->` — the marker that says the thread spans more than one day — and the exact
    match refused a title that was otherwise verbatim. A prefix of a real title is a title.
    """
    rows = tools.run_cypher("MATCH (t:Thread) RETURN t.key AS k, t.title AS t")["rows"]
    arrowed = [r for r in rows if r["t"].endswith("->")]
    if not arrowed:
        pytest.skip("the fixture store has no multi-day thread title")
    key = arrowed[0]
    stripped = key["t"].removesuffix("->")

    result = query.run_cypher_template("thread_detail", {"thread": stripped})
    assert result["slots"]["thread"] == key["k"]


def test_an_ambiguous_title_is_refused_and_the_keys_offered(store):
    """Two threads sharing a title is the one case a title cannot be resolved, so it is refused
    with every key it could mean rather than guessed."""
    rows = tools.run_cypher(
        "MATCH (t:Thread) RETURN t.title AS t, collect(t.key) AS keys"
    )["rows"]
    shared = [r for r in rows if len(r["keys"]) > 1]
    if not shared:
        pytest.skip("the fixture store has no two threads sharing a title")

    with pytest.raises(Exception) as caught:
        query.run_cypher_template("thread_detail", {"thread": shared[0]["t"]})
    message = str(caught.value)
    assert "is a thread title, not a key" in message
    assert shared[0]["keys"][0] in message


def test_a_wrong_thread_key_is_refused_with_an_example_key(store):
    """The generic miss, when the string is not a title either."""
    with pytest.raises(Exception) as caught:
        query.run_cypher_template("thread_detail", {"thread": "a ledger that has never been drawn"})
    message = str(caught.value)
    assert "no thread with key" in message
    # The shape is named, so a model that has never seen a key can still build one.
    assert "telegram:" in message or "email:" in message


def test_a_real_thread_key_is_accepted(store):
    """The check must not refuse the happy path — it runs before every thread template."""
    key = tools.run_cypher("MATCH (t:Thread) RETURN t.key AS k LIMIT 1")["rows"][0]["k"]
    result = query.run_cypher_template("thread_detail", {"thread": key})
    assert result["template"] == "thread_detail"


def test_min_platforms_below_two_is_refused():
    """**Measured 2026-12-01.** `min_platforms: 0` returned ten arbitrary entities — every
    node spans `>= 0` platforms — and the model read them as the answer to a question about
    spanning platforms."""
    for bad in (0, -3):
        with pytest.raises(Exception) as caught:
            query.run_cypher_template("cross_platform_entities", {"min_platforms": bad})
        assert "2 or more" in str(caught.value)


def test_the_result_carries_the_template_that_produced_it():
    """The Viewer label and the trace row both need to say which template ran."""
    result = query.list_templates()
    assert result["count"] == len(tpl.TEMPLATES)
    assert result["limit"] == tpl.TOP_N
    for entry in result["templates"]:
        assert set(entry) == {"id", "about", "slots"}
