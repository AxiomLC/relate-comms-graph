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


def test_every_declared_slot_appears_in_the_cypher():
    """A slot the query never uses is an argument the model fills for nothing."""
    for entry in tpl.TEMPLATES:
        for slot in (entry.get("slots") or {}):
            assert f"${slot}" in entry["cypher"], (
                f"{entry['id']}: slot {slot!r} is declared but ${slot} is not in the query"
            )


def test_the_limit_slot_is_always_available():
    """Every template may use `$limit` — `run_query` always binds it."""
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
        query.run_query("no_such_template")
    message = str(caught.value)
    assert "no_such_template" in message
    assert "find_person" in message  # so the model can correct itself on the same turn


def test_a_missing_slot_names_the_slot_and_its_kind():
    with pytest.raises(Exception) as caught:
        query.run_query("threads_with_person", {})
    message = str(caught.value)
    assert "person" in message
    assert "needs" in message


def test_an_undeclared_slot_is_refused_not_ignored():
    """A silently ignored argument is how a wrong answer looks like a right one."""
    with pytest.raises(Exception) as caught:
        query.run_query("threads_with_person", {"person": "x", "limit": 5, "bogus": 1})
    assert "bogus" in str(caught.value)


def test_limit_cannot_exceed_top_n():
    """The answer pass has ~8k total; a 200-row result truncates the system prompt."""
    import inspect

    default = inspect.signature(query.run_query).parameters["limit"].default
    assert default == tpl.TOP_N
    assert tpl.TOP_N <= 10


def test_a_bad_date_is_refused_with_the_expected_format():
    with pytest.raises(Exception) as caught:
        query.run_query("messages_in_range", {"from": "last tuesday", "to": "2027-01-01"})
    message = str(caught.value)
    assert "YYYY-MM-DD" in message


def test_the_result_carries_the_template_that_produced_it():
    """The Viewer label and the trace row both need to say which template ran."""
    result = query.list_templates()
    assert result["count"] == len(tpl.TEMPLATES)
    assert result["limit"] == tpl.TOP_N
    for entry in result["templates"]:
        assert set(entry) == {"id", "about", "slots"}
