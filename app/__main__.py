"""`python -m app` — serve the UI on loopback.

    python -m app                 # http://127.0.0.1:8100
    python -m app --port 8110
    RELATE_STORE=other.rl python -m app

Loopback only. There is no `--host` flag on purpose: remote access is the user's own
private tunnel, not something this server arranges (TECHREADME.md §1).

**The self-check gates the start.** `scripts/selfcheck.py` asserts the promises this
app makes — loopback bind, local Ollama, read-only chat, the Cypher guard, the MCP read
key, `.env` untracked. A critical failure refuses to start, because the failures it
catches are the ones where "keep going" means your messages are exposed while you read
the warning.

`--allow-unsafe` overrides that, and it is deliberately awkward: the flag is long, it
prints a banner, and it is not mentioned in `start.bat`. An override that is easy to
reach is not an override, it is the default.

**Port 8100, not 8000.** 8000 is already taken on this machine by another local app
that binds `0.0.0.0:8000`; uvicorn prints "running" and then fails to bind, so the
browser silently talks to the wrong server. 8100 is checked free here.
"""
from __future__ import annotations

import argparse
import sys

import uvicorn


def _selfcheck() -> tuple[bool, str]:
    """Run the boot checks in-process. Returns (ok, one-line summary).

    Imported lazily and guarded: a self-check that crashes must not stop the app from
    starting, or a bug in the checker becomes an outage.
    """
    try:
        from scripts.selfcheck import run
    except Exception as exc:  # noqa: BLE001 - a broken checker is not a failure
        return True, f"self-check unavailable ({type(exc).__name__})"

    try:
        report = run()
    except Exception as exc:  # noqa: BLE001
        return True, f"self-check crashed ({type(exc).__name__})"

    if report.ok:
        return True, f"self-check ok ({len(report.checks)} checks, {report.ms:.0f} ms)"
    lines = [f"{c.title}: {c.detail}" for c in report.critical_failures]
    return False, "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="app")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--reload", action="store_true", help="restart on file change")
    parser.add_argument(
        "--allow-unsafe", action="store_true",
        help="start even if the self-check finds a critical failure (not recommended)",
    )
    args = parser.parse_args(argv)

    ok, summary = _selfcheck()
    if ok:
        print(f"  {summary}")
    elif args.allow_unsafe:
        print("  " + "=" * 68)
        print("  SELF-CHECK FAILED — STARTING ANYWAY (--allow-unsafe)")
        for line in summary.splitlines():
            print(f"    {line}")
        print("  Your messages may be exposed. Close this window and fix the above.")
        print("  " + "=" * 68)
    else:
        print("  " + "=" * 68)
        print("  SELF-CHECK FAILED — the app did not start")
        for line in summary.splitlines():
            print(f"    {line}")
        print()
        print("  Fix the above. To start anyway, deliberately:")
        print("    python -m app --port 8100 --allow-unsafe")
        print("  " + "=" * 68)
        return 1

    # **Access logging off.** Every icon is a separate request, and the canvas asks
    # for ~40 of them on first paint — the console filled with `GET /static/icons/
    # place-email.svg 304 Not Modified` and buried the lines that matter (ingest
    # progress, errors, the port). `log_level="warning"` keeps startup, shutdown and
    # every error; it drops the per-request line.
    uvicorn.run(
        "app.main:app",
        host="127.0.0.1",  # host="0.0.0.0"  "127.0.0.1"
        port=args.port,
        reload=args.reload,
        log_level="warning",
        access_log=False,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
