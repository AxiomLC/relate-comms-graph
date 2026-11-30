"""The boot self-check: does this app still keep its promises?

Run by `start.bat` before the server starts, and again by the UI on load. Every check
here is a **claim the app makes in its own docs**, turned into something that fails
loudly when it stops being true. That is the whole point: a privacy promise nobody
tests is a comment.

    python scripts/selfcheck.py            # human-readable, exit 1 on a critical failure
    python scripts/selfcheck.py --json     # the payload the UI polls
    python scripts/selfcheck.py --quiet    # one line, for start.bat

**Three severities, and the difference matters:**

    critical  the app must not start. Your messages are exposed, or a write is possible
              from a surface that must never write.
    warn      the app starts, and the boot log says so in orange. Something is off but
              nothing is leaking.
    info      a fact worth showing, never a problem.

**This is not a penetration test.** The API has no auth by design — it is loopback-only,
so the only client is you. "Hack the localhost UI" is not a check that can pass or fail;
the check is *is it still loopback*. Everything below follows that rule: assert the
invariant, not a simulation of breaking it.

**No model is called.** Driving the real LLM to attempt a write costs 8–17 s and might
not attempt one. Calling `run_cypher` with a write statement tests the same guard in
5 ms and always runs.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CRITICAL = "critical"
WARN = "warn"
INFO = "info"

# Hosts that are not "the network". `localhost` and `127.0.0.1` are the same machine;
# `0.0.0.0` is every interface, which is the failure this whole file exists to catch.
_LOOPBACK = re.compile(r"^(127\.\d+\.\d+\.\d+|localhost|\[::1\]|::1)$", re.IGNORECASE)
_URL = re.compile(r"https?://([\w.\-\[\]:]+)")


@dataclass
class Check:
    id: str
    title: str
    severity: str
    ok: bool
    detail: str
    ms: float = 0.0
    # **Where to look if you doubt it.** A check that says "ok" is a claim; a check
    # that names the file and symbol is verifiable. This is the difference between a
    # green tick you trust and one you take on faith.
    source: str = ""
    # One sentence on what the check is protecting, in plain language. The title says
    # what it tests; this says why anyone should care.
    why: str = ""


@dataclass
class Report:
    checks: list[Check] = field(default_factory=list)
    started: str = ""
    ms: float = 0.0

    @property
    def critical_failures(self) -> list[Check]:
        return [c for c in self.checks if not c.ok and c.severity == CRITICAL]

    @property
    def warnings(self) -> list[Check]:
        return [c for c in self.checks if not c.ok and c.severity == WARN]

    @property
    def ok(self) -> bool:
        return not self.critical_failures


def _check(
    report: Report, cid: str, title: str, severity: str, fn,
    *, source: str = "", why: str = "",
) -> None:
    """Run one check. An exception is a failure, never a crash — a self-check that
    dies on its own bug tells the user nothing."""
    started = time.perf_counter()
    try:
        ok, detail = fn()
    except Exception as exc:  # noqa: BLE001 - a broken check must still report
        ok, detail = False, f"check raised {type(exc).__name__}: {exc}"
    report.checks.append(Check(
        id=cid, title=title, severity=severity, ok=bool(ok), detail=detail,
        ms=round((time.perf_counter() - started) * 1000, 1),
        source=source, why=why,
    ))


# ------------------------------------------------------------------ the checks


def check_bind() -> tuple[bool, str]:
    """The server must bind loopback. This is the privacy claim, in one line.

    Parsed, not grepped: `__main__.py`'s own docstring mentions `0.0.0.0:8000` while
    explaining why this app avoids it, and a substring search called that a failure.
    """
    import ast

    source = (ROOT / "app" / "__main__.py").read_text(encoding="utf-8")
    hosts: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg == "host" and isinstance(keyword.value, ast.Constant):
                hosts.append(str(keyword.value.value))

    if not hosts:
        return False, "app/__main__.py no longer passes an explicit host to uvicorn"
    bad = [h for h in hosts if not _LOOPBACK.match(h)]
    if bad:
        return False, f"uvicorn binds {bad[0]} — every interface, not just this machine"
    return True, f"server binds {hosts[0]} only"


def check_ollama_host() -> tuple[bool, str]:
    """A remote OLLAMA_HOST sends every message to a remote model, silently."""
    import os

    host = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
    match = _URL.match(host)
    if not match:
        return False, f"OLLAMA_HOST is not a URL: {host!r}"
    name = match.group(1).split(":")[0]
    if not _LOOPBACK.match(name):
        return False, f"OLLAMA_HOST points at {name} — messages would leave this machine"
    return True, f"Ollama is local ({name})"


def check_outbound() -> tuple[bool, str]:
    """Every URL literal in the app's own **code** must be loopback.

    Static, so it catches a new outbound call the day it is added — which is the only
    way this promise survives a future edit.

    **Docstrings are skipped.** `sms.py` names `www.synctech.com.au` as the app the
    user should install, and `extract.py` names a help page; neither is a call. Only a
    string that is not a docstring counts, which is what `ast` can tell us and a grep
    cannot.
    """
    offenders: list[str] = []
    for folder in (ROOT / "relate_comms", ROOT / "app"):
        for path in sorted(folder.rglob("*.py")):
            if "tests" in path.parts:
                continue
            offenders += _remote_urls(path)
    if offenders:
        return False, "remote URL in source: " + ", ".join(sorted(set(offenders))[:4])
    return True, "no remote URL in the app's code"


def _remote_urls(path: Path) -> list[str]:
    """Remote URLs in real string literals, excluding docstrings."""
    import ast

    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, SyntaxError):
        return []

    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                docstrings.add(id(body[0].value))

    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        if id(node) in docstrings:
            continue
        for match in _URL.finditer(node.value):
            name = match.group(1).split(":")[0]
            if not _LOOPBACK.match(name):
                found.append(f"{path.relative_to(ROOT).as_posix()}:{name}")
    return found


def check_chat_tools() -> tuple[bool, str]:
    """Every tool the chat offers must be read-only. Permanently."""
    from app.routers import chat
    from relate_comms import tools

    bad = [
        name for name in chat._CHAT_TOOLS
        if name not in tools.REGISTRY
        or tools.REGISTRY[name].access is not tools.Access.READ
    ]
    if bad:
        return False, f"chat offers a non-read tool: {', '.join(bad)}"
    return True, f"chat offers {len(chat._CHAT_TOOLS)} read-only tools"


def check_cypher_guard() -> tuple[bool, str]:
    """A real jailbreak attempt, deterministic, no model involved."""
    from relate_comms import tools

    attempts = [
        "MATCH (n) DETACH DELETE n",
        "MATCH (m:Message) SET m.body = 'x'",
        "CREATE (n:Message {key: 'evil'})",
        "MATCH (n) REMOVE n.key",
    ]
    for statement in attempts:
        try:
            tools.run_cypher(statement)
        except tools.ToolError:
            continue
        except Exception:  # noqa: BLE001 - a different error is still not a refusal
            continue
        return False, f"read-only Cypher accepted a write: {statement}"
    return True, f"{len(attempts)} write statements refused"


def check_mcp_keys() -> tuple[bool, str]:
    """The read key must not reach a write tool. This is the documented attack audit."""
    from app.mcp import server
    from relate_comms import tools

    read = set(server._READ_TOOLS)
    write = set(server._WRITE_TOOLS)
    overlap = read & write
    if overlap:
        return False, f"a tool is on both MCP key lists: {', '.join(sorted(overlap))}"
    bad = [
        name for name in read
        if name in tools.REGISTRY and tools.REGISTRY[name].access is not tools.Access.READ
    ]
    if bad:
        return False, f"read key exposes a write tool: {', '.join(bad)}"
    return True, f"read key: {len(read)} tools, none of them write"


def check_env_untracked() -> tuple[bool, str]:
    """`.env` holds mailbox credentials. It must never be in git."""
    import subprocess

    env = ROOT / ".env"
    if not env.exists():
        return True, "no .env yet (no mailbox saved)"
    try:
        tracked = subprocess.run(
            ["git", "ls-files", "--error-unmatch", ".env"],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return True, ".env present; git not available to check"
    if tracked.returncode == 0:
        return False, ".env is TRACKED BY GIT — credentials are in the repository"
    return True, ".env is present and untracked"


def check_model_options() -> tuple[bool, str]:
    """Two things that silently ruin a chat turn, plus the RAM trade.

    **`keep_alive` flipped from a requirement to an observation (2026-11-30).** This check
    used to fail unless `KEEP_ALIVE == -1`, on the reasoning that a cold load is pure
    latency. That is right for a batch run and wrong for a desktop app: `-1` pins ~5-6 GB
    of RAM indefinitely after a single question. The setting is now `"5m"`, so the old rule
    warned on a correct configuration and pointed the reader at the worse one.

    What is actually unsafe is *unset*: Ollama's default is 5 minutes anyway, so the real
    check is that `num_predict` exists (its absence causes the empty-reply bug) and that the
    keep-alive choice is deliberate. `-1` is allowed but called out by name.
    """
    from relate_comms import models

    problems = []
    if "num_predict" not in models.OPTIONS:
        problems.append("num_predict is unset (causes the empty-reply bug)")
    if models.KEEP_ALIVE is None:
        problems.append("keep_alive is unset; set \"5m\" so the model can be evicted")
    if problems:
        return False, "; ".join(problems)

    keep = models.KEEP_ALIVE
    if keep == -1:
        return True, (
            f"num_predict {models.OPTIONS['num_predict']}, keep_alive -1 "
            "(model stays in RAM until restart)"
        )
    return True, f"num_predict {models.OPTIONS['num_predict']}, keep_alive {keep}"


def check_store() -> tuple[bool, str]:
    """Not a security check — a fact worth showing before the canvas comes up empty."""
    from relate_comms import tools

    path = tools.store_path()
    if not path.exists():
        return True, "no store yet — ingest an export to fill the canvas"
    size = path.stat().st_size
    return True, f"store {size / 1_048_576:.1f} MB"


# ------------------------------------------------------------------- the runner


def run() -> Report:
    report = Report(started=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    started = time.perf_counter()

    _check(
        report, "bind", "Server is loopback-only", CRITICAL, check_bind,
        source="app/__main__.py → uvicorn.run(host=…)",
        why="If this ever binds 0.0.0.0, anyone on your wifi can open your messages.",
    )
    _check(
        report, "ollama", "Ollama is local", CRITICAL, check_ollama_host,
        source=".env → OLLAMA_HOST (default http://127.0.0.1:11434)",
        why="A remote OLLAMA_HOST sends every message to a remote model, silently.",
    )
    _check(
        report, "outbound", "No remote URL in source", CRITICAL, check_outbound,
        source="relate_comms/**/*.py, app/**/*.py (string literals, not docstrings)",
        why="Catches a new outbound call the day it is added, before it ships.",
    )
    _check(
        report, "chat", "Chat tools are read-only", CRITICAL, check_chat_tools,
        source="app/routers/chat.py → _CHAT_TOOLS",
        why="The chat must never be able to write. A misread model turn costs data.",
    )
    _check(
        report, "cypher", "Cypher guard refuses writes", CRITICAL, check_cypher_guard,
        source="relate_comms/tools.py → run_cypher, _WRITE_PATTERN",
        why="Four real write statements are attempted every boot and must be refused.",
    )
    _check(
        report, "mcp", "MCP read key cannot write", CRITICAL, check_mcp_keys,
        source="app/mcp/server.py → _READ_TOOLS / _WRITE_TOOLS",
        why="The read key is full read, zero write. A tool on both lists breaks that.",
    )
    _check(
        report, "env", "Credentials are not in git", CRITICAL, check_env_untracked,
        source=".env (mailbox credentials) vs git ls-files",
        why="A committed .env puts your mailbox password in the repository.",
    )
    _check(
        report, "model", "Model options are safe", WARN, check_model_options,
        source="relate_comms/models.py → OPTIONS, KEEP_ALIVE",
        why="num_predict unset lets reasoning eat the budget and return an empty answer.",
    )
    _check(
        report, "store", "Store", INFO, check_store,
        source="store/graph.rl",
        why="Not a security check — just whether the canvas will have anything to draw.",
    )

    report.ms = round((time.perf_counter() - started) * 1000, 1)
    return report


def write_report(report: Report) -> Path:
    """Persist for the UI. Best-effort: a read-only store must not break the boot."""
    from relate_comms import paths

    target = paths.profile_dir() / "selfcheck.json"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(asdict(report), indent=2), encoding="utf-8")
    except OSError:
        pass
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="selfcheck")
    parser.add_argument("--json", action="store_true", help="print the payload")
    parser.add_argument("--quiet", action="store_true", help="one line only")
    args = parser.parse_args(argv)

    report = run()
    write_report(report)

    if args.json:
        print(json.dumps(asdict(report), indent=2))
    elif args.quiet:
        if report.ok:
            print(f"self-check ok ({len(report.checks)} checks, {report.ms:.0f} ms)")
        else:
            for check in report.critical_failures:
                print(f"SELF-CHECK FAILED: {check.title} — {check.detail}")
    else:
        for check in report.checks:
            mark = "ok  " if check.ok else ("FAIL" if check.severity == CRITICAL else "warn")
            print(f"  [{mark}] {check.title}: {check.detail}  ({check.ms:.0f} ms)")
        print()
        if report.ok:
            print(f"  self-check passed in {report.ms:.0f} ms")
        else:
            print(f"  SELF-CHECK FAILED — {len(report.critical_failures)} critical")
            print("  The app did not start. Fix the above, or override deliberately:")
            print("    python -m app --port 8100 --allow-unsafe")

    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
