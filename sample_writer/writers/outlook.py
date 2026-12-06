"""Outlook. Not synthesizable in pure Python — copy the committed fixture.

`tests/fixtures/outlook/Outlook.pst` is a **real Outlook 2019 mailbox** exported from a
Microsoft 365 account: Inbox, Sent Items, Junk Email, no real correspondence beyond
shell accounts. Building a `.pst` by hand would be a lie dressed up as a sample, so this
writer copies instead of generates.

It is a better test than the Aspose demo it replaced because it carries what Exchange
actually stamps: an X.500 `legacyExchangeDN` in `PR_RECEIVED_BY_EMAIL_ADDRESS`, a MAPI
alias in `PR_SENT_REPRESENTING_SMTP_ADDRESS`, transport headers on received mail and
none on Sent Items, and HTML bodies opening with a `<style>` block. Each of those was a
real parser bug (`outlook_pst._owner_evidence`, `_body`).
"""
from __future__ import annotations

import shutil
from pathlib import Path
from random import Random

from .. import config
from ..plan import Plan
from ..world import World

KIND = "outlook"
FIXTURE = (Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "outlook"
           / "Outlook.pst")


def write_copy(plan: Plan, world: World, out_dir: Path, rng: Random,
               filer) -> Path:
    """Copy the committed `.pst` to `out/outlook/Outlook.pst`.

    **Flat, not nested in `outlook_copy/`.** A real Outlook export is a single file the
    user drags in; wrapping it in a folder made the demo tree misrepresent that.
    """
    target = filer.file(out_dir, "Outlook.pst")
    if not FIXTURE.exists():
        raise FileNotFoundError(f"committed fixture missing: {FIXTURE}")
    shutil.copy2(FIXTURE, target)
    return target


WRITERS = {"copy": write_copy}


def write(plan: Plan, world: World, root_for, filer) -> list[Path]:
    """`root_for(variant)` gives each variant's output root — demo or alternate."""
    rng = Random(f"{world.seed}:{plan.platform}")
    made: list[Path] = []
    for variant in config.VARIANTS[KIND]:
        produced = WRITERS[variant](plan, world, root_for(variant), rng, filer)
        made.extend(produced if isinstance(produced, list) else [produced])
    return made
