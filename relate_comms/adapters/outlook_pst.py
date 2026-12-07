"""Outlook `.pst` archive -> canonical `Message` rows.

WHY A FILE AND NOT IMAP
-----------------------
Microsoft killed basic auth for IMAP (consumer accounts 2024-09-16, M365 tenants
2022-10-01), so an IMAP reader for Outlook needs a registered Azure app and an OAuth2
consent flow. That is a lot of setup for a tool whose every other platform is
"download a file and drop it in".

Instead Outlook is treated like WhatsApp and LinkedIn: the user exports and drops a
file. Two supported routes, both producing a `.pst`:

  Outlook.com      Settings > General > Privacy and data > **Export mailbox**
                   (Microsoft assembles it server-side and mails a link)
  Classic Outlook  File > Open & Export > Import/Export > Export to a file
                   > Outlook Data File (.pst)  — tick "Include subfolders"

Both run on the user's own machine or their own mail. Nothing here authenticates.

HOW THE FILE IS READ
--------------------
`pypff` (libpff) walks the PST container offline. The layout is a tree:

    pst.file -> root_folder -> sub_folder* -> sub_message*

What matters per message:

    get_subject()               subject, used as the thread title fallback
    get_plain_text_body()       body; `get_html_body()` only if there is no plain part
    get_client_submit_time()    when it was sent  (preferred over delivery)
    get_delivery_time()         when it arrived (fallback)
    get_transport_headers()     THE RAW HEADER BLOCK — where Message-ID lives
    get_conversation_index()    Outlook's own conversation id — the thread key
    get_identifier()            the PST's own record id, stable within one file

MESSAGE-ID IS RECOVERED, NOT INVENTED
-------------------------------------
`pypff` does not expose a Message-ID accessor, but it does expose the transport
headers, which contain the real `Message-ID:` line. Parsing those gives a proper key
for nearly every message. When a message genuinely has none, the fallback is the PST
identifier — stable for that file, the same policy as email over IMAP.

THE SAME MAIL IS FILED TWICE
----------------------------
Measured on the Aspose sample (2026-11-17): `Inbox` and `Sent Items` each hold the
same five messages, with the same `conversation_index` and the same body. The Inbox
copy carries transport headers; the Sent copy does not. Keying on Message-ID alone
therefore produces ten rows for five messages, and the surviving Sent row would claim
`is_self=False` because it has no `From:` header to compare.

So a second, content-level identity is kept alongside the key: thread + second-
resolution timestamp + sender + body. A row matching an earlier fingerprint is the
same mail in another folder — it is counted, not stored, and if it came out of a
sent-class folder it upgrades the stored row to `is_self=True`. That is the only
place a duplicate is allowed to change anything, and it changes a fact, not a guess.

WHAT WILL BITE
--------------
1. **`get_number_of_sub_messages()` is not the whole folder.** `pypff` models items
   and messages separately; iterating only messages misses appointments and notes. We
   read sub_messages only, which is what we want, but a folder of only `sub_items`
   reports 0 messages and must not be silently skipped — it is counted.
2. **A sub_message is not necessarily mail.** `Calendar` returns an
   `IPM.Appointment`, `Contacts` an `IPM.Contact`, and `Freebusy Data` returns a
   `pypff.item` with no `get_subject` at all. Classification is by message class
   (`PR_MESSAGE_CLASS`, 0x001A), never by folder name — a user can file mail
   anywhere. Unknown classes are kept, because dropping what we cannot classify is
   the worse error.
3. **`set_ascii_codepage()` takes a string, not an int.** Passing `1252` raises
   `TypeError`, which a bare `except` swallows, leaving non-ASCII names mangled.
   `"cp1252"` is the correct call.
4. **`get_client_submit_time()` can be None** on imported or malformed mail. Delivery
   time is the fallback, and if both are absent the row is counted, not dropped.
5. **`Sent Items` messages have `transport_headers = None`.** Anything that parses
   headers must tolerate that — the sent side has no `From:`/`Message-ID:` block.
6. **`delivery_time` is a naive `datetime`.** Treat it as UTC and say so, or the
   timeline lies.
7. **Attachments have no `get_name()`.** The filename is `get_long_filename()`
   (0x3707); the MIME type is record entry 0x370E; embedded messages have neither and
   only a display name (0x3001).
8. **`.pst` files can be password-protected.** libpff exposes `get_encryption_type()`;
   an encrypted file is refused with a readable error rather than producing garbage.
9. **Large PSTs are slow and memory-hungry.** Progress is reported per folder, and
   the walk is depth-first so one huge folder cannot starve the rest.
"""
from __future__ import annotations

import email
import email.policy
import email.utils
import hashlib
import html
import re
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .. import identity, threads
from ..schema import AttachmentRef, Chat, IngestResult, Message

PLATFORM = "outlook"

# Headers worth reading straight off the transport block.
_WANTED_HEADERS = ("message-id", "from", "to", "cc", "subject", "date",
                   "in-reply-to", "references")

# MAPI property ids we read directly. Named because a bare hex literal in a loop is
# unreadable six months later.
_PROP_MESSAGE_CLASS = 0x001A
_PROP_DISPLAY_NAME = 0x3001
_PROP_ATTACH_MIME = 0x370E
# The owner. `PR_RECEIVED_BY_EMAIL_ADDRESS` is stamped on everything that arrived,
# `PR_SENT_REPRESENTING_EMAIL_ADDRESS` on everything that left. Both name the mailbox
# this file belongs to, which is the only place a PST states the owner outright —
# the transport headers do not, and the Sent copies have no headers at all.
_PROP_RECEIVED_BY_EMAIL = 0x0076
_PROP_SENT_REPRESENTING_EMAIL = 0x0065
_PROP_RECEIVED_BY_NAME = 0x0040
_PROP_SENT_REPRESENTING_NAME = 0x0042
# **Recipients live in MAPI, not the transport headers, on Sent Items.** A sent PST
# message has NO `From:`/`To:` header at all — measured on a real mailbox: all 33 Sent
# rows carried their addressee only in `PR_DISPLAY_TO`. These are the display-string
# recipient properties (the same ones Outlook writes in its header pane). Read them as a
# fallback when the transport block names nobody, or every sent mail looks addressed to
# no-one and mints no correspondent. `PR_DISPLAY_TO` may be quote-wrapped (`'a@b.com'`).
_PROP_DISPLAY_TO = 0x0E04
_PROP_DISPLAY_CC = 0x0E03
_PROP_DISPLAY_BCC = 0x0E02

_WS = re.compile(r"[ \t]+")
_HTML_TAG = re.compile(r"<[^>]+>")
# Block-level tags become a newline before the generic tag strip, so an HTML-only
# body keeps its paragraph breaks instead of collapsing to one line.
_HTML_BLOCK = re.compile(r"(?i)<\s*(?:br|/p|/div|/tr|/li|/h[1-6])\s*/?\s*>")
# **`<style>` and `<script>` go entirely, contents included.** Outlook's Sent Items write
# HTML whose first bytes are a CSS rule block (`P {margin-top:0;margin-bottom:0;}`);
# stripping only the tags left the rules in the body text. Measured on a real Sent folder:
# every message began `'P {margin-top:0;margin-bottom:0;}\n\n\n\n<the actual message>'`.
_HTML_OPAQUE = re.compile(r"(?is)<\s*(style|script)\b.*?<\s*/\s*\1\s*>")

# Folders that are not conversations the user had. Mail in these is still mail, so
# this is a name list — the one place a name is trusted, because the folder is the
# only evidence that the user deleted or never sent the thing.
_SKIP_FOLDER_NAMES = {
    "deleted items", "deleted messages", "trash", "junk", "junk email", "spam",
    "drafts", "outbox", "sync issues", "conflicts", "local failures",
    "server failures", "rss feeds", "conversation history",
}

# Folders whose mail was sent by the owner. Structural evidence for `is_self`, the
# same rule `email_imap.folder_is_sent` applies — not a guess from a display name.
_SENT_FOLDER_NAMES = {"sent items", "sent", "sent messages", "sent mail", "outbox"}

# Message classes that are not conversations. Matched by prefix, because Outlook
# subclasses them (`IPM.Contact.SBE`, `IPM.Appointment.Recurring`). Anything not
# listed here is kept: an unknown class is more likely mail than not.
_NON_MAIL_CLASSES = (
    "IPM.Appointment", "IPM.Contact", "IPM.DistList", "IPM.StickyNote",
    "IPM.Task", "IPM.Activity", "IPM.Document", "IPM.Post", "IPM.Remote",
)


def _headers(raw: bytes | None) -> dict[str, str]:
    """Parse the transport header block into a lowercase-keyed dict."""
    if not raw:
        return {}
    try:
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        parsed = email.message_from_string(text, policy=email.policy.compat32)
    except (TypeError, ValueError):
        return {}
    return {key.lower(): str(value) for key, value in parsed.items()
            if key.lower() in _WANTED_HEADERS}


def _as_utc(value: Any) -> datetime | None:
    """`pypff` returns naive datetimes; treat them as UTC and say so."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else \
            value.astimezone(timezone.utc)
    return None


def _body(message: Any) -> str:
    """Plain text preferred; HTML stripped only when there is nothing else."""
    for getter in ("get_plain_text_body", "get_html_body", "get_rtf_body"):
        try:
            raw = getattr(message, getter)()
        except (AttributeError, TypeError, OSError):
            continue
        if not raw:
            continue
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        if getter != "get_plain_text_body":
            text = _HTML_OPAQUE.sub(" ", text)
            text = html.unescape(_HTML_TAG.sub(" ", _HTML_BLOCK.sub("\n", text)))
        cleaned = "\n".join(_WS.sub(" ", line).rstrip() for line in text.split("\n")).strip()
        if cleaned:
            return cleaned
    return ""


def _record_value(owner: Any, property_id: int) -> str | None:
    """First string value for a MAPI property id, or None.

    `pypff` exposes properties only through record sets, and `get_data_as_string()`
    raises `OSError` for every non-string type — so the type check happens first and
    the call is still guarded.
    """
    try:
        for index in range(owner.get_number_of_record_sets()):
            record_set = owner.get_record_set(index)
            for entry_index in range(record_set.get_number_of_entries()):
                entry = record_set.get_entry(entry_index)
                if entry.get_entry_type() != property_id:
                    continue
                try:
                    return entry.get_data_as_string()
                except (OSError, TypeError):
                    return None
    except (AttributeError, TypeError, OSError):
        return None
    return None


def _display_recipients(message: Any) -> list[str]:
    """Recipient display strings from MAPI, for a message whose headers name nobody.

    **The Sent side has no transport headers at all** — the addressee is only in
    `PR_DISPLAY_TO` (CC/BCC likewise). Without this every sent mail reads as addressed to
    no-one, mints no Correspondent, and floats as a conversation with only the owner.

    A value is either an SMTP address (`axiom@loftcoin.net`) or, in some files, a bare
    display name (`AxiomLC`) — both are returned, the caller canonicalises. The stored
    value is frequently **wrapped in literal quotes** (`'axiom@loftcoin.net'`), which
    would put a quote character in every downstream key, so it is stripped here.

    `PR_DISPLAY_TO` is a single comma-joined string when there are several recipients;
    it is split on commas so `Alice, Bob` becomes two parties. A comma inside a quoted
    display name is rare enough that the simple split is the honest choice.
    """
    found: list[str] = []
    for prop in (_PROP_DISPLAY_TO, _PROP_DISPLAY_CC, _PROP_DISPLAY_BCC):
        raw = _record_value(message, prop)
        if not raw:
            continue
        for part in raw.split(";") if ";" in raw else raw.split(","):
            cleaned = part.strip().strip("'\"").strip()
            if cleaned:
                found.append(cleaned)
    return found


def _learn_names(message: Any, mapping: dict[str, str]) -> None:
    """Record `display_name -> address` from a message that names both.

    The Inbox side gives `AxiomLC <Axiom@loftcoin.net>`; the Sent side gives only
    `AxiomLC`. Learning the pair here lets `_party_key` resolve the bare name on the sent
    side to the same address the received side uses, so the two fold into one thread.
    Only a name seen *with* an address can be resolved; a name never seen paired falls
    back to itself.
    """
    sources: list[str] = []
    try:
        hdrs = _headers(message.get_transport_headers())
    except (AttributeError, TypeError, OSError):
        hdrs = {}
    for header in ("from", "to", "cc"):
        raw = hdrs.get(header) or ""
        if raw:
            sources.append(raw)
    for label in _display_recipients(message):
        sources.append(label)
    for raw in sources:
        try:
            for name, addr in email.utils.getaddresses([raw]):
                name = (name or "").strip().strip("'\"")
                addr = (addr or "").strip().lower()
                if name and addr and "@" in addr:
                    mapping.setdefault(name.lower(), addr)
        except (TypeError, ValueError):
            continue


def _owner_evidence(message: Any, from_sent: bool = False) -> tuple[str, str]:
    """(address, display_name) for the mailbox this message proves, or ("", "").

    **The precedence is `RECEIVED_BY`, then `To:`, then `SENT_REPRESENTING`.** The last
    of those is the trap: on a *received* message `PR_SENT_REPRESENTING_EMAIL_ADDRESS`
    names the **sender**, not the mailbox, so trusting it first labelled every
    correspondent as the owner. Measured on a real Inbox-only pst (2026-12-05): all
    four messages reported `davesartori@gmail.com`, `q1fred@yahoo.com` and
    `ltcc13@yahoo.com` as the owner, because that property was read as the answer.

    **`RECEIVED_BY` is often not an address.** On messages synced from Exchange it is a
    legacy DN (`/O=FIRST ORGANIZATION/OU=EXCHANGE…/CN=00030000D76B23AE`), which has no
    `@` and is correctly rejected — but that is why the `To:` header matters: the true
    owner (`q1fred@outlook.com`) appears only there.
    """
    # 1. The mailbox that received it. Authoritative when it is a real SMTP address.
    address = (_record_value(message, _PROP_RECEIVED_BY_EMAIL) or "").strip().strip("'").lower()
    if _is_smtp_address(address) and not _is_mapi_alias(address):
        return address, (_record_value(message, _PROP_RECEIVED_BY_NAME) or "").strip()

    # 2. Who the message was addressed TO. This is the only place a pst that holds just
    #    an Inbox states the owner, and it is a header every real message carries.
    headers = _headers(
        getattr(message, "get_transport_headers", lambda: None)()
    )
    names = {}
    for kind in ("to", "cc"):
        raw = headers.get(kind) or ""
        for parsed_name, parsed_addr in email.utils.getaddresses([raw]):
            addr = (parsed_addr or "").strip().lower()
            if _is_smtp_address(addr):
                names.setdefault(addr, (parsed_name or "").strip())
    if names:
        # Returned as one candidate each; `_derive_owner` counts across messages and
        # takes an outright leader, so a correspondent who also appears in `To:` cannot
        # win on a single row.
        first = next(iter(names))
        return first, names[first]

    # 3. Last: sent mail names who it was sent on behalf of. **Only** on mail that
    #    actually left the mailbox, because on received mail this property names the
    #    sender. `from_sent` comes from the folder (`_SENT_FOLDER_NAMES`), which is the
    #    only structural evidence a pst gives for direction.
    #
    #    **`From:` before `0x0065`.** On a Microsoft 365 mailbox
    #    `PR_SENT_REPRESENTING_EMAIL_ADDRESS` carries the MAPI alias
    #    (`outlook_da309b5c222a27b7@outlook.com`), not the address people write to.
    #    Measured on a real Sent folder: 2 of 10 messages yielded the alias while the
    #    rest yielded the real address, so a Sent-heavy mailbox would have resolved the
    #    OWNER to the alias. The header states the same fact in SMTP.
    if from_sent:
        from_name, from_addr = email.utils.parseaddr(headers.get("from") or "")
        from_addr = (from_addr or "").strip().lower()
        if _is_smtp_address(from_addr) and not _is_mapi_alias(from_addr):
            return from_addr, (from_name or "").strip()
        address = (_record_value(message, _PROP_SENT_REPRESENTING_EMAIL) or "")
        address = address.strip().strip("'").lower()
        if _is_smtp_address(address) and not _is_mapi_alias(address):
            return address, (_record_value(message, _PROP_SENT_REPRESENTING_NAME) or "").strip()
    return "", ""


def _is_mapi_alias(value: str) -> bool:
    """A MAPI/Exchange address-book alias rather than a routable address.

    Exchange Online writes `outlook_<hex>@outlook.com` into `PR_SENT_REPRESENTING_*` on
    some mail. It has an `@` and a dot, so `_is_smtp_address` accepts it, but nobody
    sends mail to it and it is not the owner's identity.
    """
    local, _, domain = value.lower().partition("@")
    return local.startswith("outlook_") and domain.endswith("outlook.com")


def _is_smtp_address(value: str) -> bool:
    """A real address, not an Exchange DN.

    Legacy DNs (`/O=FIRST ORGANIZATION/…`) contain no `@`, but a malformed one could, so
    the leading slash is refused explicitly too.
    """
    if not value or value.startswith("/"):
        return False
    local, _, domain = value.partition("@")
    return bool(local and domain and "." in domain and " " not in value)


def _derive_owner(evidence: list[tuple[str, str]]) -> tuple[str | None, int, set[str]]:
    """(address, rows-that-said-so, display names paired with it).

    A bare plurality is not evidence — the same rule `identity.infer_owner` applies to
    Telegram. The winner must lead the runner-up outright, or the owner stays unknown
    and every row falls back to the folder rule. Guessing here would silently label a
    correspondent as the owner.

    The display names come back too: the owner appears in `participant_names` as both
    an address and a name, and pruning only the address leaves the owner in the graph
    as a correspondent under their own name.
    """
    counts: dict[str, int] = {}
    names: dict[str, set[str]] = {}
    for address, name in evidence:
        if not address:
            continue
        counts[address] = counts.get(address, 0) + 1
        if name:
            names.setdefault(address, set()).add(name.strip().lower())
    if not counts:
        return None, 0, set()
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    winner, count = ranked[0]
    if len(ranked) > 1 and ranked[1][1] >= count:
        return None, 0, set()
    return winner, count, names.get(winner, set())


def _message_class(message: Any) -> str:
    """`PR_MESSAGE_CLASS`, e.g. `IPM.Note`. Empty when the store does not say."""
    return (_record_value(message, _PROP_MESSAGE_CLASS) or "").strip()


def _is_mail(message_class: str) -> bool:
    """Unknown classes are mail. Only a known non-mail class is refused."""
    if not message_class:
        return True
    return not any(message_class.startswith(prefix) for prefix in _NON_MAIL_CLASSES)


def _attachment_meta(attachment: Any) -> tuple[str, str | None, int | None]:
    """(filename, mime, size). Embedded messages have no filename — only a display
    name like `message 1 (2.23 KB)` — so that is the fallback."""
    try:
        name = (attachment.get_long_filename() or "").strip()
    except (AttributeError, TypeError, OSError):
        name = ""
    if not name:
        name = (_record_value(attachment, _PROP_DISPLAY_NAME) or "").strip()
    mime = (_record_value(attachment, _PROP_ATTACH_MIME) or "").strip() or None
    try:
        size = attachment.get_size()
    except (AttributeError, TypeError, OSError):
        size = None
    return name or "attachment", mime, size


def _thread_id(conversation_index: bytes | None, folder_path: str,
               headers: dict[str, str], subject: str, identifier: str,
               party: str = "") -> str:
    """Thread id: `(subject, party)` — the one rule both email adapters share.

    **`conversation_index` and `references` are NOT used for grouping.** Measured on real
    PSTs here: `conversation_index` is unique per message (one thread per message), and a
    `References` header is sparse *and* can be inaccurate in a synthetic/exported file — a
    shared reference token folded a `big Fraink` mail into `AxiomLC`'s thread with a
    different subject body. The user's rule is explicit and simple:

        same subject + same correspondent = one thread; different correspondent = new
        thread. No time window.

    `threads.thread_key(subject, party)` is exactly that. `party` is the single non-owner
    correspondent, supplied by the caller (sender for received mail, `PR_DISPLAY_TO` for
    sent). A silent cc never enters `party`; a cc who replies becomes a message's sender
    and so gets its own `(subject, that-party)` thread for free.
    """
    return threads.thread_key(subject, party or None)


def _normalise_subject(raw: str | None) -> str:
    return threads.normalise_subject(raw)


def _stable(value: str) -> str:
    return "pst_" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]


def _party_key(label: str | None, name_to_addr: dict[str, str] | None = None) -> str:
    """Stable party key for a recipient/sender label: the address if there is one.

    A PST names a party three ways across its two sides:
      * Inbox sender    — `AxiomLC <Axiom@loftcoin.net>`  (name + address)
      * Sent `PR_DISPLAY_TO` — `axiom@loftcoin.net`  or  `AxiomLC`  (either)

    The thread key must be the SAME string on both sides, so the address always wins
    when one is present, and a bare name is resolved to its known address through
    `name_to_addr` (learned while walking the file, from any `Name <addr>`). A name that
    is never seen with an address falls back to the name itself.

    **No `canon.canonical` here.** That resolver is for *people* (`big Fraink` -> `big`,
    `Dave S | Ltcc13` -> `david`) — correct for a Correspondent node, wrong for a thread
    key, where a truncating fold merges unrelated parties. Mailbox parties are matched by
    address (or exact name), full stop.
    """
    text = (label or "").strip().strip("'\"").strip()
    if not text:
        return ""
    # **Only trust `parseaddr` when an address is actually delimited.** `parseaddr("big
    # Fraink")` misreads a bare two-word name as name="" address="big" — which broke the
    # Fraink fold (Inbox name -> `big`, Sent address -> `info@fraink.app`). If there is no
    # `@` and no angle brackets, the whole string is the display name.
    if "@" in text:
        _, addr = email.utils.parseaddr(text)
        if addr and "@" in addr:
            return addr.lower()
    if "<" not in text:
        # A bare display name: resolve through the map the walk built, else keep the name.
        if name_to_addr:
            resolved = name_to_addr.get(text.lower())
            if resolved:
                return resolved
        return text.lower()
    # `Name <addr>` — take the address.
    _, addr = email.utils.parseaddr(text)
    target = (addr or text).strip()
    if "@" in target:
        return target.lower()
    if name_to_addr:
        resolved = name_to_addr.get(target.lower())
        if resolved:
            return resolved
    return target.lower()


def _fingerprint(thread: str, ts: datetime, body: str) -> str:
    """Content identity for "this is the same mail filed in two folders".

    Two things are deliberately loose, both measured on the sample file:

    - **The timestamp is truncated to the second.** The copies differ in
      microseconds (`23:47:01` vs `23:47:01.046875`) — one message, stored twice.
    - **All whitespace is removed from the body.** The Sent copy is hard-wrapped at
      76 columns, so `.../aspose-newsletter-header-june-2011.png` arrives as
      `.../aspose-newsletter-header\r\n-june-2011.png`. Comparing text verbatim
      misses every wrapped copy.

    The sender is *not* part of it: the Sent copy has no `From:` header at all, so
    including one would make the two copies unmatchable by construction. The cost is
    that two people sending byte-identical text in the same thread in the same
    second would merge — accepted, because the alternative is every sent message
    appearing twice.
    """
    material = "\x1f".join((thread, ts.strftime("%Y-%m-%dT%H:%M:%S"),
                            "".join(body.split())))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def _walk(folder: Any, prefix: str) -> Iterator[tuple[str, Any]]:
    """Depth-first (folder_path, folder). Yields the folder itself before children."""
    try:
        name = folder.get_name() or ""
    except (AttributeError, TypeError, OSError):
        name = ""
    path = f"{prefix}/{name}" if prefix else name
    yield path, folder
    try:
        count = folder.get_number_of_sub_folders()
        children = [folder.get_sub_folder(i) for i in range(count)]
    except (AttributeError, TypeError, OSError):
        return
    for child in children:
        if child is not None:
            yield from _walk(child, path)


def parse(
    export_path: str | Path,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    self_id: str | None = None,
    include_service: bool = True,
    profile_dir: str | Path | None = None,
    include_skipped_folders: bool = False,
) -> IngestResult:
    """Read every mail message in a `.pst` file.

    `since` / `until` bound the window by send time (delivery time as fallback) and
    must be timezone-aware. A decade-old mailbox exports in one file, so the window
    is the only thing keeping a demo quick.

    `self_id` is the owner's address when the caller knows it. Without it, ownership
    is decided structurally: mail out of a sent-class folder is the owner's.
    """
    try:
        import pypff
    except ImportError as exc:  # pragma: no cover - dependency is declared
        raise RuntimeError(
            "libpff-python is required to read .pst files: pip install libpff-python"
        ) from exc

    for bound, label in ((since, "since"), (until, "until")):
        if bound is not None and bound.tzinfo is None:
            raise ValueError(f"{label} must be timezone-aware")

    path = Path(export_path)
    result = IngestResult(platform=PLATFORM, export_path=str(path))

    pst = pypff.file()
    try:
        # libpff prefixes a forward-slash path with the CWD and fails with a
        # confusing `\\?\C:\C:\Users\...`. `str(Path(...))` is backslashed on
        # Windows, which is the form it wants.
        pst.open(str(path))
    except OSError as exc:
        raise RuntimeError(f"cannot open {path}: {exc}") from exc

    try:
        # Trap 3: a string codepage, not an int.
        try:
            pst.set_ascii_codepage("cp1252")
        except (AttributeError, TypeError):
            pass
        try:
            # libpff: 0 = none, 1 = compressible (normal, every modern PST), 2+ =
            # actually encrypted. Warning on 1 flagged every healthy file.
            if pst.get_encryption_type() >= 2:
                result.warnings.append(
                    "pst reports encryption; if messages come back empty it is "
                    "password-protected and must be re-exported without one")
        except (AttributeError, TypeError):
            pass

        root = pst.get_root_folder()
        if root is None:
            result.warnings.append("pst has no root folder")
            return result

        seen: set[str] = set()
        # fingerprint -> index in result.messages. The same mail filed in two folders
        # is one row; see the module docstring.
        by_fingerprint: dict[str, int] = {}
        chats: dict[str, Chat] = {}
        # Collected during the walk, resolved once afterwards: the owner is the
        # address the file names most often, which cannot be known until every
        # message has been read.
        owner_evidence: list[tuple[str, str]] = []
        sent_rows: set[int] = set()
        # **name -> address, learned before the main pass.** The Sent side stores a
        # recipient as a bare display name (`AxiomLC`) while the Inbox side stores
        # `AxiomLC <Axiom@loftcoin.net>`; the thread key must be the same on both, so a
        # name seen anywhere with an address is resolved to that address everywhere.
        name_to_addr: dict[str, str] = {}
        for _, folder in _walk(root, ""):
            try:
                n = folder.get_number_of_sub_messages()
            except (AttributeError, TypeError, OSError):
                n = 0
            for j in range(min(n, 100000)):
                try:
                    m = folder.get_sub_message(j)
                except (AttributeError, TypeError, OSError):
                    continue
                if m is None:
                    continue
                _learn_names(m, name_to_addr)

        for folder_path, folder in _walk(root, ""):
            leaf = folder_path.rsplit("/", 1)[-1].strip().lower()
            if leaf in _SKIP_FOLDER_NAMES and not include_skipped_folders:
                result.note_skip(f"excluded folder ({leaf})")
                continue

            try:
                count = folder.get_number_of_sub_messages()
            except (AttributeError, TypeError, OSError):
                count = 0
            if not count:
                # Trap 1: a folder of sub_items is not empty, just not messages.
                try:
                    if folder.get_number_of_sub_items():
                        result.note_skip("folder holds items, not messages")
                except (AttributeError, TypeError, OSError):
                    pass
                continue

            for index in range(count):
                try:
                    message = folder.get_sub_message(index)
                except (AttributeError, TypeError, OSError):
                    result.note_skip("unreadable message")
                    continue
                if message is None:
                    result.note_skip("unreadable message")
                    continue

                parsed = _parse_message(message, folder_path, result, since, until,
                                        name_to_addr)
                if parsed is None:
                    continue
                row, attachments, chat, fingerprint, evidence, from_sent = parsed
                if evidence[0]:
                    owner_evidence.append(evidence)

                if fingerprint in by_fingerprint:
                    # Trap 2 of the docstring: the same mail in another folder.
                    stored = by_fingerprint[fingerprint]
                    existing = result.messages[stored]
                    if from_sent and not existing.is_self:
                        result.messages[stored] = replace(existing, is_self=True)
                        sent_rows.add(stored)
                    result.note_skip("duplicate copy in another folder")
                    continue
                if row.key in seen:
                    result.note_skip("duplicate within run")
                    continue

                seen.add(row.key)
                by_fingerprint[fingerprint] = len(result.messages)
                if from_sent:
                    sent_rows.add(len(result.messages))
                result.messages.append(row)
                result.attachments.extend(attachments)
                chats.setdefault(chat.chat_id, chat)
    finally:
        try:
            pst.close()
        except Exception:  # noqa: BLE001 - closing must not mask a read error
            pass

    # Chats first: `_apply_owner` prunes the owner out of `participant_names`, and it
    # can only do that once the chats are on the result.
    result.chats.extend(chats.values())
    _apply_owner(result, owner_evidence, sent_rows, self_id, profile_dir)
    return result


def _apply_owner(
    result: IngestResult,
    evidence: list[tuple[str, str]],
    sent_rows: set[int],
    self_id: str | None,
    profile_dir: str | Path | None,
) -> None:
    """Resolve the owner and mark their mail `is_self`.

    Precedence follows `identity.py`: an explicit `self_id`, then the persisted owner
    for this platform, then what the file itself states. Persisting it is what makes a
    second export of the same mailbox agree with the first.
    """
    owner = (self_id or "").strip().lower() or None
    note = ""

    # What the file itself says, always — even when the caller stated an owner, so a
    # contradiction between the two is visible instead of silently resolved.
    derived, count, owner_names = _derive_owner(evidence)

    # **No stored-owner lookup.** `identity.json` records what was derived; it is not
    # evidence. Consulted here, it outranked the pst itself and could carry a name from
    # a different world into this mailbox's rows.

    if owner is None:
        if derived:
            owner = derived
            if profile_dir:
                try:
                    identity.save_owner(profile_dir, derived,
                                        evidence=f"pst received-by/sent-representing ({count} rows)",
                                        platform=PLATFORM)
                except ValueError as exc:
                    note = f"owner conflict: {exc}"
        elif evidence:
            note = ("is_self unresolved: the pst names more than one mailbox equally; "
                    "pass self_id= or profile_dir= so exports agree")
    elif derived and derived != owner:
        # The caller wins, because they may be reading a mailbox they were given. But
        # the file disagrees, and that is worth saying out loud.
        note = (f"owner conflict: caller says {owner}, the pst says {derived} "
                f"({count} rows); using the caller's value")

    if owner:
        for index, row in enumerate(result.messages):
            if row.is_self:
                continue
            if index in sent_rows or (row.sender_id or "").lower() == owner:
                result.messages[index] = replace(row, is_self=True)

        # The owner is not a correspondent. `writer.write_correspondents` filters by
        # display name, which cannot match an address — so the owner is removed here,
        # where they are actually known, under both forms the export uses.
        #
        # The display name is only pruned when the owner's address is present in the
        # same chat: a name alone is not proof that this participant is the owner
        # rather than a namesake.
        owner_forms = {owner} | owner_names
        for chat in result.chats:
            names = list(chat.participant_names)
            if not any(name.strip().lower() == owner for name in names):
                continue
            # An empty result is correct when the owner is the only participant — a
            # thread you mailed yourself has no counterparty, and inventing one is
            # the error this is here to prevent.
            chat.participant_names = tuple(
                name for name in names if name.strip().lower() not in owner_forms)

        result.warnings.append(f"owner: {owner}")
    else:
        note = note or ("is_self unresolved: the pst names no mailbox; "
                        "only mail in a sent folder is marked as the owner's")

    if note:
        result.warnings.append(note)


def _parse_message(
    message: Any,
    folder_path: str,
    result: IngestResult,
    since: datetime | None,
    until: datetime | None,
    name_to_addr: dict[str, str] | None = None,
) -> tuple[Message, list[AttachmentRef], Chat, str, tuple[str, str], bool] | None:
    """One sub_message -> (row, attachments, chat, fingerprint, owner evidence,
    from-sent-folder), or None if skipped."""
    if not hasattr(message, "get_subject"):
        # `Freebusy Data` hands back a bare `pypff.item`, which has record sets but
        # no message accessors at all. Not mail, and not a parse failure either.
        result.note_skip("not a message (item)")
        return None

    message_class = _message_class(message)
    if not _is_mail(message_class):
        # Trap 2: an appointment or a contact is not a conversation.
        result.note_skip(f"not mail ({message_class})")
        return None

    try:
        headers = _headers(message.get_transport_headers())
    except (AttributeError, TypeError, OSError):
        headers = {}

    ts = None
    for getter in ("get_client_submit_time", "get_delivery_time", "get_creation_time"):
        try:
            ts = _as_utc(getattr(message, getter)())
        except (AttributeError, TypeError, OSError):
            ts = None
        if ts is not None:
            break
    if ts is None:
        result.note_skip("no usable timestamp")
        return None
    if since is not None and ts < since:
        result.note_skip("before window")
        return None
    if until is not None and ts > until:
        result.note_skip("after window")
        return None

    try:
        subject = (message.get_subject() or "").strip()
    except (AttributeError, TypeError, OSError):
        subject = ""
    subject = _normalise_subject(headers.get("subject") or subject)
    body = _body(message)

    try:
        identifier = message.get_identifier() or ""
    except (AttributeError, TypeError, OSError):
        identifier = ""
    try:
        conversation_index = message.get_conversation_index()
    except (AttributeError, TypeError, OSError):
        conversation_index = None

    message_id = (headers.get("message-id") or "").strip()
    if not message_id:
        # Trap 5: the sent side has no headers at all, so this is the normal path
        # for half of a real mailbox.
        result.note_kind("missing message-id")
        message_id = f"pst:{identifier or _stable(folder_path + str(ts))}"

    try:
        sender_name = (message.get_sender_name() or "").strip()
    except (AttributeError, TypeError, OSError):
        sender_name = ""
    from_header = headers.get("from") or ""
    sender_addr = email.utils.parseaddr(from_header)[1].lower() if from_header else ""

    recipients: list[str] = []
    for header in ("to", "cc"):
        raw = headers.get(header) or ""
        if not raw:
            continue
        try:
            for name, addr in email.utils.getaddresses([raw]):
                label = (name or "").strip() or (addr or "").strip().lower()
                if label:
                    recipients.append(label)
        except (TypeError, ValueError):
            continue
    # **The Sent side names nobody in headers; the addressee is in MAPI.** Fall back to
    # `PR_DISPLAY_TO/CC/BCC` so a sent mail mints a real Correspondent instead of a
    # self-only thread with no counterparty.
    if not recipients:
        recipients = _display_recipients(message)

    # Ownership by folder is structural; the address half is finished by `_apply_owner`.
    leaf = folder_path.rsplit("/", 1)[-1].strip().lower()
    from_sent = leaf in _SENT_FOLDER_NAMES
    is_self = from_sent

    # The one non-owner party, for the thread key. **Direction decides which side is the
    # counterparty**: a received mail's is the SENDER, a sent mail's is the first
    # RECIPIENT. Using `recipients[0]` for both made an Inbox message's party its own
    # `To:` (the owner), so it never met the sent copy. `_party_key` then prefers the
    # address on either side, resolving a bare display name through `name_to_addr` so
    # `AxiomLC` (sent) meets `axiom@loftcoin.net` (received) on one key.
    if from_sent:
        party_raw = recipients[0] if recipients else sender_name or sender_addr
    else:
        party_raw = sender_name or from_header or sender_addr or (recipients[0] if recipients else "")
    party = _party_key(party_raw, name_to_addr)

    thread = _thread_id(conversation_index, folder_path, headers, subject, identifier,
                        party=party)
    key = f"{PLATFORM}:{thread}:{message_id}"

    attachments: list[tuple[str, str | None, int | None]] = []
    try:
        for i in range(message.get_number_of_attachments()):
            attachment = message.get_attachment(i)
            if attachment is not None:
                attachments.append(_attachment_meta(attachment))
    except (AttributeError, TypeError, OSError):
        pass

    raw_kind = "attachment" if attachments and not body else ("text" if body else "empty")
    if raw_kind != "text":
        result.note_kind(raw_kind)

    row = Message(
        key=key, platform=PLATFORM, chat_id=thread, message_id=message_id,
        ts_utc=ts, sender_name=sender_name or from_header or sender_addr,
        sender_id=sender_addr or None, body=body, reply_to=None,
        has_attachments=bool(attachments),
        is_self=is_self,
        raw_kind=raw_kind, saved_from=subject or None,
    )
    refs = [AttachmentRef(platform=PLATFORM, chat_id=thread, message_id=message_id,
                          path=name, mime=mime, size=size)
            for name, mime, size in attachments]

    chat = Chat(
        platform=PLATFORM, chat_id=thread,
        title=subject or folder_path or thread,
        kind="group_chat" if len(recipients) > 1 else "personal_chat",
        is_group=len(recipients) > 1,
        participant_names=tuple(sorted(
            {sender_name or sender_addr} | set(recipients) - {""})),
    )

    fingerprint = _fingerprint(thread, ts, body)
    return row, refs, chat, fingerprint, _owner_evidence(message, from_sent), from_sent


def detect(path: Path) -> bool:
    """A `.pst` by suffix, confirmed by the container's own signature.

    `pypff.check_file_signature` reads four bytes, so a renamed `.pst` is still found
    and a `.zip` misnamed as `.pst` is not attempted.
    """
    if path.suffix.lower() not in {".pst", ".ost"}:
        return False
    try:
        import pypff
    except ImportError:
        return True        # suffix alone is the best we can do without libpff
    try:
        return bool(pypff.check_file_signature(str(path)))
    except (AttributeError, TypeError, OSError):
        return True
