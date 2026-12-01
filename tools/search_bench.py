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
feeds the Viewer's result list, so it measures a different thing. `run_query` *is* included,
with a typo, because that path does feed the pane and it is the one that broke on 2026-12-01.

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
            result = tools.run_query(mode, {"entity": query})
    except tools.ToolError as exc:
        error = str(exc)
    ms = (time.perf_counter() - started) * 1000

    # **Through `viewer_rows`, not by counting hits.** This is the UI's own rule: which
    # rows become pane rows and which of those can be opened.
    #
    # The name handed over must be the **tool** name, not the mode: `viewer_rows` filters
    # on `ROW_TOOLS` (`search_vector` / `search_fulltext` / `run_cypher`). Passing "bm25"
    # matched nothing and reported `openable: 0` for every trial — a measurement of this
    # script rather than of the pane, which is the one failure mode a benchmark cannot
    # afford.
    call_name = {
        "bm25": "search_fulltext", "vector": "search_vector",
    }.get(mode, mode)
    shown = viewer_rows([{"name": call_name, "result": result}]) if not error else {
        "row": False, "count": 0, "keys": [], "openable": 0,
    }

    hits = result.get("hits") or []
    # Where the asked-for node landed, if it did. A node at position 7 is a different
    # result from position 1, and node-first ordering is exactly what this measures.
    rank = next(
        (i for i, h in enumerate(hits, 1) if h.get("match") == "node"),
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
        print("no embeddings — vector mode skipped (run embeds in Utilities)", file=sys.stderr)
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

    # **The template path too, because it feeds the same pane.** A typo'd name through
    # `run_query` is what returned 0 rows on 2026-12-01 and sent the model into a made-up
    # explanation. One call per entity kind, using the typo form only.
    for kind in ("Product", "Organization", "Place"):
        names = _sample(kind, "display_name", 1, rng)
        if not names:
            continue
        typo = fuzz.drop_letter(names[0], rng)
        trials.append(_trial(kind, "typo", typo or names[0], "find_entity"))

    out = paths.profile_dir() / "search_bench.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a", encoding="utf-8") as handle:
        for trial in trials:
            handle.write(json.dumps(trial, ensure_ascii=False, default=str) + "\n")

    _print_summary(trials, seed)
    print(f"\nfull results: {out}")
    return 0


def _print_summary(trials: list[dict[str, Any]], seed: int) -> None:
    """One line per kind and mode — the number an agent reads instead of the JSONL."""
    print(f"seed {seed} · {len(trials)} trials\n")
    print(f"{'kind':15} {'mode':7} {'found':>7} {'rank=1':>7} {'openable':>9}  median")
    for kind in KINDS:
        for mode in ("bm25", "vector", "find_entity"):
            group = [t for t in trials if t["kind"] == kind and t["mode"] == mode]
            if not group:
                continue
            found = sum(1 for t in group if t["node_rank"])
            first = sum(1 for t in group if t["node_rank"] == 1)
            openable = sum(1 for t in group if t["viewer"]["openable"])
            median = sorted(t["ms"] for t in group)[len(group) // 2]
            print(
                f"{kind:15} {mode:7} {found:>3}/{len(group):<3} {first:>3}/{len(group):<3} "
                f"{openable:>4}/{len(group):<4} {median:6.0f} ms"
            )


if __name__ == "__main__":
    raise SystemExit(main())
