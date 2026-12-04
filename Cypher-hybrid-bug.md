# Cypher hybrid (BM25 + vector) — the grab-bag for the app agent

Findings for whoever's editing this app, from reading the Relate docs
(`relatedb.ai/skills/relate-graphrag`, the `SEARCH` reference, and Neo4j's hybrid-search
guide) plus probing the live store and the MCP surface. This is a list of the traps and
gaps, not a tutorial — the exact working statement lives in `tools/hybrid_demo.py`.

## How hybrid is supposed to work here

One statement, two search legs fused by reciprocal rank, then a graph hop:

    CALL () {
      MATCH (m:Message) SEARCH m IN (FULLTEXT INDEX msg_body FOR $q  LIMIT $k) SCORE AS s
        WITH m ORDER BY s DESC WITH collect(m) AS ms
        UNWIND range(0, size(ms)-1) AS i RETURN ms[i] AS m, 'bm25'  AS leg, i+1 AS rank
      UNION ALL
      MATCH (m:Message) SEARCH m IN (VECTOR INDEX msg_emb FOR $v LIMIT $k) SCORE AS s
        WITH m ORDER BY s DESC WITH collect(m) AS ms
        UNWIND range(0, size(ms)-1) AS i RETURN ms[i] AS m, 'vector' AS leg, i+1 AS rank
    }
    WITH m, sum(1.0/(60+rank)) AS rrf, collect(leg) AS legs
    ORDER BY rrf DESC, m.key LIMIT $limit
    MATCH (m)-[:IN]->(t:Thread) OPTIONAL MATCH (t)-[:WITH]->(c:Correspondent)
    RETURN ...

`tools/hybrid_demo.py` proves this end-to-end (`car service` -> BM25 finds the literal words,
vector finds the paraphrase, neither list alone has both — that's the reason fusion exists).

## The intricacies / traps

1. The vector leg needs the QUERY embedded OUTSIDE Cypher.
   `SEARCH ... IN (VECTOR INDEX msg_emb FOR $v ...)` searches from a query VECTOR.
   Relate has NO `embed()` in Cypher; the app must call `tools._embed([q])[0]` (local
   `embeddinggemma` via Ollama) and pass the vector as `$v`. The Neo4j docs make the same
   point: the app supplies `queryVector`.

2. Fulltext has no stemming and splits on words. `clothing` and `europe travel trip` match
   ZERO rows on this store's `msg_body` (probed). The words are likely entities / paraphrases.
   That is exactly when you need the vector or entity legs — never rely on BM25 alone.

3. Fuse on RANK, never on score. BM25 and vector scores are not comparable. Each leg ranks
   its results (`i+1`), and each row earns `1/(60+rank)` per list it appears in. Summing raw
   scores looks plausible and is wrong (subtle — nothing errors). 60 is the usual constant;
   one list's top result must not swamp the other.

4. `rank` is not a thing — you build it. `SEARCH` gives only `SCORE`. You `collect(m)`,
   `UNWIND range(0,size(ms)-1)`, and return `i+1 AS rank`. Don't try `row_number()`/`OVER`.

5. `LIMIT` inside the search is the WINDOW, not the answer size. A vector search returns
   exactly `LIMIT` rows (relevant or not — check the score, never `count`). Fulltext can
   return 0 + a `note`, but fusing it with a vector leg HIDES that note. Fetch a larger
   `sourceK` than your final `k` (the demo uses `window = max(limit, 8)`) then hit the
   final `LIMIT` after fusion.

6. `WHERE` after `SEARCH` filters the WINDOW, not the store — raise the window when you
   filter. A `WHERE` cannot go INSIDE a fulltext search at all (`InvalidUseOfCommand`).
   Vector filters inside the search (`WHERE m.prop ...`) are only allowed on properties the
   index declared in `WITH [...]`; anything else is `WrongPropertyForVectorSearchFilter`.

7. `collect(leg)` is the evidence the fusion ran. The first attempt used
   `count(*) AS legs` and every row looked single-sourced — the projection was hiding it.
   Return the legs list per row, not a count.

8. `properties` are not uniform. Message `body`, Thread `title`, entities `display_name` —
   NOTHING has `name`. Correspondent `key` = `person:<name>`. Use `m.key` as the stable id
   and tie-breaker, never assume one property across labels.

9. People are not entities. No `Message -[:MENTIONS]-> Correspondent`. Reach a person via
   `(m)-[:IN]->(t:Thread)-[:WITH]->(c:Correspondent)`. `:Merged` is a LABEL (a node folded
   across platforms), not a property — filter on `platforms` (list), never `platform` (one
   string).

10. Vector index dimension / storage. `vector(emb, N, FLOAT32)` stores a TYPED vector and
    fails the whole statement on a length mismatch; a plain list of the wrong length stores
    fine and every search silently skips it. Mismatched query-vector length ->
    `VectorIndexDimensionalityMismatch`.

11. Union branches must return the same columns. The `CALL () { ... UNION ALL ... }`
    branches must return the same column set; a bare `count(*)` with nothing else in a
    sibling grouping can fail with a misleading `UNION requires same columns`. Collect/return
    on siblings is fine; grouping across siblings is not. Keep one `CALL` block.

12. `SEARCH` without `LIMIT` is a syntax error. `SCORE AS x` required or `score` is
    undefined. Ties in vector search go to the lower element id; add a secondary sort
    (`m.key`) for stable ordering.

## What's lacking from the MCP surface (agent-visible gap)

The real blocker I hit as an agent controlling only the MCP:

- **No `embed` for arbitrary query text.** `tools._embed/EMBED_MODEL` exist in the app but
  are not on the MCP tool list. An agent cannot produce the `$v` for its own query, so the
  vector/hybrid leg is unreachable from the agent side — exactly the "hybrid in one
  statement" feature this app brags about. Suggest exposing an `embed(text) -> vector` read
  tool (or a `search_hybrid(query, top_k)` tool that does embed+query internally).

- **Doc mismatch / suggestion:** several tool descriptions already carry the hybrid rules
  (fuse on rank, build your own rank, vector fills its limit, screen the score) — which is
  good — but they tell the agent it "must supply a pre-embedded $vector," which is
  impossible without the missing embed tool. Make the descriptions state outright: "this
  leg needs an embedding the app must produce; there is no embed() in Cypher," and point to
  `tools.hybrid_demo.py` / `tools._embed` as the reference implementation. A clearer `SKILL`
  or doc link would have saved the whole detour.

- Minor clarity asks, if touching docs anyway: say plainly that `rank` must be hand-built;
  that fulltext has no stemming; and that a fused query can hide an empty fulltext leg.

---
*Other Relate ref:*
https://relatedb.ai/skill.md
https://neo4j.com/labs/genai-ecosystem/relate/
https://neo4j.com/developer/genai-ecosystem/hybrid-search/
