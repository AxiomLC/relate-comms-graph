"""What the **Viewer** shows when a human or an LLM types something fuzzy.

**The question this answers.** Not "does search work" — `tests/` answer that. This answers
"when someone types `Louisvlle`, what lands in the results pane, and can the user click it".
The tool returns a dict; the pane receives a *list of openable rows*, and the two are not
the same thing. A Place row with no `thread_key` once reached the Viewer as a Message and
reported `no message with key 'place:louisville'` — no test covered it, because the tool was
right and the pane was wrong.

`app/routers/chat_viewer.py::viewer_rows()` is the mirror of the browser's `collectHits`, so
this reports through the same function the chat trace uses. That is the whole point: the
report is the **UI contract**, not the tool's internal dict, and it cannot drift from the
pane without `tests/test_chat_trace.py` failing first.

**Why it is a tool and not a test.** It reads the real `store/graph.rl` and samples from it,
so it is non-deterministic by design and needs a populated store. A pytest run cannot own
that. Run it by hand before a release, or after changing search:

    python -m tools.search_bench
    python -m tools.search_bench --per-kind 4 --seed 7

**Deliberately not here: raw Cypher.** It answers questions no template covers and never
feeds the Viewer's result list, so it measures a different thing. `run_cypher_template` *is* included,
because that path does feed the pane — but with an **exact** name only.

**A template slot is exact, and the bench must not pretend otherwise.** `find_entity` and
`find_person` are a literal `toLower(display_name) CONTAINS $value`: they tolerate a fragment
taken from the real spelling (`dubl` inside `Dublin`), never a corrupted one. Running a
dropped letter through them returned 0 rows on every kind and was read twice as a search
defect. It is not one — Relate 1.5.0 ships no string-distance function, so no template could
match a typo. Fuzzy matching is the job of the BM25 and vector modes above.

Output: a printed table, and one JSON line per trial appended to
`store/profile/search_bench.jsonl` with the full hits so a failure can be read later.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from typing import Any

from app.routers.chat_viewer import viewer_rows
from relate_comms import paths, tools
from sample_writer import fuzz


# The four node kinds the graph draws, and the property that holds each one's **name**.
# Correspondent and the entities use `display_name`; a Thread uses `title`. Sampled from
# the store rather than from a fresh `World`, because the seed that built the store is not
# necessarily the seed this script would build — the store is the only authority on what
# is actually in it.
KINDS: dict[str, str] = {
    "Correspondent": "display_name",
    "Product": "display_name",
    "Organization": "display_name",
    "Place": "display_name",
}


def _sample(kind: str, field: str, n: int, rng: random.Random) -> list[str]:
    """`n` names of this kind, chosen at random from the store.

    **Random selection, systematic mutation.** The sample is a die roll because the store
    holds more items than a run should spend calls on; the mutations below are applied to
    every item, because a random mutation makes a failure unreproducible — you cannot tell
    "swap broke it" from "swap was not drawn this time".
    """
    rows = tools.run_cypher(
        f"MATCH (n:{kind}) WHERE n.{field} IS NOT NULL "
        f"RETURN n.{field} AS name, count(*) AS _ ORDER BY name",
    ).get("rows") or []
    names = [r["name"] for r in rows if r.get("name")]
    if len(names) <= n:
        return names
    return rng.sample(names, n)


def _forms(name: str, rng: random.Random) -> list[tuple[str, str]]:
    """`[(label, query)]` — the exact name plus the fuzz a person or a model really types.

    The mutations come from `sample_writer.fuzz`, the same vocabulary the sample world uses
    to write its own variants, so this measures the spellings the corpus actually contains
    rather than typos invented here.
    """
    out = [("exact", name)]

    lowered = name.lower()
    if lowered != name:
        out.append(("lower", lowered))

    # A missing second word — "Kensington" for "North Kensington" — is the commonest real
    # abbreviation, and the one a user is most likely to type.
    words = name.split()
    if len(words) > 1:
        out.append(("first_word", words[0]))

    # One dropped letter, seeded per name so the run is reproducible from its seed.
    try:
        typo = fuzz.drop_letter(name, rng)
        if typo and typo != name:
            out.append(("typo", typo))
    except Exception:  # noqa: BLE001 — a short name is not fuzzable, which is fine
        pass

    return [(label, query) for label, query in out if query]


def _trial(kind: str, mutation: str, query: str, mode: str) -> dict[str, Any]:
    """Run one search and report what the **Viewer** would receive."""
    started = time.perf_counter()
    error = None
    result: dict[str, Any] = {}
    try:
        if mode == "bm25":
            result = tools.search_fulltext(query, limit=10)
        elif mode == "vector":
            result = tools.search_vector(query, limit=10)
        else:
            result = tools.run_cypher_template(mode, {"entity": query})
    except tools.ToolError as exc:
        error = str(exc)
    ms = (time.perf_counter() - started) * 1000

    # **Through `viewer_rows`, not by counting hits.** This is the UI's own rule: which
    # rows become pane rows and which of those can be opened.
    #
    # The name handed over must be the **tool** name, not the mode: `viewer_rows` filters
    # on `ROW_TOOLS` (`search_vector` / `search_fulltext` / `run_cypher_template`). Passing "bm25"
    # matched nothing and reported `openable: 0` for every trial — a measurement of this
    # script rather than of the pane, which is the one failure mode a benchmark cannot
    # afford. Passing a template id (`find_entity`) did the same thing, which is why the
    # template path read `openable: 0/1` while its row carried `key: place:sofia`.
    call_name = {
        "bm25": "search_fulltext", "vector": "search_vector",
    }.get(mode, "run_cypher_template")
    shown = viewer_rows([{"name": call_name, "result": result}]) if not error else {
        "row": False, "count": 0, "keys": [], "openable": 0,
    }

    hits = result.get("hits") or []
    # Where the asked-for node landed, if it did. A node at position 7 is a different
    # result from position 1, and node-first ordering is exactly what this measures.
    #
    # **`run_cypher_template` returns `rows`, not `hits`.** Scanning `hits` for every mode made the
    # template path report `rank=None` on a query that returned the right node — `Sofia`
    # came back with `count: 1` and still scored 0/1. The template's own row shape is the
    # name in `name`, which is what `find_entity`/`find_person` return.
    if mode == "bm25" or mode == "vector":
        rank = next(
            (i for i, h in enumerate(hits, 1) if h.get("match") == "node"),
            None,
        )
    else:
        rows = result.get("rows") or []
        rank = next(
            (i for i, r in enumerate(rows, 1) if (r.get("name") or "").casefold()
             == query.casefold()),
            None,
        )

    return {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "kind": kind,
        "mutation": mutation,
        "query": query,
        "mode": mode,
        "ms": round(ms, 1),
        "error": error,
        "viewer": shown,
        "node_rank": rank,
        "count": result.get("count"),
        "node_count": result.get("node_count"),
        "hits": hits,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--per-kind", type=int, default=2, help="names sampled per kind")
    parser.add_argument("--seed", type=int, default=None, help="recorded so a run replays")
    parser.add_argument("--no-vector", action="store_true", help="skip modes that need embeds")
    args = parser.parse_args(argv)

    seed = args.seed if args.seed is not None else random.randrange(1_000_000)
    rng = random.Random(seed)

    status = tools.embed_status()
    if status.get("embedded", 0) == 0:
        print("no embeddings — vector mode skipped (run embeds in the Ingest modal)", file=sys.stderr)
        args.no_vector = True

    modes = ["bm25"] + ([] if args.no_vector else ["vector"])
    trials: list[dict[str, Any]] = []

    for kind, field in KINDS.items():
        names = _sample(kind, field, args.per_kind, rng)
        if not names:
            print(f"{kind}: no rows in the store — skipped", file=sys.stderr)
            continue
        for name in names:
            for mutation, query in _forms(name, rng):
                for mode in modes:
                    trials.append(_trial(kind, mutation, query, mode))

    # **The template path, with the exact name — the contract the slot actually has.**
    # `run_cypher_template` feeds the Viewer, so it belongs here; but a template slot is a literal
    # `CONTAINS` and a typo is 0 rows by design, not a failure. Measuring `drop_letter` here
    # measured the benchmark, not the search: 0/3 on every seed, read as a defect twice.
    # Fuzzy spelling is covered by the BM25 and vector modes.
    for kind in ("Product", "Organization", "Place"):
        names = _sample(kind, "display_name", 1, rng)
        if not names:
            continue
        trials.append(_trial(kind, "exact", names[0], "find_entity"))

    out = paths.profile_dir() / "search_bench.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a", encoding="utf-8") as handle:
        for trial in trials:
            handle.write(json.dumps(trial, ensure_ascii=False, default=str) + "\n")

    _print_summary(trials, seed)
    print(f"\nfull results: {out}")
    return 0


def _print_summary(trials: list[dict[str, Any]], seed: int) -> None:
    """One line per kind and mode — the number an agent reads instead of the JSONL.

    **The two counts answer different questions, and used to sit adjacent as `found` /
    `openable` as though they were comparable.** They are not: `openable` is "did the pane get
    a clickable row", and a *message* row is clickable because it opens its Thread, while
    `node_hits` only counts rows tagged `match == "node"`. So on Organization 6/8 vs 8/8 was
    the two typo trials returning message rows instead of a node — correct behaviour, read as
    a ranking defect. The columns are renamed and defined here so the next reader is not
    invited to subtract them.
    """
    print(f"seed {seed} · {len(trials)} trials\n")
    print(f"{'kind':15} {'mode':12} {'node_hits':>9} {'node#1':>7} {'pane_rows':>9}  median")
    for kind in KINDS:
        for mode in ("bm25", "vector", "find_entity"):
            group = [t for t in trials if t["kind"] == kind and t["mode"] == mode]
            if not group:
                continue
            node_hits = sum(1 for t in group if t["node_rank"])
            first = sum(1 for t in group if t["node_rank"] == 1)
            pane_rows = sum(1 for t in group if t["viewer"]["openable"])
            median = sorted(t["ms"] for t in group)[len(group) // 2]
            print(
                f"{kind:15} {mode:12} {node_hits:>5}/{len(group):<3} {first:>3}/{len(group):<3} "
                f"{pane_rows:>5}/{len(group):<3} {median:6.0f} ms"
            )

    print(
        "\nnode_hits  a row tagged `match: node` was in the result — the node itself matched.\n"
        "node#1     that node row was first (node results are ordered above message results).\n"
        "pane_rows  the Viewer got a clickable row. **Not comparable to node_hits.** A message\n"
        "           row is openable because it opens its Thread, so pane_rows can exceed\n"
        "           node_hits: a typo matches the intact words as messages and the pane still\n"
        "           fills. Only node_hits says the entity itself was found."
    )


if __name__ == "__main__":
    raise SystemExit(main())
