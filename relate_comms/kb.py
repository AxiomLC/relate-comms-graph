"""The Knowledge Base: what is in the store, and how this app works.

**One tool, two payloads.** `kb()` returns live store stats *and* an index of app-spec
sections. A model asked "how many messages do I have" reads `stats` and ignores the
sections; a model asked "how do I export my LinkedIn" reads the sections and ignores the
stats. One call answers either, so the chat prompt never has to carry the spec.

**Why the text lives here and not in a `.md`.** The package must not depend on the repo
layout, and a doc edit must not silently change a tool's output. `README.md` is the source
of truth for the *prose*; the copy below is deliberate and version-stamped. When README
changes, bump `APP_VERSION` and `APP_SPEC_DATE` and update the affected section.

**Why `doc` is capped at ~1,000 chars.** `chat._for_model()` truncates a tool result at
4,000 chars and states that it did. A silently shortened doc is worse than a short one, so
every section is written to fit. `index()` returns `gist` only — a stats question must not
pay for 14 documents.

**Read-only, permanently.** Nothing here writes, and nothing here is a tool argument a
model can use to reach the store. The chat invariant holds.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from . import tools

# **A string counter, incremented by 0.1 per spec change.** `"2.10"` and `"2.1"` compare
# equal as floats, so this is never parsed as one — it is a label, not a number.
APP_VERSION = "2.0"
APP_SPEC_DATE = "2026-11-29"

# Every section: `id` is stable and machine-matched, `title` carries the phrasing hint a
# model matches against, `gist` is one line for the index, `doc` is the full answer.
# Every section: `id` is stable and machine-matched, `title` carries the phrasing hint a
# model matches against, `gist` is one line for the index, `doc` is the full answer.
#
# **`doc` is capped at `DOC_BUDGET`.** `chat._for_model()` truncates a tool result at
# 4,000 chars and states that it did; a silently shortened doc is worse than a short one.
# 1,100 is the ceiling rather than 1,000 because `graph-schema` needs the edge list and
# the two traps in one place — splitting it would defeat the point of a schema doc.
DOC_BUDGET = 1100

SECTIONS: tuple[dict[str, str], ...] = (
    {
        "id": "graph-schema",
        "title": "How to query this graph",
        "gist": "Node labels, edge names, the :Merged marker, and the property-name trap.",
        "doc": (
            "**Read this before writing Cypher.** Names are literal.\n\n"
            "NODES: Thread, Correspondent, Message, Attachment, Place, Organization, "
            "Product. **No `Person`, no `Node`** — the other party is a `:Correspondent` "
            "keyed `person:<name>`.\n\n"
            "EDGES: (Message)-[:IN]->(Thread); (Thread)-[:WITH]->(Correspondent); "
            "(Message)-[:REPLY_TO]->(Message); (Message)-[:HAS_ATTACHMENT]->(Attachment); "
            "(Message)-[:MENTIONS]->(Place|Organization|Product).\n\n"
            "**:Merged** marks a node folded across platforms. Query `MATCH (n:Merged)`, "
            "not a `merged_by` property. Filter on `platforms` (a list), never `platform` "
            "— one string, and it hides a merged node.\n\n"
            "**PROPERTIES ARE NOT UNIFORM.** Entities use `display_name`; Thread `title`; "
            "Message `body`. **Nothing has `name`** — `{name: 'Zoom'}` returns zero rows "
            "and no error.\n\n"
            "TRAP: no Thread-to-entity edge — go through the Message. A person's name has "
            "no MENTIONS edge either; go `:WITH` -> Thread -> Message.\n\n"
            "EXAMPLE:\n"
            "MATCH (t:Thread {key:$k})<-[:IN]-(m:Message)-[:MENTIONS]->(e:Merged) "
            "RETURN labels(e)[0], e.display_name, count(m) ORDER BY count(m) DESC"
        ),
    },
    {
        "id": "platforms",
        "title": "What can I import?",
        "gist": "Seven platforms: Telegram, WhatsApp, Messenger, LinkedIn, Email, Outlook, SMS.",
        "doc": (
            "Seven platforms, one graph. Ingest any subset, in any order, any number of "
            "times — every write is a MERGE on a stable key, so a re-ingest updates rather "
            "than duplicates.\n\n"
            "Telegram — Desktop export (result.json). Grade A, documented schema.\n"
            "WhatsApp — per-chat .txt or .zip, and the extension's HTML. No official bulk "
            "export; use a recommended third-party exporter.\n"
            "Facebook Messenger — Download your information, HTML archive. Slow, no API.\n"
            "LinkedIn — Basic archive, messages.csv. Grade A data.\n"
            "Email — live IMAP, read-only: Gmail, Hostinger, cPanel, Yahoo, iCloud, Zoho.\n"
            "Outlook — .pst export. Its own platform, not a variant of Email.\n"
            "SMS (Android) — SMS Backup & Restore XML or .xml.zip. No bulk export.\n\n"
            "Full detail: README.md, 'What it handles'."
        ),
    },
    {
        "id": "linkedin-export",
        "title": "Export your LinkedIn data",
        "gist": "Settings → Data privacy → Get a copy of your data → Basic archive.",
        "doc": (
            "LinkedIn → Settings & Privacy → Data privacy → Get a copy of your data.\n\n"
            "Choose the **Basic** archive. It is enough: it contains messages.csv and "
            "Connections.csv, which is all this app reads. The full archive adds media and "
            "takes far longer to arrive for no benefit here.\n\n"
            "LinkedIn emails you a download link. It expires, so download it when it "
            "arrives rather than leaving it.\n\n"
            "Drop the .zip into the Ingest modal. The app reads messages.csv and "
            "Connections.csv and ignores everything else in the archive.\n\n"
            "Full detail: archive_docs/MssgDownloadInstructs.md."
        ),
    },
    {
        "id": "whatsapp-export",
        "title": "Export WhatsApp (no bulk export)",
        "gist": "No official bulk export — use a third-party exporter, per chat or bulk.",
        "doc": (
            "WhatsApp has **no official bulk export**. Two routes work:\n\n"
            "1. Per chat, from the phone: open a chat → More → Export chat → Without media. "
            "That writes a .txt or .zip this app reads.\n"
            "2. The whole account, via a well-known third-party exporter that writes the "
            "same shapes. archive_docs/MssgDownloadInstructs.md names them.\n\n"
            "**Two dialects are supported.** The native chat.txt (Android export, "
            "dir-first dates, .vcf cards) and the browser extension's HTML. Both report "
            "the platform `whatsapp`; the app picks the parser per file, so you do not "
            "choose.\n\n"
            "A chat downloaded both ways is one thread, not two — the chat id hashes the "
            "title and the message key truncates to the minute."
        ),
    },
    {
        "id": "messenger-export",
        "title": "Export Facebook Messenger",
        "gist": "Facebook → Download your information → Messages → HTML archive.",
        "doc": (
            "Facebook → Settings → Your Facebook information → Download your information.\n\n"
            "Deselect everything except **Messages**, and choose **HTML** format (not "
            "JSON). Then request the download.\n\n"
            "Meta's download link expires in about four days, so fetch it promptly.\n\n"
            "Drop the .zip into the Ingest modal. The app reads the whole archive as one "
            "batch — do not unzip it and drop individual message files, or each file "
            "re-parses the entire export.\n\n"
            "Messenger exports are slow to produce and have no API; expect a wait between "
            "requesting and receiving.\n\n"
            "Full detail: archive_docs/MssgDownloadInstructs.md."
        ),
    },
    {
        "id": "sms-export",
        "title": "Export Android SMS",
        "gist": "No bulk export — use SMS Backup & Restore, which writes the XML this reads.",
        "doc": (
            "Android has **no official bulk SMS export**. Use the well-known app "
            "*SMS Backup & Restore* (SyncTech), which writes the XML this app reads.\n\n"
            "In the app: Backup → choose Messages → it writes an .xml or .xml.zip to "
            "storage. Copy that file off the phone and drop it into the Ingest modal.\n\n"
            "Both the plain .xml and the compressed .xml.zip are read. The app looks "
            "inside the zip for the XML member rather than at the zip's raw bytes, so "
            "detection works on the compressed form too.\n\n"
            "A JSON-shaped export from a different app is deliberately reported as "
            "unrecognised — the app does not guess at a format it cannot verify.\n\n"
            "Full detail: archive_docs/MssgDownloadInstructs.md."
        ),
    },
    {
        "id": "email-imap",
        "title": "Connect an email mailbox",
        "gist": "Live IMAP, read-only. Address, password, host, port. Gmail needs an App Password.",
        "doc": (
            "Email is the one **live** source — nothing is downloaded. In the Ingest modal "
            "enter the address, password, host and port.\n\n"
            "**Gmail** needs an App Password, not your normal password: Google Account → "
            "Security → 2-Step Verification → App passwords. Host imap.gmail.com, port "
            "993.\n\n"
            "Credentials are written to .env **only after the ingest succeeds**, so a wrong "
            "password leaves nothing behind.\n\n"
            "Ingesting again only adds mail newer than what is stored. It only moves "
            "forward: mail dated older than the newest stored message is skipped as "
            "already-stored, with no error.\n\n"
            "**Switching mailboxes replaces the email leg** — the graph holds one "
            "mailbox's worth of email, not two. The modal turns red naming the mailbox it "
            "will overwrite.\n\n"
            "Outlook/O365 killed basic auth; use the .pst route instead."
        ),
    },
    {
        "id": "outlook-pst",
        "title": "Import Outlook",
        "gist": "Outlook is .pst only, and is its own platform — not a variant of Email.",
        "doc": (
            "Outlook is **.pst only**. Microsoft killed basic auth for Outlook/O365, so a "
            "live IMAP connection is not available; export a .pst from Outlook instead.\n\n"
            "In Outlook: File → Open & Export → Import/Export → Export to a file → "
            "Outlook Data File (.pst). Choose the mailbox, tick Include subfolders, and "
            "save it.\n\n"
            "Drop the .pst into the Ingest modal.\n\n"
            "**Outlook is its own platform (`outlook`), not a variant of Email.** A .pst "
            "is a file exported at a point in time; IMAP is a live mailbox. Different "
            "provenance, different keys — merging them would make 'where did this come "
            "from' unanswerable.\n\n"
            "A re-exported .pst replaces the previous one rather than being skipped, "
            "because the filename never changes."
        ),
    },
    {
        "id": "ingest",
        "title": "How ingesting works",
        "gist": "Preview, then ingest. Files are copied into the spool, never moved. Re-runs add only new rows.",
        "doc": (
            "**Flow:** press Ingest, drop a file or folder, review the ready list, press "
            "Ingest. A preview shows size and whether a file is already ingested; it "
            "deliberately does not count messages, because that needs the full parse it "
            "exists to avoid.\n\n"
            "**Files are copied into spool/real/, never moved.** Your download is "
            "untouched. Media is never copied — no adapter reads it, so a 4 GB zip with "
            "videos parses as fast as a 40 MB one. Re-export without media and lose no "
            "messages.\n\n"
            "**Re-ingesting only adds new rows.** Every write is a MERGE on a stable key, "
            "so a second run of the same export writes nothing. Measured on a weekly "
            "case: 10,000 stored + 500 new took 2.6 s, against 25.7 s for a full "
            "re-process.\n\n"
            "**Gates** (all optional): exclude groups the owner never spoke in (on by "
            "default for Telegram/WhatsApp/Messenger), exclude spam groups, exclude email "
            "threads with more than 10 messages and no reply.\n\n"
            "**Truncate** empties the graph; **Delete spool** empties the spool. They are "
            "different buttons."
        ),
    },
    {
        "id": "privacy",
        "title": "What is scrubbed, and when",
        "gist": "Phone numbers, addresses and card numbers are aliased BEFORE the write.",
        "doc": (
            "These are the most sensitive files a person owns. Three things follow:\n\n"
            "**Everything is local.** No cloud, no telemetry, no outbound call except a "
            "loopback Ollama on 127.0.0.1:11434. The store is one file on your disk.\n\n"
            "**The scrub gate runs before the write, not after.** Phone numbers, "
            "addresses and card numbers are replaced with stable aliases (PHONE-1) "
            "*before* a row reaches the graph. The alias → real mapping is memory-only by "
            "default: it is a re-identification key, so it is not persisted.\n\n"
            "**Refusals are visible.** Nothing is silently dropped. Unknown message types "
            "are counted, unrecognised files are reported and kept, and every ingest ends "
            "with a verdict per file.\n\n"
            "Card numbers are checked with Luhn before being treated as a card, so a "
            "random 16-digit number is not aliased as one."
        ),
    },
    {
        "id": "security-risk",
        "title": "Is my message history at risk?",
        "gist": "Local-only by default. The one risk is the MCP write key, which is god mode.",
        "doc": (
            "**By default, no.** The app makes no outbound call except to a local Ollama "
            "on 127.0.0.1. There is no account, no sync, no telemetry. The store is one "
            "file on your disk, protected by your own filesystem permissions.\n\n"
            "**The one thing that changes this is the MCP surface** — it lets another "
            "agent read the store. It is gated by two keys in store/profile/mcp.json:\n\n"
            "`read_key` — full read, zero write. It can read every message, sender and "
            "entity, and run read-only Cypher. It cannot modify or delete.\n\n"
            "`write_key` — **god mode.** It stands the read-only guard aside, so Cypher "
            "can DETACH DELETE the whole graph. `confirm` does not protect against that.\n\n"
            "So: use the read key unless an agent genuinely must ingest. The write key is "
            "a separate secret handed over deliberately, not a toggle.\n\n"
            "**This is a handshake, not a wall.** Anyone who can launch a process as you "
            "can read mcp.json. It stops a different agent quietly connecting; it does "
            "not stop malware running as you."
        ),
    },
    {
        "id": "mcp-keys",
        "title": "Let my IDE's agent read this",
        "gist": "relate-comms-mcp over stdio. Two keys in store/profile/mcp.json.",
        "doc": (
            "The MCP server speaks MCP over **stdio**: your IDE launches it, it lives as "
            "long as the session, and it dies with it. No port, no service, nothing to "
            "keep running. It is **not** part of start.bat.\n\n"
            "Install once so the command exists anywhere:\n"
            "  pip install -e \".[app]\"\n\n"
            "Then add the client config. Zed: settings.json → context_servers.\n"
            "Claude Desktop: claude_desktop_config.json → mcpServers.\n"
            "Claude Code: claude mcp add relate-comms relate-comms-mcp -e "
            "RELATE_MCP_KEY=r_...\n\n"
            "  { \"command\": \"relate-comms-mcp\", \"env\": { \"RELATE_MCP_KEY\": \"r_...\" } }\n\n"
            "**Keys are generated on the first connection**, not at install — nothing "
            "prompts you. So: add the config, start the client once, then paste a key "
            "from the mcp.json it wrote. To rotate, delete that file.\n\n"
            "Restart the client fully after a config edit — a window reload does not "
            "re-spawn child processes."
        ),
    },
    {
        "id": "chat",
        "title": "What the AI chat can and cannot do",
        "gist": "Local model, read-only, four tools. Every answer comes from a tool call.",
        "doc": (
            "The chat runs a model on your own machine (Ollama, 127.0.0.1:11434) and "
            "answers by calling the toolset. Every answer comes from a tool call, and the "
            "trace of what it asked is shown beside the reply.\n\n"
            "**It can:** count what is stored, search by meaning or by exact words, run "
            "read-only Cypher, and answer questions about this app (that is this KB).\n\n"
            "**It cannot write.** There is no write toggle and no ingest tool in the chat, "
            "permanently. Writing from a conversational box is the one place a misread "
            "model turn costs data. Use the Ingest modal or the MCP write key.\n\n"
            "**It cannot open a thread for you.** Search results land in the Viewer; "
            "click one to open it. That is deterministic and needs no model.\n\n"
            "The dropdown pins a tool: the model still writes the arguments, it just does "
            "not spend time choosing. '-auto-' gives the choice back to the model."
        ),
    },
    {
        "id": "graph-model",
        "title": "What the nodes and edges mean",
        "gist": "Thread, Correspondent, Message, Attachment, plus Place, Organization, Product.",
        "doc": (
            "Your comms become graph nodes, seven platforms folded into one structure:\n\n"
            "**Thread** — one conversation.\n"
            "**Correspondent** — the other party, folded across platforms by name, phone "
            "and email.\n"
            "**Message** — one message.\n"
            "**Attachment** — a file a message mentions. Metadata only; bytes are never "
            "read.\n"
            "**Place / Organization / Product** — named in a message body, extracted by "
            "dictionary and rules, never by an LLM.\n\n"
            "Edges are data fields, not guesses: from, to, reply_to, thread. That is why "
            "this is a graph rather than a pile of documents — the structure is given, "
            "not inferred.\n\n"
            "A merged node draws a grey glyph and an orange halo: the visual claim that "
            "two spellings are one person. A merged node is filtered on `platforms`, "
            "never `platform` — `platform` is one string, the first by date.\n\n"
            "The owner is never a Correspondent."
        ),
    },
    {
        "id": "running",
        "title": "How to start it",
        "gist": "pip install -e \".[resolve,app]\", then python -m app on port 8100.",
        "doc": (
            "Requires Python 3.11+. Node 22+ only if you change the UI — dist/app.js is "
            "committed, so a clone runs without npm.\n\n"
            "  pip install -e \".[resolve,app]\"\n"
            "  python -m app          # http://127.0.0.1:8100\n"
            "  start.bat              # Windows: opens the browser and the server\n\n"
            "Port **8100**, not 8000 — 8000 is held by another app on this machine.\n\n"
            "**Optional, for the AI chat:** install Ollama and pull a model.\n"
            "  ollama pull lfm2.5:8b\n\n"
            "To change the model, edit relate_comms/models.py — the MODELS tuple is the "
            "single source for the dropdown and the default.\n\n"
            "**Changing the UI needs a rebuild.** theme.js is compiled into "
            "app/static/dist/app.js, so an edit is invisible until `npm run build` (or "
            "`npm run watch`) and a hard refresh. No version bump and no localStorage "
            "clearing: only your overrides are stored."
        ),
    },
)


def index() -> list[dict[str, str]]:
    """The section list, without the documents.

    A stats question must not pay for 14 documents, so this is what `kb()` returns by
    default. `id` and `title` are enough for a model to decide whether it needs one.
    """
    return [{"id": s["id"], "title": s["title"], "gist": s["gist"]} for s in SECTIONS]


def section(section_id: str) -> dict[str, str]:
    """One section, with its full document. Raises `ToolError` on an unknown id.

    Raising rather than returning empty is deliberate: a model that guessed an id gets
    told so, and can retry with one from the index it was given.
    """
    wanted = (section_id or "").strip().casefold()
    for entry in SECTIONS:
        if entry["id"] == wanted:
            return dict(entry)
    known = ", ".join(s["id"] for s in SECTIONS)
    raise tools.ToolError(f"no KB section {section_id!r}; known sections are: {known}")


def kb(section_id: str | None = None) -> dict[str, Any]:
    """Store stats and app documentation, in one call.

    `stats` is read from the store on every call, so it is never stale; `as_of` records
    when. `app_sections` is the index by default — pass `section` to get one document in
    full. The model reads whichever half the question needs and ignores the other.
    """
    stats = tools.evidence_counts()
    stats["as_of"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    payload: dict[str, Any] = {
        "stats": stats,
        "app_sections": index(),
        "app_version": APP_VERSION,
        "app_spec_date": APP_SPEC_DATE,
    }
    if section_id:
        payload["app_sections"] = [section(section_id)]
    return payload
