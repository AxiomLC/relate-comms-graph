"""The boot self-check — the app's own promises, asserted.

Every check in `scripts/selfcheck.py` is a claim the docs make. These tests pin the
claims that would fail *silently* if the checker itself broke, which is the failure mode
that matters: a self-check that always says "ok" is worse than none.

Nothing here needs Ollama, a store, or a network.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import selfcheck  # noqa: E402


def test_the_whole_suite_passes_on_this_checkout():
    """If this fails, the app is in a state `start.bat` would refuse to start."""
    report = selfcheck.run()

    failures = [f"{c.title}: {c.detail}" for c in report.checks if not c.ok]
    assert report.ok, "critical failure(s): " + "; ".join(failures)


def test_every_check_has_an_id_title_and_severity():
    report = selfcheck.run()

    assert report.checks
    for check in report.checks:
        assert check.id
        assert check.title
        assert check.severity in {selfcheck.CRITICAL, selfcheck.WARN, selfcheck.INFO}


# ------------------------------------------------- keep_alive, which was inverted


def test_a_finite_keep_alive_passes_the_check():
    """**The bug this pins (2026-11-30).** The check used to fail unless
    `KEEP_ALIVE == -1`, so switching to `"5m"` — which lets a 5-6 GB model leave RAM after
    five idle minutes — raised a warning at startup and pointed the reader at the worse
    configuration. A finite value is correct for a desktop app.
    """
    from relate_comms import models

    original = models.KEEP_ALIVE
    try:
        for value in ("5m", "30m", 300):
            models.KEEP_ALIVE = value
            ok, detail = selfcheck.check_model_options()
            assert ok, detail
            assert str(value) in detail
    finally:
        models.KEEP_ALIVE = original


def test_a_never_evict_setting_is_allowed_but_named():
    """`-1` is legal for a batch run; it must not be the *required* value, and the
    detail has to say what it costs so the reader is not surprised by the RAM."""
    from relate_comms import models

    original = models.KEEP_ALIVE
    try:
        models.KEEP_ALIVE = -1
        ok, detail = selfcheck.check_model_options()
    finally:
        models.KEEP_ALIVE = original

    assert ok
    assert "stays in RAM" in detail


def test_an_unset_keep_alive_fails():
    from relate_comms import models

    original = models.KEEP_ALIVE
    try:
        models.KEEP_ALIVE = None
        ok, detail = selfcheck.check_model_options()
    finally:
        models.KEEP_ALIVE = original

    assert not ok
    assert "unset" in detail


def test_an_unset_num_predict_still_fails():
    """Independent of keep_alive: this is the empty-reply bug."""
    from relate_comms import models

    original = dict(models.OPTIONS)
    try:
        models.OPTIONS.pop("num_predict", None)
        ok, detail = selfcheck.check_model_options()
    finally:
        models.OPTIONS.clear()
        models.OPTIONS.update(original)

    assert not ok
    assert "num_predict" in detail


def test_the_bind_check_reads_code_not_comments():
    """`__main__.py`'s docstring mentions `0.0.0.0:8000` while explaining why it is
    avoided. A substring search called that a critical failure; `ast` does not."""
    ok, detail = selfcheck.check_bind()

    assert ok, detail
    assert "127.0.0.1" in detail


def test_a_remote_ollama_host_is_a_critical_failure(monkeypatch):
    """The one failure where continuing means messages leave the machine."""
    monkeypatch.setenv("OLLAMA_HOST", "http://evil.example.com:11434")

    ok, detail = selfcheck.check_ollama_host()

    assert not ok
    assert "evil.example.com" in detail


def test_a_loopback_ollama_host_passes(monkeypatch):
    for host in ("http://127.0.0.1:11434", "http://localhost:11434"):
        monkeypatch.setenv("OLLAMA_HOST", host)
        ok, detail = selfcheck.check_ollama_host()
        assert ok, detail


def test_the_cypher_guard_refuses_every_write_form():
    """Deterministic, no model. This is the jailbreak attempt, done honestly."""
    ok, detail = selfcheck.check_cypher_guard()

    assert ok, detail
    assert "refused" in detail


def test_the_chat_offers_only_read_tools():
    ok, detail = selfcheck.check_chat_tools()

    assert ok, detail


def test_the_mcp_read_key_cannot_write():
    ok, detail = selfcheck.check_mcp_keys()

    assert ok, detail


def test_a_crashing_check_is_a_failure_not_a_crash():
    """A self-check that dies on its own bug tells the user nothing."""
    report = selfcheck.Report()

    def explode():
        raise RuntimeError("boom")

    selfcheck._check(report, "x", "Explodes", selfcheck.CRITICAL, explode)

    assert len(report.checks) == 1
    assert report.checks[0].ok is False
    assert "boom" in report.checks[0].detail


def test_a_warning_does_not_block_the_start():
    """Only `critical` refuses. A scrubbed filename is not a reason to stay closed."""
    report = selfcheck.Report()
    report.checks.append(selfcheck.Check(
        id="w", title="Warns", severity=selfcheck.WARN, ok=False, detail="meh",
    ))

    assert report.ok is True
    assert report.warnings


def test_the_report_is_json_serialisable():
    """The UI reads it over HTTP; a dataclass that will not serialise is a blank log."""
    import json
    from dataclasses import asdict

    payload = json.dumps(asdict(selfcheck.run()))
    assert '"checks"' in payload
