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
APP_VERSION = "2.1"
APP_SPEC_DATE = "2026-12-06"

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
            "Read this before writing Cypher. Names are literal.\n\n"
            "NODES: Thread, Correspondent, Message, Attachment, Place, Organization, "
            "Product. No `Person`, no `Node` — the other party is a `:Correspondent` "
            "keyed `person:<name>`.\n\n"
            "EDGES: (Message)-[:IN]->(Thread); (Thread)-[:WITH]->(Correspondent); "
            "(Message)-[:REPLY_TO]->(Message); (Message)-[:HAS_ATTACHMENT]->(Attachment); "
            "(Message)-[:MENTIONS]->(Place|Organization|Product).\n\n"
            ":Merged marks a node folded across platforms. Query `MATCH (n:Merged)`, "
            "not a `merged_by` property. Filter on `platforms` (a list), never `platform` "
            "— one string, and it hides a merged node.\n\n"
            "PROPERTIES ARE NOT UNIFORM. Entities use `display_name`; Thread `title`; "
            "Message `body`. Nothing has `name` — `{name: 'Zoom'}` returns zero rows "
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
        "id": "socials-export",
        "title": "Export your socials",
        "gist": "Telegram, WhatsApp, Messenger, LinkedIn, Outlook, SMS — how to download each.",
        "doc": (
            "Text only — media and attachments are never ingested into the graph, only "
            "referenced by name. For a sample world to play with, use "
            "sample_writer/out/. The guides below obtain your real downloads; drop each "
            "one into the Ingest modal. Anything dropped into Ingest is also recorded in "
            "spool/.\n\n"
            "Open the platform you have: Telegram, WhatsApp, Facebook Messenger, "
            "LinkedIn, Outlook, Android SMS."
        ),
    },
    {
        "id": "telegram-export",
        "title": "Telegram",
        "parent": "socials-export",
        "gist": "Telegram Desktop → Export data → JSON, media off, all chats.",
        "doc": (
            "Telegram Desktop → Settings → Advanced → Export Telegram data.\n\n"
            "Pick JSON, turn media off, and choose all chats — you do not "
            "export each chat separately.\n\n"
            "You get a folder like `DataExport_<date>/` holding `result.json`. Drop it in "
            "the Ingest modal. Grade A: a documented schema and your complete history.\n\n"
            "The export is plain text on disk and contains every message you have. "
            "Delete it when you are done if that matters to you."
        ),
    },
    {
        "id": "linkedin-export",
        "title": "LinkedIn",
        "parent": "socials-export",
        "gist": "Settings → Data privacy → Get a copy of your data → Basic archive.",
        "doc": (
            "LinkedIn → Settings & Privacy → Data privacy → Get a copy of your data.\n\n"
            "Choose the Basic archive. It is enough: it contains messages.csv and "
            "Connections.csv, which is all this app reads. The full archive adds media and "
            "takes far longer to arrive for no benefit here.\n\n"
            "LinkedIn emails you a download link. It expires, so download it when it "
            "arrives rather than leaving it.\n\n"
            "Drop the .zip into the Ingest modal. The app reads messages.csv and "
            "Connections.csv and ignores everything else in the archive."
        ),
    },
    {
        "id": "whatsapp-export",
        "title": "WhatsApp",
        "parent": "socials-export",
        "gist": "No official bulk export — use a third-party exporter, per chat or bulk.",
        "doc": (
            "WhatsApp has no official bulk export. Two routes work:\n\n"
            "1. Bulk (the right one): the free Contactdock Chrome extension on "
            "web.whatsapp.com → save multiple chats → pick a date range → one .zip of "
            "chats/*.html. It is the only route that feeds the weekly delta refresh.\n"
            "2. Per chat, from the phone: open a chat → More → Export chat → Without media. "
            "That writes a .txt or .zip this app reads. One chat per interaction — a "
            "fallback, not a plan.\n\n"
            "Two dialects are supported. The native chat.txt (Android export, "
            "dir-first dates, .vcf cards) and the browser extension's HTML. Both report "
            "the platform `whatsapp`; the app picks the parser per file, so you do not "
            "choose.\n\n"
            "A chat downloaded both ways is one thread, not two — the chat id hashes the "
            "title and the message key truncates to the minute."
        ),
    },
    {
        "id": "messenger-export",
        "title": "Facebook Messenger",
        "parent": "socials-export",
        "gist": "Facebook → Download your information → Messages → HTML archive.",
        "doc": (
            "Facebook → Settings → Your Facebook information → Download your information.\n\n"
            "Deselect everything except Messages, and choose HTML format (not "
            "JSON). Then request the download.\n\n"
            "Meta's download link expires in about four days, so fetch it promptly.\n\n"
            "Drop the .zip into the Ingest modal. The app reads the whole archive as one "
            "batch — do not unzip it and drop individual message files, or each file "
            "re-parses the entire export.\n\n"
            "Messenger exports are slow to produce and have no API; expect a wait between "
            "requesting and receiving."
        ),
    },
    {
        "id": "sms-export",
        "title": "Android SMS",
        "parent": "socials-export",
        "gist": "No bulk export — use SMS Backup & Restore, which writes the XML this reads.",
        "doc": (
            "Android has no official bulk SMS export. Use the app SMS Backup & "
            "Restore (SyncTech).\n\n"
            "Grant it access, then Messages only — no media, no call logs. Pick "
            "Google Drive or OneDrive as the destination (easiest to retrieve), and "
            "set a time range if your history is huge. Back up.\n\n"
            "You get one file: `sms-YYYYMMDDHHMMSS.xml`. Drop it in the Ingest modal. "
            "(If you ticked Compress backup, it arrives as `.xml.zip` — read just the "
            "same; the app opens the zip and finds the XML.)\n\n"
            "There are no chat threads in the file — the app groups messages into "
            "conversations by phone number and date. A JSON-shaped export from a "
            "different app is reported as unrecognised rather than guessed at."
        ),
    },
    {
        "id": "email-imap",
        "title": "IMAP email export/import",
        "gist": "Live IMAP, read-only. Address, password, host, port. Gmail needs an App Password.",
        "doc": (
            "There is no export to download: email is the one live source. In the Ingest "
            "modal enter the address, password, host and port and it reads the mailbox "
            "read-only.\n\n"
            "Want email in the graph without connecting an account? `sample_writer` writes "
            "`sample_writer/out/email_eml/` — a small synthetic mailbox in the shape IMAP "
            "returns (one message per file), so you can drop it into Ingest and see email "
            "alongside the other platforms.\n\n"
            "Gmail needs an App Password, not your normal password: Google Account → "
            "Security → 2-Step Verification → App passwords. Host imap.gmail.com, port "
            "993.\n\n"
            "Credentials are written to .env only after the ingest succeeds, so a wrong "
            "password leaves nothing behind.\n\n"
            "Ingesting again only adds mail newer than what is stored: older mail is "
            "skipped as already-stored, with no error. Switching mailboxes replaces the "
            "email leg — the graph holds one mailbox, and the modal turns red naming the "
            "one it will overwrite.\n\n"
            "Outlook/O365 killed basic auth; use the Outlook .pst route instead."
        ),
    },
    {
        "id": "outlook-pst",
        "title": "Outlook",
        "parent": "socials-export",
        "gist": "Export a .pst from Outlook desktop, or a date range for O365.",
        "doc": (
            "Outlook desktop only: File → Open & Export → Import/Export → Export to a "
            "file → Outlook Data File (.pst). The web version has no .pst export.\n\n"
            "The simplest route is to export your whole account root — Inbox, Sent and "
            "the rest — as long as the mailbox is not huge (a year or so is fine). "
            "That is one file and one step.\n\n"
            "On O365 you can narrow it: choose a date range such as six months. On the "
            "folder step click Filter → Advanced → Field Received → on or after the "
            "start, then on or before the end.\n\n"
            "Separate Inbox and Sent exports work too, but then drop both in the same "
            "ingest — the delta cutoff is per platform, so a second run drops the older "
            "file. It is the fiddlier option and not the one to automate.\n\n"
            "A huge .pst is media, not mail: attachments sit in the file at full size. "
            "This app records only their name, type and size and never reads the bytes, "
            "so prune large attachments first if you can — otherwise ingest anyway, it "
            "just takes longer.\n\n"
            "Outlook is its own platform (`outlook`), not a variant of Email: a "
            "point-in-time file against a live mailbox."
        ),
    },
    {
        "id": "ingest",
        "title": "How ingesting works",
        "gist": "Drop files, press Ingest. Embeds are a separate step and purge separately.",
        "doc": (
            "Drop your file or folder, review the ready list, press Ingest. The preview "
            "shows size and whether a file is already ingested; it does not count "
            "messages, because that needs the full parse it exists to avoid.\n\n"
            "Embeds are SEPARATE. Use Embed Ingest at the top of the modal; it runs at "
            "its own pace and Delete Embeds purges vectors alone. Nothing is lost by "
            "embedding late.\n\n"
            "Delta append is automatic: re-ingest the same account and only new rows "
            "are added. The one error is dropping the exact same payload twice — it is "
            "recognised and refused, not double-written.\n\n"
            "Gates (all optional, each on by default): exclude silent groups (Telegram/"
            "WhatsApp/Messenger), spam groups, email/Outlook threads with more than 10 "
            "messages and no reply, and sponsored LinkedIn threads (InMail or a "
            "LinkedIn Member / Talent Solutions sender the owner never replied to).\n\n"
            "Truncate Graph DB empties the graph, index and embeds; Delete Spool empties "
            "the spool. Both live in the Ingest modal and are different buttons."
        ),
    },
    {
        "id": "privacy",
        "title": "What is scrubbed, and when",
        "gist": "Phone numbers, addresses and card numbers are aliased BEFORE the write.",
        "doc": (
            "These are the most sensitive files a person owns. Three things follow:\n\n"
            "Everything is local. No cloud, no telemetry, no outbound call except a "
            "loopback Ollama on 127.0.0.1:11434. The store is one file on your disk.\n\n"
            "The scrub gate runs before the write, not after. Phone numbers, "
            "addresses and card numbers are replaced with stable aliases (PHONE-1) "
            "before a row reaches the graph. The alias → real mapping is memory-only by "
            "default: it is a re-identification key, so it is not persisted.\n\n"
            "Refusals are visible. Nothing is silently dropped. Unknown message types "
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
            "By default, no. The app makes no outbound call except to a local Ollama "
            "on 127.0.0.1. There is no account, no sync, no telemetry. The store is one "
            "file on your disk, protected by your own filesystem permissions.\n\n"
            "The one thing that changes this is the MCP surface — it lets another "
            "agent read the store. It is gated by two keys in store/profile/mcp.json:\n\n"
            "`read_key` — full read, zero write. It can read every message, sender and "
            "entity, and run read-only Cypher. It cannot modify or delete.\n\n"
            "`write_key` — god mode. It stands the read-only guard aside, so Cypher "
            "can DETACH DELETE the whole graph. `confirm` does not protect against that.\n\n"
            "So: use the read key unless an agent genuinely must ingest. The write key is "
            "a separate secret handed over deliberately, not a toggle.\n\n"
            "This is a handshake, not a wall. Anyone who can launch a process as you "
            "can read mcp.json. It stops a different agent quietly connecting; it does "
            "not stop malware running as you."
        ),
    },
    {
        "id": "mcp-keys",
        "title": "Let my IDE's agent read this",
        "gist": "relate-comms-mcp over stdio. Two keys in store/profile/mcp.json.",
        "doc": (
            "The MCP server speaks MCP over stdio: your IDE launches it, it lives as "
            "long as the session, and it dies with it. No port, no service, nothing to "
            "keep running. It is not part of start.bat.\n\n"
            "Install once so the command exists anywhere:\n"
            "  pip install -e \".[app]\"\n\n"
            "Then add the client config. Zed: settings.json → context_servers.\n"
            "Claude Desktop: claude_desktop_config.json → mcpServers.\n"
            "Claude Code: claude mcp add relate-comms relate-comms-mcp -e "
            "RELATE_MCP_KEY=r_...\n\n"
            "  { \"command\": \"relate-comms-mcp\", \"env\": { \"RELATE_MCP_KEY\": \"r_...\" } }\n\n"
            "Keys are generated on the first connection, not at install — nothing "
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
            "The chat runs a model on your own machine (Ollama, 127.0.0.1:11434 — set "
            "OLLAMA_HOST for a different one) and "
            "answers by calling the toolset. A stronger model, on a GPU, is recommended. "
            "Every answer comes from a tool call, and the "
            "trace of what it asked is shown beside the reply.\n\n"
            "It can: count what is stored, search by meaning or by exact words, run "
            "the seven pre-written Cypher templates (it does not write raw Cypher), and "
            "answer questions about this app (that is this KB).\n\n"
            "It cannot write. There is no write toggle and no ingest tool in the chat, "
            "permanently. Writing from a conversational box is the one place a misread "
            "model turn costs data. Use the Ingest modal or the MCP write key.\n\n"
            "It cannot open a thread for you. Search results land in the Viewer; "
            "click one to open it. That is deterministic and needs no model.\n\n"
            "The dropdown pins a tool: the model still writes the arguments, it just does "
            "not spend time choosing. With a weak model, pin the tool you want from the "
            "dropdown; with a strong model, leave it on '-auto-' and let it route."
        ),
    },
    {
        "id": "graph-model",
        "title": "What the nodes and edges mean",
        "gist": "Thread, Correspondent, Message, Attachment, plus Place, Organization, Product.",
        "doc": (
            "Your comms become graph nodes, seven platforms folded into one structure:\n\n"
            "Thread — one conversation.\n"
            "Correspondent — the other party, folded across platforms by name, phone "
            "and email.\n"
            "Message — one message.\n"
            "Attachment — a file a message mentions. Metadata only; bytes are never "
            "read.\n"
            "Place / Organization / Product — named in a message body, extracted by "
            "dictionary and rules, never by an LLM.\n\n"
            "Your own companies, brands and places appear only if they are in the "
            "dictionaries — org_dictionary and place_dictionary in "
            "relate_comms/extract.py. A real install is expected to add them there; the "
            "generic model alone will miss names it has never seen.\n\n"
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
        "gist": "pip install -e \".[app]\", then python -m app on port 8100.",
        "doc": (
            "Requires Python 3.11+. Node 22+ only if you change the UI — dist/app.js is "
            "committed, so a clone runs without npm.\n\n"
            "  1. pip install -e \".[app]\"\n"
            "  2. python -m app            → http://127.0.0.1:8100\n"
            "  3. start.bat (Windows)      → rebuilds the UI, opens browser + server\n\n"
            "The port is 8100.\n\n"
            "AI chat is optional: install Ollama and pull a model, and a stronger "
            "model plus a GPU is recommended for good answers. Setup, model choice "
            "and per-platform imports: SETUP.md."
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
