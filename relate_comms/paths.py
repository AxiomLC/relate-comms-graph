"""Where user data lives, and where fixtures live.

Two different trust levels, kept in different places:

  spool/    raw downloads the user dropped. Rebuildable, gitignored.
  store/    graph.rl, the built graph. Gitignored. Only unrecoverable if the
            spool is lost too, which is why the app offers a Backup button.

Fixtures are a third level again: scrubbed, committed, shipped with the repo.

  tests/fixtures/   scrubbed, committed, present on every clone
  spool/ store/     real messages, never committed
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def data_root() -> Path:
    """The app's data folder. Inside the repo, never committed."""
    return ROOT


def spool_dir() -> Path:
    """The queue ingest drains. **One queue.**

    There used to be `spool/real/` and `spool/sample/`, on the theory that a demo must
    never mix with the user's own exports. That was answered better by the Truncate
    button: test with samples, wipe, ingest the real thing. A sample is just a file
    dropped in the spool — `ingest` cannot tell it from a real export and does not need
    to. One queue means one discovery path and one set of docs.
    """
    return data_root() / "spool"


def real_dir() -> Path:
    """The one queue. Named `real/` for continuity with existing spools."""
    return spool_dir() / "real"


# **The spool scaffold mirrors `sample_writer/out/` only where a platform stages a
# FOLDER.** A file-only platform (a zip, a `.xml`, a `.pst`) is staged flat at
# `real/<platform>/`, and `discover()` walks the platform subtree recursively — so an
# empty artifact folder for it was a decoy: it promised a home the staging step never
# used, and sat empty beside the file that actually landed. Only the two platforms that
# stage a tree keep their artifact folder.
#
# `email` stages a folder of `.eml` (`email_eml/`), and it is here even though a live
# mailbox has no file to drop: a saved mailbox is a real export shape, and it is the one
# the sample world writes.
#
# `telegram` keeps `Telegram Desktop/` because `peel()` is gated on that literal name —
# it is a container to expand, not a bare artifact name.
#
# `imap` and `gmail` are gone. They were folders nothing ever wrote to — a live mailbox
# is fetched, not staged — and they made the scaffold claim a shape the app does not use.
SPOOL_SCAFFOLD: dict[str, tuple[str, ...]] = {
    "email": ("email_eml",),
    "linkedin": (),
    "messenger": (),
    "outlook": (),
    "sms": (),
    "telegram": ("Telegram Desktop",),
    "whatsapp": (),
}

# Every platform folder, in scaffold order. Kept as a flat tuple for callers that only
# need the names.
PLATFORM_FOLDERS: tuple[str, ...] = tuple(SPOOL_SCAFFOLD)


def store_dir() -> Path:
    return data_root() / "store"


def store_path() -> Path:
    """The graph. One file, every message and every person."""
    return store_dir() / "graph.rl"


def profile_dir() -> Path:
    """Owner identity per platform. Re-identification material: never committed."""
    return store_dir() / "profile"


def bench_dir() -> Path:
    """Where `tools/*_bench.py` and `tools/mcp_eval.py` append their JSONL.

    **Not `profile/`.** That folder's contract is runtime state the app reads at rest —
    `identity.json`, `ingested.json`, `mcp.json`, the heartbeat, the activity traces.
    Bench output is evidence from a developer action: nothing in the app ever reads a
    `*_bench.jsonl`, and one of them grew to 1.1 MB inside a folder that also holds the
    owner's identity and the MCP keys. Same trust level (gitignored, never committed),
    different lifecycle.
    """
    return store_dir() / "bench"


def fixtures_root() -> Path:
    return ROOT / "tests" / "fixtures"


def fixture(platform: str, shape: str = "bulk") -> Path:
    """Path to a committed fixture, e.g. fixture('telegram', 'single')."""
    return fixtures_root() / f"{platform}_{shape}" / "result.json"


def ensure_layout() -> None:
    """Create the folder shape so a fresh clone has somewhere to drop files.

    `spool/` and `store/` are gitignored; each ship a `.gitkeep` so the shape exists
    after a clone while the contents never reach version control.
    """
    ensure_spool_scaffold()
    store_dir().mkdir(parents=True, exist_ok=True)


def ensure_spool_scaffold(root: str | Path | None = None) -> list[Path]:
    """Create the empty spool shape: `real/<platform>/<artifact>/`.

    **The one definition of "an empty spool".** `ensure_layout()` calls it on a fresh
    clone and `delete_spool()` calls it after a wipe, so the two cannot drift — which is
    what happened before: a wipe removed files and left behind every directory any
    previous ingest had created, so the spool became a skeleton of empty folders that
    looked like data.

    Returns the directories it created or confirmed, deepest last.
    """
    top = Path(root) if root else real_dir()
    made: list[Path] = []
    for platform, artifacts in SPOOL_SCAFFOLD.items():
        # **Every platform folder exists, even one that stages files flat.** A file-only
        # platform has no artifact subfolder, but its top folder is still where a drop
        # lands (`real/<platform>/<file>`) — `discover()` walks it. Creating only
        # `platform/artifact` left the bare platform folder missing for the five file
        # platforms, so the shape a user saw depended on which ones they had used.
        base = top / platform
        base.mkdir(parents=True, exist_ok=True)
        made.append(base)
        for artifact in artifacts:
            folder = base / artifact
            folder.mkdir(parents=True, exist_ok=True)
            made.append(folder)
    return made
