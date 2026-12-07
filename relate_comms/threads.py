"""Email thread identity — one rule shared by the IMAP and `.pst` adapters.

WHY THIS MODULE EXISTS
----------------------
Both email adapters previously computed a thread key independently and *differently*,
and both were wrong for a real mailbox:

  * `outlook_pst` tried `conversation_index` first. In a real Outlook PST that value is
    **unique per message**, so every mail became its own thread — 62 messages, 62
    threads, every conversation shredded.
  * `email_imap` tried `References` → `In-Reply-To` → subject, but never included the
    *other party*. Two unrelated conversations that happened to share a subject
    (`watch worth a look` with Alice and with Bob) collapsed into one thread.

THE RULE
--------
`thread_key(subject, party)` = a hash of the **normalised subject** and the **one
non-owner correspondent** of the message:

  * received mail  → the sender
  * sent mail      → the recipient (`PR_DISPLAY_TO`; To: header over IMAP)

So a received `Re: X` from Alice and a sent `X` to Alice fold into ONE thread, while a
`X` to Bob is a SEPARATE thread — same subject, different party. No time window: a
subject that recurs a year later with the same party is still that conversation.

**A cc'd party does not split the key.** The key uses the single primary party; a cc is
added later as a `WITH` participant by the writer. If a cc'd address later *replies*, its
message's own `From` makes it the primary party of a message with that subject, and the
same rule mints its separate thread then — "silent cc: no thread; cc who replies: own
thread", with no new edge type.

PRIORITY (each adapter decides what it can supply)
--------------------------------------------------
1. `references` / `in-reply-to` — authoritative when present, so they win outright.
2. `(subject, party)` — this module's `thread_key`, the workhorse for a PST whose Sent
   side has no headers at all.
3. empty subject → key on the party alone (a conversation with no subject is still one
   conversation with that person).

WHY `conversation_index` IS NOT USED HERE
-----------------------------------------
It is a per-message value in the PSTs this app sees, so it can never group anything. The
adapter may still pass it as the *single mailing-list exception* (see `outlook_pst`) but
that is deliberately not this function's concern.
"""
from __future__ import annotations

import hashlib
import re

# `Re:`, `Fw:`, `Fwd:`, and the common non-English reply/forward prefixes, with an
# optional counter (`Re[2]:`, `Re(2):`) and repeated/space-separated runs. Applied
# repeatedly until the string stops shrinking, so `Re: Re: RE: X` folds to `X`.
_PREFIX = re.compile(
    r"^\s*(?:re|fw|fwd|aw|sv|vs|antw|wg|tr)\s*(?:\[\d+\]|\(\d+\))?\s*:\s*",
    re.IGNORECASE,
)
# A trailing `(was: old subject)` some clients append when the subject changes.
_WAS = re.compile(r"\s*\((?:was|was:)\s*[^)]*\)\s*$", re.IGNORECASE)
# A leading `[list-name]` tag on mailing-list mail. Kept OUT of the subject key on
# purpose: the list tag is the same on every list message and would otherwise be the
# only thing distinguishing unrelated subjects.
_LIST_TAG = re.compile(r"^\s*\[[^\]]{1,40}\]\s*")


def normalise_subject(raw: str | None) -> str:
    """Strip every `Re:`/`Fw:` prefix, a leading `[list]` tag, and a `(was: …)` tail.

    Returns whitespace-collapsed, case-preserved text. Case is preserved on purpose:
    the caller may want a display title, and the key hashes the result so a casefold is
    applied separately in `thread_key`. An empty result means "no usable subject".
    """
    text = (raw or "").strip()
    if not text:
        return ""
    # Only strip a list tag when it *leads*; an interior `[x]` is part of the subject.
    text = _LIST_TAG.sub("", text)
    # Repeatedly drop a leading reply/forward prefix until none remains.
    while True:
        stripped = _PREFIX.sub("", text)
        if stripped == text:
            break
        text = stripped
    text = _WAS.sub("", text)
    return " ".join(text.split())


def _hash(material: str) -> str:
    return "thr_" + hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def thread_key(subject: str | None, party: str | None) -> str:
    """The one thread id for a `(subject, party)` pair.

    `party` must already be the **canonical** key of the single non-owner correspondent
    (e.g. `person:alice smith` or the lowercased address). The caller is responsible for
    excluding the owner — an owner-included key would make every self-only mail its own
    thread and defeat the fold.

    A missing subject still folds on the party (`subj-empty`), so a reply storm with a
    blank subject and one correspondent stays one thread. A missing party falls back to
    the subject alone — the last resort when neither side names anyone (rare).
    """
    base = normalise_subject(subject).casefold()
    party = (party or "").strip().casefold()
    if not base and not party:
        # Nothing to key on: a unique id so two such messages never collide.
        return _hash("empty")
    if base and party:
        return _hash(f"thr\x1f{base}\x1f{party}")
    if base:
        return _hash(f"subj\x1f{base}")
    return _hash(f"party\x1f{party}")
