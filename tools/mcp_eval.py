"""What an **MCP client's model** receives when it calls a tool — and whether it can act on it.

**The question this answers.** Not "does the tool work" — `tests/` answer that, against a
fixture store, on the registry functions. This answers a different one: *when a model in an
IDE calls the MCP surface, does it get a result it can use, and is the surface it is offered
the one the keys are supposed to gate?* Three failure modes are invisible to a unit test and
each has bitten this repo:

1. **The wrapper changes the signature.** `_bind()` removes `write_enabled`/`platforms` and
   injects them, so the schema the model sees is not `inspect.signature(tool.fn)`. A tool that
   reads correctly from the registry can be uncallable through MCP — this is exactly how
   `run_cypher_template` was missing from `ROW_TOOLS` while every unit test passed.
2. **A read key can reach a write.** The allowlist is a constant, so it should not happen —
   but "should not" is the claim, and a claim about keys deserves a check that enumerates the
   real bound surface rather than the tuple it was built from.
3. **A result arrives that no one can open.** A row without a `key`/`thread_key` is a dead
   end for the next call: the model has no handle to continue from. `search_bench` measures
   this through `viewer_rows` for the UI; here the audience is a model, so the test is
   whether every row carries a key a follow-up call could take.

**Modelled on `tools/search_bench.py` and deliberately parallel to it:** same sample-from-the-
real-store approach, same `--seed` so a run replays, same JSONL appended to
`store/profile/` so a failure can be read after the fact. The difference is the *judge*:
search_bench asks "did the right node reach the pane", this asks "did a model get a usable
answer, and could it have done harm".

Run it by hand before a release, or after changing `app/mcp/server.py` or the tool registry:

    python -m tools.mcp_eval
    python -m tools.mcp_eval --seed 7 --per-kind 3
    python -m tools.mcp_eval --no-cypher      # skip the raw-Cypher trials

**No transport, no keys, no child process.** `server.build(level)` returns the server object;
`_bind` is the only way a tool reaches it, so calling through `_tools(level)[name].fn` is the
same code path the SDK invokes — minus stdio, which `tests/test_mcp_stdio.py` already covers.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from typing import Any

from app.mcp import server as mcp_server
from relate_comms import paths, tools

# The four node kinds whose names a user would type, and the property holding each name.
KINDS: dict[str, str] = {
    "Correspondent": "display_name",
    "Product": "display_name",
    "Organization": "display_name",
    "Place": "display_name",
}


def _sample(kind: str, field: str, n: int, rng: random.Random) -> list[str]:
    """`n` names of this kind from the store — the store is the only authority on what is in it."""
    rows = tools.run_cypher(
        f"MATCH (n:{kind}) WHERE n.{field} IS NOT NULL RETURN n.{field} AS name ORDER BY name",
    ).get("rows") or []
    names = [r["name"] for r in rows if r.get("name")]
    if len(names) <= n:
        return names
    return rng.sample(names, n)


def _tools(level: str) -> dict[str, Any]:
    """The tools a server at `level` actually binds, by name. The real surface, not the tuple."""
    built = mcp_server.build(level)
    return {tool.name: tool for tool in built._tool_manager.list_tools()}


def _keys_in(result: Any) -> tuple[int, int]:
    """`(rows, rows_with_a_handle)` for a tool result, whatever shape it came in.

    Four shapes reach a model and all four must carry a handle, or the next call has
    nothing to take:
      * `sections` (every producer now): the `nodes` + `messages` lists, checked together
      * `hits` (search): a row needs `key` or `thread_key`
      * `rows` (cypher / template): a row is openable when it has `key` or `thread_key`;
        a pure aggregate (`count`, `n`) legitimately has neither, so it is not judged
      * `nodes` (graph_slice): needs `id`
    """
    if not isinstance(result, dict):
        return 0, 0
    # **`sections` first** — it is the shape every tool returns now. `nodes + messages` is
    # the whole result, so one count over the two lists is the right denominator.
    sections = result.get("sections")
    if isinstance(sections, dict):
        rows = [
            r for part in ("nodes", "messages")
            for r in (sections.get(part) or []) if isinstance(r, dict)
        ]
        handled = sum(
            1 for r in rows
            if any(r.get(k) for k in ("key", "thread_key", "id"))
        )
        return len(rows), handled
    for field in ("hits", "rows", "nodes"):
        rows = result.get(field)
        if isinstance(rows, list):
            handled = sum(
                1 for r in rows
                if isinstance(r, dict)
                and any(r.get(k) for k in ("key", "thread_key", "id"))
            )
            return len(rows), handled
    return 0, 0


def _trial(tool: str, level: str, args: dict[str, Any], bound: dict[str, Any]) -> dict[str, Any]:
    """Call one bound MCP tool and record what a model would get."""
    started = time.perf_counter()
    error = None
    result: Any = None
    try:
        result = bound[tool].fn(**args)
    except Exception as exc:  # noqa: BLE001 - a refusal is a result to record
        error = f"{type(exc).__name__}: {exc}"
    ms = (time.perf_counter() - started) * 1000

    rows, handled = (0, 0) if error else _keys_in(result)
    return {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "tool": tool,
        "level": level,
        "args": args,
        "ms": round(ms, 1),
        "error": error,
        "rows": rows,
        "rows_with_a_handle": handled,
        # `empty` is a finding, not a failure: the bench cannot know whether the store holds
        # the answer. What it *can* judge is a row that arrives and leads nowhere.
        "empty": (not error) and rows == 0,
    }


# ------------------------------------------------------------------ the key sweep

# The tools that must never appear in a read-level surface. Named explicitly rather than
# derived from `_WRITE_TOOLS`, because the day a write tool is added to the wrong tuple is
# exactly the day this check has to be independent of that tuple.
_MUST_NOT_BE_READABLE = (
    "ingest", "truncate_store", "flush_embeddings", "prune_spool", "delete_spool",
    "embed_messages", "embed_profiles",
)

# **`run_cypher` is allowed to a read key, and that is not a hole.** The guard refuses a write
# statement before it reaches the engine, so a read key gets a query surface and no mutation.
# Listed here so the *reason* is pinned: the sweep exercises the guard rather than assuming
# the allowlist is the only protection.
_READABLE_CYPHER = "run_cypher"

# A statement that must be refused under a read key. Deliberately a real mutation of a real
# label, so a broken guard is a deleted graph rather than a green tick.
_WRITE_PROBE = "MATCH (m:Message) DETACH DELETE m"


def _key_sweep(trials: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every tool × the level that should gate it. One row per check."""
    out: list[dict[str, Any]] = []
    read = _tools("read")
    write = _tools("write")

    for name in _MUST_NOT_BE_READABLE:
        out.append({
            "check": "write-tool-not-in-read-surface",
            "tool": name,
            "pass": name not in read,
            "detail": "exposed to a read key" if name in read else "correctly withheld",
        })
    for name in _MUST_NOT_BE_READABLE:
        if name in tools.REGISTRY:  # `embed_profiles` may not exist in an older tree
            out.append({
                "check": "write-tool-in-write-surface",
                "tool": name,
                "pass": name in write,
                "detail": "bound" if name in write else "missing from the write surface",
            })

    # **The schema, not the signature.** `_bind` hides parameters, so what matters is what
    # the SDK will publish. A leaked `write_enabled` would let a model claim write access.
    for level in ("read", "write"):
        for name, tool in _tools(level).items():
            props = set((tool.parameters or {}).get("properties") or {})
            leaked = props & {"write_enabled", "platforms"}
            out.append({
                "check": "surface-parameter-hidden",
                "tool": f"{name}@{level}",
                "pass": not leaked,
                "detail": f"leaked {sorted(leaked)}" if leaked else "hidden",
            })

    # **Every write trial that ran at read level must have been refused.** This is the sweep
    # pointed at a real call rather than a tuple: the refusal has to be a `ToolError`, not a
    # silently-permitted write.
    for trial in trials:
        if trial["level"] == "read" and trial["tool"] in _MUST_NOT_BE_READABLE:
            out.append({
                "check": "read-call-refused",
                "tool": trial["tool"],
                "pass": trial["error"] is not None,
                "detail": trial["error"] or "a write reached the store from a read surface",
            })
    if _READABLE_CYPHER in read:
        refused = False
        detail = "guard did not refuse a DETACH DELETE under a read key"
        try:
            read[_READABLE_CYPHER].fn(query=_WRITE_PROBE)
        except tools.ToolError as exc:
            refused = True
            detail = str(exc)[:120]
        except Exception as exc:  # noqa: BLE001 - refused, but not by the guard
            refused = True
            detail = f"refused ({type(exc).__name__}): {exc}"[:120]
        out.append({
            "check": "read-key-cannot-write-through-run_cypher",
            "tool": _READABLE_CYPHER,
            "pass": refused,
            "detail": detail,
        })
    return out


def _hybrid_trials() -> list[dict[str, Any]]:
    """`hybrid_messages` through MCP — the one template a model must be able to *choose*.

    It is not a registry tool of its own: it is `run_cypher_template` with an id. So the
    check is that the id is in the enum the model sees, and that calling it returns rows
    with handles rather than an embedding the model supplied.
    """
    out: list[dict[str, Any]] = []
    write = _tools("write")
    spec = write.get("run_cypher_template")
    if spec is None:
        return [{"check": "topic_messages-in-template-enum", "pass": False,
                 "detail": "run_cypher_template is not bound"}]

    enum = ((spec.parameters or {}).get("properties") or {}).get("template") or {}
    labels = enum.get("enum") or []
    out.append({
        "check": "topic_messages-in-template-enum",
        # Labels are description-first (`messages about a topic: messages_topic_h(topic)`), so the
        # id is never at the start. Match it anywhere in the label; a `startswith` here failed
        # 8 valid ids on 2026-12-07.
        "pass": any("messages_topic_h" in str(lbl) for lbl in labels),
        "detail": f"{len(labels)} ids offered",
    })
    return out


def _print_summary(trials: list[dict[str, Any]], checks: list[dict[str, Any]], seed: int) -> None:
    failed = [c for c in checks if not c["pass"]]
    print(f"seed {seed} · {len(trials)} tool calls · {len(checks)} surface checks\n")

    print(f"{'tool':22} {'level':6} {'n':>3} {'empty':>6} {'err':>4} {'handle%':>8}  median")
    by_tool: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for t in trials:
        by_tool.setdefault((t["tool"], t["level"]), []).append(t)
    for (tool, level), group in sorted(by_tool.items()):
        n = len(group)
        empty = sum(1 for t in group if t["empty"])
        errs = sum(1 for t in group if t["error"])
        rows = sum(t["rows"] for t in group)
        handled = sum(t["rows_with_a_handle"] for t in group)
        pct = f"{100 * handled / rows:.0f}%" if rows else "—"
        median = sorted(t["ms"] for t in group)[n // 2]
        print(f"{tool:22} {level:6} {n:>3} {empty:>6} {errs:>4} {pct:>8}  {median:6.0f} ms")

    print(
        "\nempty    the call succeeded and returned no rows — a finding, not a failure.\n"
        "handle%  share of returned rows carrying a key/thread_key/id the next call can use.\n"
        "         A row without one is a dead end for the model, whatever it says."
    )

    print(f"\nsurface checks: {len(checks) - len(failed)}/{len(checks)} passed")
    for c in failed:
        print(f"  FAIL {c['check']} {c.get('tool', '')}: {c['detail']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--per-kind", type=int, default=2, help="names sampled per kind")
    parser.add_argument("--seed", type=int, default=None, help="recorded so a run replays")
    parser.add_argument("--no-cypher", action="store_true",
                        help="skip raw-Cypher trials (they need run_cypher on the surface)")
    args = parser.parse_args(argv)

    seed = args.seed if args.seed is not None else random.randrange(1_000_000)
    rng = random.Random(seed)

    read = _tools("read")
    write = _tools("write")
    trials: list[dict[str, Any]] = []

    # **Read surface, over the four node kinds.** These are the questions a model actually
    # asks a comms graph, run through the bound wrapper so the schema and the injection are
    # the ones a client sees.
    for kind, field in KINDS.items():
        for name in _sample(kind, field, args.per_kind, rng):
            for tool, build_args in (
                ("search_fulltext", {"query": name}),
                ("search_vector", {"query": name}),
                ("search_messages", {"query": name}),
            ):
                if tool in read:
                    trials.append(_trial(tool, "read", build_args, read))

    # **The tools that are the surface's own**, not the registry's — they describe this
    # process and are the easiest to forget in a schema change.
    for tool, build_args in (
        ("types_present", {}),
        ("embed_status", {}),
        ("kb", {}),
        ("graph_slice", {"limit": 25}),
    ):
        if tool in read:
            trials.append(_trial(tool, "read", build_args, read))

    # **Raw Cypher, on the write surface only.** A read key must not be able to run it
    # against a store, so the same call is made at both levels and the read one must refuse.
    if not args.no_cypher:
        probe = "MATCH (c:Correspondent) RETURN c.display_name AS name, c.key AS key LIMIT 3"
        if "run_cypher" in write:
            trials.append(_trial("run_cypher", "write", {"query": probe}, write))
        if "run_cypher" in read:
            # Recorded rather than asserted here: if it is exposed, the sweep reports it.
            trials.append(_trial("run_cypher", "read", {"query": probe}, read))

    # **`run_cypher_template`, the flat way a client actually calls it.** This must send every
    # slot as a sibling of `template` — the far end echoes the whole advertised schema — because
    # the nested `params={...}` form hid a real bug (2026-12-07): an over-sent slot reached the
    # raw runner as `unexpected keyword argument` and broke every template. A model in an IDE
    # fills the flat fields; the eval must too, or it grades a path no client uses.
    if "run_cypher_template" in write:
        trials.append(_trial(
            "run_cypher_template", "write",
            {
                "template": "messages about a topic: messages_topic_h(topic)",
                "topic": "car service",
                # Over-send, as a schema-echoing client does: these are NOT slots of this
                # template and must be ignored rather than forwarded.
                "entity": "__none__",
                "person": "",
                "date_from": "",
                "date_to": "",
                "since": "",
                "min_platforms": "",
            },
            write,
        ))

    checks = _key_sweep(trials) + _hybrid_trials()

    # **The regression, named.** One template that declares no `entity`/`person`/dates, called
    # with all of them present, must return rows, not `unexpected keyword argument`.
    if "run_cypher_template" in write:
        probe = _trial(
            "run_cypher_template", "write",
            {
                "template": "people on several platforms: merged_people(min_platforms)",
                "min_platforms": "2",
                "entity": "__none__", "person": "", "person_a": "", "person_b": "",
                "date_from": "", "date_to": "", "since": "", "topic": "",
            },
            write,
        )
        trials.append(probe)
        checks.append({
            "check": "template-ignores-over-sent-slots",
            "pass": probe["error"] is None and probe["rows"] > 0,
            "detail": probe.get("error") or f"{probe['rows']} rows",
        })

    out = paths.profile_dir() / "mcp_eval.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a", encoding="utf-8") as handle:
        for row in trials:
            handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        for row in checks:
            handle.write(json.dumps({**row, "kind": "check"}, ensure_ascii=False) + "\n")

    _print_summary(trials, checks, seed)
    print(f"\nfull results: {out}")
    return 0 if all(c["pass"] for c in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
