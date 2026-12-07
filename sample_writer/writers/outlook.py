"""Outlook. Not synthesizable in pure Python — copy the committed fixture.

`sample_writer/in/backup.pst` is a **real Outlook mailbox** exported from Outlook
desktop: Inbox, Sent Items, Junk Email. Building a `.pst` by hand would be a lie
dressed up as a sample, so this writer copies instead of generates.

It carries what Exchange actually stamps: an X.500 `legacyExchangeDN` in
`PR_RECEIVED_BY_EMAIL_ADDRESS`, a MAPI alias in `PR_SENT_REPRESENTING_SMTP_ADDRESS`,
transport headers on received mail and none on Sent Items, and HTML bodies opening
with a `<style>` block. Each of those was a real parser bug
(`outlook_pst._owner_evidence`, `_body`).
"""
from __future__ import annotations

import shutil
from pathlib import Path
from random import Random

from .. import config
from ..plan import Plan
from ..world import World

KIND = "outlook"
# **The source and the emitted name are both `backup.pst`.** Outlook's default export
# filename is `backup.pst`, so a real user hands over exactly that — the writer should
# reproduce the shape they receive, not a fixture-only `Outlook.pst`.
FIXTURE = (Path(__file__).resolve().parents[1] / "in" / "backup.pst")
PST_NAME = "backup.pst"


def write_copy(plan: Plan, world: World, out_dir: Path, rng: Random,
               filer) -> Path:
    """Copy the real `.pst` to `out/outlook/backup.pst`.

    **Flat, not nested in `outlook_copy/`.** A real Outlook export is a single file the
    user drags in; wrapping it in a folder made the demo tree misrepresent that.
    """
    target = filer.file(out_dir, PST_NAME)
    if not FIXTURE.exists():
        raise FileNotFoundError(f"source .pst missing: {FIXTURE}")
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
