"""The bench must report the **Viewer's** rows, not the tool's dict.

Written after a bug in the bench itself: it passed `"bm25"` to `viewer_rows`, which filters
on **tool** names (`search_fulltext` / `search_vector` / `run_cypher`), so every trial
reported `openable: 0`. A benchmark whose measurement is broken is worse than no benchmark
— it reads as "the UI is broken" when the harness was.
"""
from __future__ import annotations

import pytest

from app.routers.chat_viewer import viewer_rows
from relate_comms import tools
from tools import search_bench


def test_the_bench_maps_mode_names_to_tool_names():
    """The mapping is the bug that was fixed; it is asserted rather than remembered."""
    for mode, tool_name in (("bm25", "search_fulltext"), ("vector", "search_vector")):
        assert tool_name in viewer_rows.__globals__["ROW_TOOLS"], mode


def test_a_node_hit_is_openable_through_the_viewer_rule():
    """A Place row has a `key` and no `thread_key`; the pane opens it as a node, so
    `openable` must count it."""
    result = {"hits": [
        {"key": "place:san antonio", "type": "Place", "match": "node"},
    ]}
    shown = viewer_rows([{"name": "search_fulltext", "result": result}])
    assert shown["openable"] == 1
    assert shown["keys"] == ["place:san antonio"]


def test_a_wrong_tool_name_reports_nothing():
    """The exact failure: the tool name must be a real one, or the rule silently drops
    every row. This pins the failure mode so a future edit sees it."""
    result = {"hits": [{"key": "place:san antonio", "type": "Place"}]}
    assert viewer_rows([{"name": "bm25", "result": result}])["openable"] == 0


def test_forms_keep_the_exact_name_first():
    """The exact spelling is the control case — without it a failure cannot be attributed
    to the mutation."""
    import random

    forms = search_bench._forms("North Kensington", random.Random(1))
    assert forms[0] == ("exact", "North Kensington")
    labels = [label for label, _ in forms]
    assert "lower" in labels
    assert "first_word" in labels
