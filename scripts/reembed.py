"""Re-embed every message after a change to the *document* side of the embedder.

`embed_messages` only touches `m.emb IS NULL`, so a change to how a body is turned
into text (the EmbeddingGemma document prefix, `tools._doc_text`) leaves the old
vectors in place and incomparable with new query vectors. This script is the only
way to apply such a change: it nulls `m.emb`, then loops `embed_messages` until the
store has no un-embedded body left.

**`emb_skipped` stamps are kept.** Those bodies were screened out (no subject and no
predicate) by a rule that did not change, so re-screening them would do the same
thing and cost a parse. Clearing `emb` alone is enough.

Usage:
    python scripts/reembed.py            # null + re-embed all messages
    python scripts/reembed.py --status   # report only, no writes

Note: nulling a property frees no disk (Relate is append-only). The store grows by
the new vectors on top of the old; reclaim with `flush_embeddings` if that matters
(it rewrites the store, and the fidelity test guards it).
"""
from __future__ import annotations

import argparse
import sys

from relate_comms import tools


def _status() -> dict:
    return tools.embed_status()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--status", action="store_true", help="report, do not write")
    ap.add_argument("--batch", type=int, default=5000, help="embed_messages batch size")
    args = ap.parse_args()

    before = _status()
    print(
        f"before: total={before['total']} embedded={before['embedded']} "
        f"skipped={before['skipped']} missing={before['missing']}"
    )
    if args.status:
        return 0

    # 1. Null every existing vector. Keep `emb_skipped` — that stamp is still correct.
    with tools._session(read_only=False) as conn:
        rows = tools._fetch(
            conn,
            "MATCH (m:Message) WHERE m.emb IS NOT NULL "
            "RETURN count(m) AS n",
        )
        n = rows[0]["n"] if rows else 0
        print(f"nulling {n} vectors…")
        conn.cursor().execute(
            "MATCH (m:Message) WHERE m.emb IS NOT NULL SET m.emb = null"
        )
        conn.commit()

    # 2. Re-embed in batches until none are left.
    total_done = 0
    while True:
        result = tools.embed_messages(limit=args.batch, write_enabled=True)
        total_done += result["embedded"]
        print(
            f"  batch: embedded={result['embedded']} skipped={result['skipped']} "
            f"remaining={result['remaining']} done={result['done']}"
        )
        if result["embedded"] == 0 or result["done"]:
            break

    after = _status()
    print(
        f"after: total={after['total']} embedded={after['embedded']} "
        f"skipped={after['skipped']} missing={after['missing']} ready={after['ready']}"
    )
    return 0 if after["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
