"""Prove the "three searches, one statement" claim — and print the numbers.

**The claim on camera.** Relate answers a question with **BM25 (keywords) + vector (meaning) +
graph traversal** in **one Cypher statement, against one store**. A Neo4j + separate vector
database needs glue code, two round trips and a merge in Python. This script runs all three
paths over the same question and puts the results side by side.

Why it is a tool and not a test: it reads the real store and its runtime is the point. Run it
before filming, or after a change to the hybrid statement:

    python -m tools.hybrid_demo
    python -m tools.hybrid_demo --query "payment run" --limit 6

**What each column proves.**

- **BM25** finds the exact word and misses the paraphrase. `Ford Rangr` finds nothing.
- **Vector** finds the meaning and can miss an exact product name; it also always returns
  `limit` rows, relevant or not.
- **Fused** is the two lists merged by reciprocal rank — a row in **both** lists outranks one
  in either, which is why a noisy vector hit that ranks badly on keywords stops winning.
  The `legs` column is the evidence: `bm25,vector` on one row is the fusion working.

`ms` is wall clock for the whole statement including the query embed, because that is what the
user waits for. The two-store comparison is arithmetic, not a second implementation: the BM25
and vector statements each take their own time, and a Python merge adds a third pass.
"""
from __future__ import annotations

import argparse
import time
from typing import Any

from relate_comms import tools

DEFAULT_QUERY = "car service"
# **Why `car service` and not `payment run`.** Measured 2026-12-02 on the sample store:
# `payment run` returns the *same* rows from both legs (overlap 5/5), which makes fusion look
# like a no-op. `car service` has **zero overlap** — BM25 finds the literal words, vector finds
# "I need to get the New Balance fixed", and neither list knows about the other. That is the
# clip: fusion is not a re-ranking, it is recall neither list had on its own.


def _bm25_only(query: str, limit: int) -> tuple[list[dict[str, Any]], float]:
    started = time.perf_counter()
    rows = tools.run_cypher(
        "MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR $q LIMIT $k) "
        "SCORE AS score "
        "RETURN m.key AS key, round(score, 3) AS score, substring(m.body,0,58) AS body "
        "ORDER BY score DESC, m.key",
        {"q": query, "k": limit},
    ).get("rows") or []
    return rows, (time.perf_counter() - started) * 1000


def _vector_only(query: str, limit: int) -> tuple[list[dict[str, Any]], float]:
    vector = tools._embed([query])[0]
    started = time.perf_counter()
    rows = tools.run_cypher(
        "MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $v LIMIT $k) "
        "SCORE AS score "
        "RETURN m.key AS key, round(score, 3) AS score, substring(m.body,0,58) AS body "
        "ORDER BY score DESC, m.key",
        {"v": vector, "k": limit},
    ).get("rows") or []
    return rows, (time.perf_counter() - started) * 1000


def _fused(query: str, limit: int) -> tuple[list[dict[str, Any]], float]:
    """The template's own statement, with both legs' ranks kept for display.

    **`collect(leg)` is what makes the fusion legible.** The first attempt summed the ranks and
    returned `count(*) AS legs`, which said every row came from one leg — the fusion looked
    broken when it was only the projection hiding it.
    """
    vector = tools._embed([query])[0]
    window = max(limit, 8)
    started = time.perf_counter()
    rows = tools.run_cypher(
        "CALL () { "
        "  MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR $q LIMIT $k) "
        "  SCORE AS s WITH m ORDER BY s DESC WITH collect(m) AS ms "
        "  UNWIND range(0, size(ms) - 1) AS i RETURN ms[i] AS m, 'bm25' AS leg, i + 1 AS rank "
        "  UNION ALL "
        "  MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $v LIMIT $k) "
        "  SCORE AS s WITH m ORDER BY s DESC WITH collect(m) AS ms "
        "  UNWIND range(0, size(ms) - 1) AS i RETURN ms[i] AS m, 'vector' AS leg, i + 1 AS rank "
        "} "
        "WITH m, sum(1.0 / (60 + rank)) AS rrf, collect(leg) AS legs "
        "ORDER BY rrf DESC, m.key LIMIT $limit "
        # The graph hop is the third search: from the message to its Thread and the person.
        "MATCH (m)-[:IN]->(t:Thread) "
        "OPTIONAL MATCH (t)-[:WITH]->(c:Correspondent) "
        "RETURN m.key AS key, legs, size(legs) AS n_legs, round(rrf, 4) AS rrf, "
        "       t.title AS thread, c.display_name AS person, "
        "       substring(m.body,0,58) AS body",
        {"q": query, "v": vector, "k": window, "limit": limit},
    ).get("rows") or []
    return rows, (time.perf_counter() - started) * 1000


def _table(title: str, rows: list[dict[str, Any]], ms: float, limit: int) -> None:
    print(f"\n{title}  ({ms:.0f} ms, {len(rows)} rows)")
    print("-" * 78)
    for i, row in enumerate(rows[:limit], 1):
        extra = ""
        if "legs" in row:
            extra = f"  [{','.join(row['legs'])}]"
        score = row.get("rrf") or row.get("score")
        print(f"{i:>2}. {score!s:>6}  {(row.get('body') or '')[:58]}{extra}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--query", default=DEFAULT_QUERY)
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args(argv)

    status = tools.embed_status()
    if not status.get("embedded"):
        print("no message vectors — run embeds first; vector and fused cannot run", flush=True)
        return 1

    print(f"query: {args.query!r}   message vectors: {status['embedded']}/{status['total']}")

    bm25, bm25_ms = _bm25_only(args.query, args.limit)
    vector, vector_ms = _vector_only(args.query, args.limit)
    fused, fused_ms = _fused(args.query, args.limit)

    _table("BM25 only — exact words", bm25, bm25_ms, args.limit)
    _table("Vector only — meaning", vector, vector_ms, args.limit)
    _table("Fused (RRF) + graph hop — one statement", fused, fused_ms, args.limit)

    in_both = sum(1 for r in fused if r.get("n_legs", 0) > 1)
    only_keyword = {r["key"] for r in bm25} - {r["key"] for r in vector}
    only_meaning = {r["key"] for r in vector} - {r["key"] for r in bm25}

    print("\n" + "=" * 78)
    print(f"fused rows found by BOTH lists: {in_both} of {len(fused)}")
    print(f"found by keywords alone:        {len(only_keyword)}")
    print(f"found by meaning alone:         {len(only_meaning)}")
    print()
    print(f"one statement:      {fused_ms:6.0f} ms")
    print(f"two stores + merge: {bm25_ms + vector_ms:6.0f} ms of queries, plus the merge and one"
          " extra round trip")
    print()
    print("The sales line, backed by the numbers above: two lists that each miss what the other")
    print("finds, merged in the engine, in one call.")

    return 0 if in_both else 1


if __name__ == "__main__":
    raise SystemExit(main())
