"""Full nodes rank above message bodies, in both search modes.

**Why its own file, with its own fixture.** `tests/test_tools.py` defines a `store` of
its own (three threads, no entities), which shadows the shared one in `conftest.py`. These
tests need entity nodes, so they use `conftest`'s seeded store through a distinctly named
fixture rather than depending on which file happens to win.

Measured 2026-12-01, from the UI: `louisville` in BM25 returned two messages and no Place
node, so the entity the corpus actually names was invisible. Switching to vector produced
the Place row but clicking it asked for `place:louisville` as a *message* — the Viewer had
no branch for an entity row and fell through to the Message case.
"""
from __future__ import annotations

import pytest

from relate_comms import tools


@pytest.fixture()
def seeded(tmp_path, _seeded_store):
    """The shared seeded store, wired into the tool layer under its own name."""
    import shutil

    path = tmp_path / "graph.rl"
    shutil.copy2(_seeded_store, path)
    previous = tools.store_path()
    tools.configure(store=path)
    try:
        yield path
    finally:
        tools.configure(store=previous if previous.exists() else None)


def test_bm25_returns_a_node_whose_name_matched(seeded):
    """`grafana` is an entity in a message body *and* a Product node. Both must appear,
    and the node first — otherwise the entity the corpus names is invisible."""
    result = tools.search_fulltext("grafana", limit=10)
    kinds = [h.get("match") for h in result["hits"]]
    assert "node" in kinds, result["hits"]
    assert kinds.index("node") < kinds.index("body")


def test_bm25_count_is_the_message_count(seeded):
    """The UI shows `count` as "rows"; counting the node row too would overstate it and
    a small model would repeat the wrong number."""
    result = tools.search_fulltext("grafana", limit=10)
    bodies = [h for h in result["hits"] if h.get("match") == "body"]
    assert result["count"] == len(bodies)
    assert result["node_count"] >= 1


def test_the_two_modes_agree_on_shape(seeded):
    """A mode switch must not rearrange what is on screen: nodes first either way.

    Vector is skipped when the store has no embeddings — the fixture never embeds, and
    embedding needs Ollama.
    """
    bm25 = tools.search_fulltext("grafana", limit=10)
    assert bm25["hits"][0].get("match") == "node"

    try:
        vector = tools.search_vector("grafana", limit=10)
    except tools.ToolError:
        pytest.skip("no embeddings in the fixture store")
    assert vector["hits"][0].get("match") == "node"


def test_an_entity_row_carries_the_type_the_viewer_opens(seeded):
    """**The click bug.** A Place row has a `key` and no `thread_key`; with no `type` the
    Viewer opened it as a Message and reported "no message with key 'place:louisville'".
    """
    result = tools.search_fulltext("grafana", limit=10)
    nodes = [h for h in result["hits"] if h.get("match") == "node"]
    assert nodes
    for row in nodes:
        assert row["type"] in (
            "Thread", "Correspondent", "Place", "Organization", "Product"
        ), row
        if row["type"] != "Thread":
            assert row["thread_key"] is None, "an entity must not claim a thread"
