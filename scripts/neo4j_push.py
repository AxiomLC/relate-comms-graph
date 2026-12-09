"""Prepare a copy of the store for `relate push`, then push it to Neo4j / Aura.

WHY THIS EXISTS
---------------
`relate push` takes each label's merge key from a **uniqueness constraint**, and
`writer._SCHEMA` creates only plain `key` indexes. Measured on `store/graph.rl`
(2026-12-09): a dry run reports every label `(unkeyed)` and sends nothing. That is
the whole gap — the Cypher, the model and the edges are already portable.

Three things this does, in order, on a **copy** (the live store is never touched):

1. **Swap `key` indexes for `key` constraints.** Relate refuses to create a
   constraint while a plain index on the same property exists
   (`AlreadyExists: there already exists an index (:Message {key})`), so the index
   is dropped first. Verified: 7 constraints, and `writer._SCHEMA`'s
   `CREATE INDEX ... IF NOT EXISTS` is then a no-op, so the app keeps working.
2. **Null the embeddings.** `emb` / `emb_profile` are 768-float vectors that Aura
   cannot use (Neo4j's vector index has a different DDL) and that triple the push
   payload. They stay in the local store; the Aura copy is the structure.
3. **Push.** `relate push` does the batching, the merge-key grouping and the
   report; this script only prepares the store it reads.

USAGE
-----
    python scripts/neo4j_push.py --dry-run     # plan only, sends nothing
    python scripts/neo4j_push.py --apply       # real push

Credentials come from `.env` — the same file the Ingest modal writes IMAP keys into.
`relate push --to` reads exactly four names from it:

    NEO4J_URI=neo4j+s://<instance-id>.databases.neo4j.io
    NEO4J_USERNAME=<instance-id>
    NEO4J_PASSWORD=<shown once, at instance creation>
    NEO4J_DATABASE=<instance-id>

**All three take the instance ID, not `neo4j`.** Measured on a live AuraDB Free instance
(2026-12-09): `<id>`/`<id>` answers `RETURN 1`; `<id>`/`neo4j` is `DatabaseNotFound`;
`neo4j`/`<id>` is `Invalid credential`. The `neo4j`/`neo4j` pair in Aura's docs is the
self-managed default — copy the values from the console instead of assuming them.

**Sharing `.env` with the IMAP keys is safe.** `app/routers/ingest.py::_write_dotenv`
replaces only the keys it is given and appends the ones that are missing; every other
line is left alone, so a mailbox save from the modal cannot drop the `NEO4J_*` lines.
The file is git-ignored either way.

The `relate` CLI must be on PATH. If it is not, this looks in the Windows install
directory before giving up — the Python package (`relate-db`) does not ship the CLI.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import relate

REPO = Path(__file__).resolve().parent.parent
STORE = REPO / "store" / "graph.rl"
CREDS = REPO / ".env"

# Where the Windows installer puts the binary. `relate` is not on the PATH of a shell
# started before the install, so the script finds it rather than failing.
CLI_CANDIDATES: tuple[Path, ...] = (
    Path.home() / "AppData" / "Local" / "Programs" / "relate" / "relate.exe",
    Path.home() / ".local" / "bin" / "relate",
)

# label -> the plain index `writer._SCHEMA` created for it. The constraint takes the
# same property, so the index must go first.
KEY_INDEXES: dict[str, str] = {
    "Message": "msg_key",
    "Thread": "thread_key",
    "Correspondent": "correspondent_key",
    "Place": "place_key",
    "Organization": "organization_key",
    "Product": "product_key",
    "Attachment": "attachment_key",
}

# Vector properties. Nulled on the copy only — see the module docstring.
VECTOR_PROPS: tuple[str, ...] = ("emb", "emb_profile")

# **`--merge-key` is per label, and push groups by the whole label set.** A node
# labelled `Correspondent:Merged` is a different entity from `Correspondent`, so the
# `Merged` combination needs its own key — measured: without it, 27 nodes and 86
# `MENTIONS` edges are skipped as `(unkeyed)` even though every base label is keyed.
# A constraint cannot express this (`FOR (n:A:B)` is a parse error, and `A|B` is
# refused), so the flag is the only route.
MERGE_KEYS: tuple[str, ...] = (
    "Correspondent:key",
    "Merged:key",
    "Message:key",
    "Thread:key",
    "Organization:key",
    "Place:key",
    "Product:key",
)


def prepare(store: Path) -> None:
    """Swap key indexes for constraints and strip vectors, in place on `store`."""
    conn = relate.connect(str(store))
    try:
        for label, index in KEY_INDEXES.items():
            conn.execute(f"DROP INDEX {index} IF EXISTS")
            conn.execute(
                f"CREATE CONSTRAINT {label.lower()}_key_uq IF NOT EXISTS "
                f"FOR (n:{label}) REQUIRE n.key IS UNIQUE"
            )
        for prop in VECTOR_PROPS:
            conn.execute(f"MATCH (n) WHERE n.{prop} IS NOT NULL SET n.{prop} = null")
        conn.commit()

        constraints = list(conn.execute("SHOW CONSTRAINTS"))
        if len(constraints) != len(KEY_INDEXES):
            raise SystemExit(
                f"expected {len(KEY_INDEXES)} constraints, got {len(constraints)}"
            )
        print(f"prepared: {len(constraints)} key constraints, vectors stripped")
    finally:
        conn.close()


def _cli() -> str | None:
    """The `relate` binary: PATH first, then the known install locations."""
    found = shutil.which("relate")
    if found:
        return found
    for candidate in CLI_CANDIDATES:
        if candidate.exists():
            return str(candidate)
    return None


def push(store: Path, *, dry_run: bool) -> int:
    """Shell out to `relate push`. Returns its exit code."""
    cli = _cli()
    if cli is None:
        print(
            "relate CLI not found.\n"
            "  Install it (PowerShell):\n"
            '    irm https://relatedb.ai/install.ps1 | iex\n'
            "  Then re-run this script.",
            file=sys.stderr,
        )
        return 2

    command = [cli, "push", "--to", str(CREDS), "--database", str(store)]
    for key in MERGE_KEYS:
        command += ["--merge-key", key]
    if dry_run:
        command.append("--dry-run")
    print("$ " + " ".join(command))
    return subprocess.call(command)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="plan only, send nothing")
    mode.add_argument("--apply", action="store_true", help="push for real")
    parser.add_argument("--store", type=Path, default=STORE)
    parser.add_argument(
        "--keep", type=Path, default=None,
        help="prepare into this path instead of a temp file (kept after the run)",
    )
    args = parser.parse_args()

    if not args.store.exists():
        raise SystemExit(f"no store at {args.store}")
    if not CREDS.exists():
        raise SystemExit(
            f"no {CREDS.name}. Add the four NEO4J_* lines from this script's docstring "
            "to it."
        )

    # **Always a copy.** `prepare` nulls properties and drops indexes; running it on
    # the live store would strip the vectors the app searches with.
    if args.keep:
        target = args.keep
        shutil.copy(args.store, target)
    else:
        handle = tempfile.NamedTemporaryFile(suffix=".rl", delete=False)
        handle.close()
        target = Path(handle.name)
        shutil.copy(args.store, target)

    try:
        prepare(target)
        return push(target, dry_run=args.dry_run)
    finally:
        if not args.keep:
            target.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
