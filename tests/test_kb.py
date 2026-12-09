"""The Knowledge Base tool — stats plus app documentation, in one call.

The shape is the point: a model asked "how many messages do I have" reads `stats` and
ignores the sections; a model asked "how do I export my LinkedIn" reads the sections and
ignores the stats. One call answers either, so the chat prompt never carries the spec.

Two things these tests pin, both of which would fail silently:

1. **The index carries no documents.** If `index()` leaked `doc`, every stats question
   would pay for 14 documents and `_for_model()` would truncate the result at 4,000 chars
   — the model would then be reading a cut-off spec instead of a count.
2. **Every document fits the budget.** A `doc` over ~1,000 chars is silently shortened by
   the chat's serialiser, and a shortened doc is worse than a short one.
"""
from __future__ import annotations

import pytest

from relate_comms import kb, tools

# The chat serialises a tool result at 4,000 chars and states that it truncated. A single
# document must fit well inside that, or the model reads half an answer.
DOC_BUDGET = kb.DOC_BUDGET


def test_the_index_carries_no_documents():
    """A stats question must not pay for the whole spec."""
    for entry in kb.index():
        assert set(entry) == {"id", "title", "gist"}
        assert "doc" not in entry


def test_every_section_has_a_unique_non_empty_id():
    ids = [s["id"] for s in kb.SECTIONS]
    assert len(ids) == len(set(ids))
    assert all(i.strip() for i in ids)


def test_every_document_fits_the_budget():
    """Over budget means the chat silently truncates it mid-sentence."""
    for entry in kb.SECTIONS:
        assert len(entry["doc"]) <= kb.DOC_BUDGET, (
            f"{entry['id']} is {len(entry['doc'])} chars, over the {kb.DOC_BUDGET} budget"
        )


def test_every_section_has_a_title_and_a_gist():
    for entry in kb.SECTIONS:
        assert entry["title"].strip()
        assert entry["gist"].strip()
        # A gist is one line — a second line means it is a document in disguise.
        assert "\n" not in entry["gist"]


def test_section_returns_one_document():
    found = kb.section("linkedin-export")
    assert found["id"] == "linkedin-export"
    assert "doc" in found
    assert "LinkedIn" in found["doc"]


def test_section_is_case_and_space_insensitive():
    """A model that writes `LinkedIn-Export` must not get an error."""
    assert kb.section("  LinkedIn-Export  ")["id"] == "linkedin-export"


def test_an_unknown_section_lists_the_known_ones():
    """The error has to be actionable — the model retries with an id it was given."""
    with pytest.raises(tools.ToolError) as caught:
        kb.section("how-do-i-export")

    message = str(caught.value)
    assert "no KB section" in message
    assert "linkedin-export" in message


def test_kb_returns_stats_and_the_index(store):
    """The default call: live stats, the section index, and a version stamp."""
    payload = kb.kb()

    # The conftest `store` fixture is the three-message WhatsApp chat.
    assert payload["stats"]["messages"] == 3
    assert payload["stats"]["as_of"].endswith("Z")
    assert payload["app_version"] == kb.APP_VERSION
    assert payload["app_spec_date"] == kb.APP_SPEC_DATE
    assert len(payload["app_sections"]) == len(kb.SECTIONS)
    assert all("doc" not in s for s in payload["app_sections"])


def test_kb_with_a_section_returns_exactly_that_one(store):
    payload = kb.kb("privacy")

    assert len(payload["app_sections"]) == 1
    assert payload["app_sections"][0]["id"] == "privacy"
    assert "doc" in payload["app_sections"][0]
    # Stats are still there — the call is one payload, not a mode switch.
    assert payload["stats"]["messages"] == 3


def test_the_tool_wrapper_is_registered_and_read_only():
    """`kb` is the tool name; `evidence_counts` stays the (internal) stats implementation —
    a function the KB and UI call, **not** a registered tool (2026-12-07)."""
    assert "kb" in tools.REGISTRY
    assert tools.REGISTRY["kb"].access is tools.Access.READ
    # Kept as a function, deliberately off the tool surface.
    assert hasattr(tools, "evidence_counts")
    assert "evidence_counts" not in tools.REGISTRY

    result = tools.kb()
    assert result["stats"]["messages"] >= 0
    assert result["app_sections"]


def test_the_tool_schema_takes_a_query_not_an_id_enum():
    """**`query` is the argument now; `section` is the fallback.**

    Measured 2026-12-08: even with all 19 ids enumerated, a 4B asked "how do I turn on
    embeddings" picked a section whose doc merely contains "search" and invented a settings
    toggle. Enumerating ids gave it more to guess between. BM25 over the docs routes without
    the model choosing, so the schema asks for the question.
    """
    schema = tools.REGISTRY["kb"].schema
    props = schema["parameters"]["properties"]
    assert set(props) == {"query", "section"}
    assert schema["parameters"]["required"] == []
    assert "own words" in props["query"]["description"]


def test_a_query_returns_the_matching_sections_with_their_docs():
    """The behaviour the schema exists for: ask in words, get the right docs whole."""
    result = tools.kb(query="how do I turn on embeddings so search by meaning works?")

    assert result["match_count"] >= 1
    ids = [s["id"] for s in result["app_sections"]]
    assert ids[0] == "ingest", ids
    assert all(s.get("doc") for s in result["app_sections"])


def test_a_query_that_matches_nothing_says_so():
    """No nearest-guess. A wrong section is what produced the invented answer."""
    result = tools.kb(query="zzzz qqqq wwww")
    assert result["match_count"] == 0
    assert result.get("note")
    assert result["app_sections"], "the index is still offered"


def test_the_vectors_section_names_every_profile_index():
    """**The gap this section closes.** `graph-schema` — the doc an agent is told to read
    before writing Cypher — contained no mention of `vector`, `SEARCH`, `index` or
    `emb_profile` at all. So an agent that followed the instruction learned the graph shape
    and nothing about how to search it, and concluded (from `search_vector`'s own docstring)
    that only Messages carry a vector.

    Every index name must be here, because a wrong or missing index name is a silent zero
    rows — the engine cannot tell a typo from an empty result.
    """
    doc = kb.section("vectors")["doc"]
    for name, _label, _prop in tools.PROFILE_INDEXES:
        assert name in doc, f"{name} is not named in the vectors section"
    assert "msg_emb" in doc
    assert "embed_query" in doc, "the $v factory must be named, or the query cannot run"
    assert "SEARCH" in doc


def test_the_vectors_section_routes_a_meaning_question_to_itself():
    """BM25 must send a node-search question here, not to `graph-schema` or `ingest`."""
    for query in ("which vector index holds places",
                  "can I vector search a correspondent",
                  "how do I search a place by meaning"):
        ids = [s["id"] for s in kb.search(query)]
        assert ids and ids[0] == "vectors", (query, ids)


def test_the_vectors_section_does_not_steal_the_embeddings_question():
    """The one routing that was already right must stay right: turning embeds ON is an
    ingest-modal action, not a query syntax question."""
    ids = [s["id"] for s in kb.search("how do I turn on embeddings")]
    assert ids[0] == "ingest", ids


def test_the_description_tells_a_model_when_to_call_it():
    """The docstring IS the tool description, so it has to carry the routing rule."""
    description = tools.REGISTRY["kb"].schema["description"]
    assert "app itself" in description
    assert "how much\n    is stored" in description or "store counts" in description
