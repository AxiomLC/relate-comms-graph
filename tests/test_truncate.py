"""Truncating the store.

Two rules that matter, and both are "the profile facts go with the graph":

  - **the dedup manifest**, or the next ingest skips every file it has ever seen and
    produces an empty graph that looks like a successful run
  - **the identity**, or `ingest._owner_forms` unions the dead owner into every
    platform's match list and labels the wrong person as `is_self`

Both are derived again from the export by the next ingest, which is correct because the
store it would be continuing no longer exists.

Run: python -m pytest tests -q
"""
from __future__ import annotations

import pytest

from relate_comms import manifest, paths, tools

pytestmark = pytest.mark.slow


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    """A throwaway store, profile and spool, so nothing real is touched."""
    store = tmp_path / "graph.rl"
    profile = tmp_path / "profile"
    spool = tmp_path / "spool" / "real"

    monkeypatch.setattr(paths, "store_path", lambda: store)
    monkeypatch.setattr(paths, "profile_dir", lambda: profile)
    monkeypatch.setattr(paths, "real_dir", lambda: spool)

    store.write_text("graph", encoding="utf-8")
    profile.mkdir()
    (profile / "identity.json").write_text("{}", encoding="utf-8")
    manifest.record(profile, "abc", platform="telegram", path="p",
                    messages=1, threads=1, bytes_=1)
    (spool / "telegram").mkdir(parents=True)
    (spool / "telegram" / "result.json").write_text("{}", encoding="utf-8")
    return tmp_path


def test_needs_confirm(sandbox):
    with pytest.raises(tools.ToolError, match="confirm=true"):
        tools.truncate_store(write_enabled=True, confirm=False)
    assert paths.store_path().exists(), "a refused call must not delete anything"


def test_needs_write(sandbox):
    with pytest.raises(tools.ToolError, match="write access is disabled"):
        tools.truncate_store(write_enabled=False, confirm=True)
    assert paths.store_path().exists()


def test_removes_graph_manifest_and_identity(sandbox):
    result = tools.truncate_store(write_enabled=True, confirm=True)
    assert not paths.store_path().exists()
    assert not (paths.profile_dir() / manifest.MANIFEST_FILE).exists()
    assert not (paths.profile_dir() / "identity.json").exists()
    assert result["store_exists"] is False
    assert len(result["removed"]) == 3


def test_identity_goes_even_when_the_caller_did_not_ask(sandbox):
    """**The owner is not a preference.** Keeping it across a wipe is how a sample world's
    owner (a fictional name) reached a real store's match list: `_owner_forms` unions the
    stored owner into every platform, so the name is compared against real senders.

    There is no flag to keep it. If this test ever needs one, the rule has been undone.
    """
    assert (paths.profile_dir() / "identity.json").exists(), "fixture precondition"
    tools.truncate_store(write_enabled=True, confirm=True)
    assert not (paths.profile_dir() / "identity.json").exists()


def test_keeps_the_spool_by_default(sandbox):
    """The downloads are the user's, not the graph's."""
    tools.truncate_store(write_enabled=True, confirm=True)
    assert (paths.real_dir() / "telegram" / "result.json").exists()


def test_can_drop_the_spool_when_asked(sandbox):
    tools.truncate_store(write_enabled=True, confirm=True, also_spool=True)
    assert not (paths.real_dir() / "telegram" / "result.json").exists()


def test_a_missing_store_is_not_an_error(sandbox):
    paths.store_path().unlink()
    result = tools.truncate_store(write_enabled=True, confirm=True)
    assert result["store_exists"] is False
    assert any("did not exist" in item for item in result["kept"])
