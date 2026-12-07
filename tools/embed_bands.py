"""Measure the vector score bands on a labelled set — before/after a prefix change.

`Embed_Debug.md` §6 step 2: sample N queries, record the top-1 score per query for a
labelled real/noise set, and derive any floor from that measurement rather than guessing.

This calls `tools.search_vector` (the raw vector leg, which now embeds the query with the
EmbeddingGemma *query* prefix) and prints, per probe, the top-3 message scores and a
snippet. Group the output by REAL / NOISE to see whether the two distributions separated.

Usage:
    python tools/embed_bands.py                 # the built-in labelled set
    python tools/embed_bands.py "cameras" "xyzzy"   # ad-hoc probes
"""
from __future__ import annotations

import sys

from relate_comms import tools

# (query, expectation). REAL = a relevant message exists in the store; NOISE = none does.
PROBES: list[tuple[str, str]] = [
    # True positives — a relevant message exists (Embed_Debug §8 true-positive topics).
    ("cameras", "REAL"),
    ("the electronics that broke", "REAL"),
    ("kitchen appliances", "REAL"),
    ("my car", "REAL"),
    ("what I discuss with recruiters", "REAL"),
    ("databases and companies", "REAL"),
    ("travel plans", "REAL"),
    # True negatives — nothing relevant exists (Embed_Debug §8 true-negative topics).
    ("cryptocurrency portfolio", "NOISE"),
    ("wedding plans in Tokyo", "NOISE"),
    ("coffee", "NOISE"),
    ("music", "NOISE"),
    ("shipping delays", "NOISE"),
    ("SpaceX suppliers", "NOISE"),
    ("medieval castles", "NOISE"),
    ("xyzzy", "NOISE"),
]


def _snippet(row: dict) -> str:
    body = str(row.get("snippet") or row.get("body") or "").replace("\n", " ")
    return body[:70]


def main(argv: list[str]) -> int:
    probes = [(q, "?") for q in argv[1:]] if len(argv) > 1 else PROBES
    bands: dict[str, list[float]] = {"REAL": [], "NOISE": [], "?": []}

    print(f"{'exp':6} {'top1':>6} {'top2':>6} {'top3':>6}  query")
    print("-" * 78)
    for query, exp in probes:
        try:
            result = tools.search_vector(query, limit=3)
        except Exception as exc:  # noqa: BLE001
            print(f"{exp:6} ERROR {type(exc).__name__}: {exc}")
            continue
        hits = result.get("hits", [])
        # Node/name hits carry no vector `score`; keep only the message rows so the band is
        # the vector leg's band, not a mixed list.
        hits = [h for h in hits if h.get("match") == "body"]
        scores = [float(h.get("score") or 0.0) for h in hits]
        while len(scores) < 3:
            scores.append(0.0)
        bands.setdefault(exp, []).append(scores[0])
        print(f"{exp:6} {scores[0]:6.4f} {scores[1]:6.4f} {scores[2]:6.4f}  {query}")
        if hits:
            print(f"       └ {_snippet(hits[0])}")

    print("-" * 78)
    for label in ("REAL", "NOISE"):
        vals = sorted(bands.get(label, []))
        if not vals:
            continue
        lo, hi = vals[0], vals[-1]
        med = vals[len(vals) // 2]
        print(f"{label:6} n={len(vals):2}  min={lo:.4f}  median={med:.4f}  max={hi:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
