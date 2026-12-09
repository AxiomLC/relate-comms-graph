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
import math
from typing import Any

from . import tools

# **A string counter, incremented by 0.1 per spec change.** `"2.10"` and `"2.1"` compare
# equal as floats, so this is never parsed as one — it is a label, not a number.
APP_VERSION = "2.2"
APP_SPEC_DATE = "2026-12-09"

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
        "id": "overview",
        "title": "What is this app?",
        "gist": "A local graph of all your messages, from seven platforms, searchable by word or meaning, with a chat agent and an MCP surface for your IDE.",
        "doc": (
            "This app turns your own message history into one local graph and lets you "
            "query it.\n\n"
            "IT PULLS IN\n"
            "Telegram, WhatsApp, Facebook Messenger, LinkedIn, email over IMAP, Outlook "
            ".pst, and Android SMS — all folded into one structure.\n\n"
            "IT BUILDS A GRAPH\n"
            "Threads, the people in them (Correspondents), and the Place, Organization and "
            "Product names mentioned in message bodies. Edges come from the export "
            "(sender, recipient, reply, thread), so the structure is given, not guessed.\n\n"
            "YOU CAN ASK IT\n"
            "- By exact words — full-text search over message bodies.\n"
            "- By meaning — vector search, once embeddings are built.\n"
            "- By structure — the seven pre-written Cypher templates (who talks about a "
            "topic, what brands come up, who went quiet).\n"
            "- In plain English — the chat agent fills those templates for you.\n\n"
            "IT IS LOCAL\n"
            "One file on your disk. No cloud, no account, no telemetry. Phone numbers, "
            "addresses and card numbers are aliased before they are written.\n\n"
            "OTHER AGENTS CAN READ IT\n"
            "An MCP server exposes the graph to your IDE, behind a read key or a write key."
        ),
    },
    {
        "id": "graph-schema",
        "title": "How to query this graph",
        "gist": "Cypher and graph schema: node labels, edge names, the :Merged marker, property names, and the traps that return zero rows.",
        "doc": (
            "Read this before writing Cypher. Names are literal.\n\n"
            "NODES\n"
            "- Thread, Correspondent, Message, Attachment, Place, Organization, Product.\n"
            "- No `Person`, no `Node` — the other party is a `:Correspondent` keyed "
            "`person:<name>`.\n\n"
            "EDGES\n"
            "- (Message)-[:IN]->(Thread)\n"
            "- (Thread)-[:WITH]->(Correspondent)\n"
            "- (Message)-[:REPLY_TO]->(Message)\n"
            "- (Message)-[:HAS_ATTACHMENT]->(Attachment)\n"
            "- (Message)-[:MENTIONS]->(Place|Organization|Product)\n\n"
            "THREE RULES THAT BITE SILENTLY\n"
            "1. **Properties are not uniform.** Entities use `display_name`; Thread "
            "`title`; Message `body`. Nothing has `name` — `{name: 'Zoom'}` returns zero "
            "rows and no error.\n"
            "2. **`:Merged` is a label, not a property.** `MATCH (n:Merged)`. Filter on "
            "`platforms` (a list), never `platform` — one string, and it hides a merged node.\n"
            "3. **No Thread-to-entity edge.** Go through the Message. A person has no "
            "MENTIONS edge either — go `:WITH` -> Thread -> Message.\n\n"
            "EXAMPLE\n"
            "MATCH (t:Thread {key:$k})<-[:IN]-(m:Message)-[:MENTIONS]->(e:Merged) "
            "RETURN labels(e)[0], e.display_name, count(m) ORDER BY count(m) DESC"
        ),
    },
    {
        "id": "vectors",
        "title": "Searching by meaning (vectors)",
        "gist": "Vector indexes: msg_emb for messages, and emb_profile on Thread, Correspondent, Place, Organization and Product. How to search a node by meaning.",
        "doc": (
            "Two vector indexes, one per kind of thing you can search by meaning.\n\n"
            "MESSAGES have `msg_emb`. Thread, Correspondent, Place, Organization and Product "
            "have `emb_profile`.\n\n"
            "INDEXES\n"
            "- msg_emb - Message\n"
            "- thread_profile_emb - Thread\n"
            "- corr_profile_emb - Correspondent\n"
            "- place_profile_emb - Place\n"
            "- org_profile_emb - Organization\n"
            "- product_profile_emb - Product\n\n"
            "SEARCHING A NODE\n"
            "MATCH (p:Place) SEARCH p IN (VECTOR INDEX place_profile_emb FOR $v LIMIT 20) "
            "SCORE AS s RETURN p.display_name, s ORDER BY s DESC\n\n"
            "The label and the index must agree. `msg_emb` holds only Messages; "
            "`place_profile_emb` only Places.\n\n"
            "WHEN TO USE IT\n"
            "Search messages for what was said. Search a node when you half-remember a NAME "
            "and want the exact one.\n\n"
            "A profile embeds the name and kind, not what the thing does. 'Cloudflare' "
            "matches 'cloud infrastructure company'; 'car brands' returns Department of "
            "Transport. A node search never finds a topic - for that, search messages and "
            "hop to the entity.\n\n"
            "THE VECTOR\n"
            "No embed() in Cypher. Call embed_query, then bind its vector as $v. "
            "A hand-built list returns zero rows and no error."
        ),
    },
    {
        "id": "platforms",
        "title": "What can I import?",
        "gist": "Which platforms can be imported: Telegram, WhatsApp, Facebook Messenger, LinkedIn, email IMAP, Outlook, and Android SMS.",
        "doc": (
            "Seven platforms, one graph. Ingest any subset, in any order, any number of "
            "times — every write is a MERGE on a stable key, so a re-ingest updates rather "
            "than duplicates.\n\n"
            "- **Telegram** — Desktop export (`result.json`). Grade A, documented schema.\n"
            "- **WhatsApp** — per-chat `.txt`/`.zip`, or the extension's HTML. No official "
            "bulk export.\n"
            "- **Messenger** — Download your information, HTML archive. Slow, no API.\n"
            "- **LinkedIn** — Basic archive (`messages.csv`). The file is named "
            "`..._<date>.zip.zip` — a double `.zip`; that is LinkedIn's naming, not a fault.\n"
            "- **Email** — live IMAP, read-only: Gmail, Hostinger, cPanel, Yahoo, iCloud, Zoho.\n"
            "- **Outlook** — `.pst` export. Its own platform, not a variant of Email.\n"
            "- **SMS (Android)** — SMS Backup & Restore XML or `.xml.zip`. No bulk export.\n\n"
            "Full detail: README.md, 'What it handles'."
        ),
    },
    {
        "id": "socials-export",
        "title": "Export your socials",
        "gist": "How to download your history from each social network and messaging app, ready to drop into the Ingest modal.",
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
        "gist": "Export Telegram desktop: Settings, Advanced, Export data, JSON format, all chats, media off.",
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
        "gist": "Export LinkedIn: Settings and Privacy, Data privacy, Get a copy of your data, Basic archive with messages.csv.",
        "doc": (
            "LinkedIn → Settings & Privacy → Data privacy → Get a copy of your data.\n\n"
            "Choose the Basic archive. It is enough: it contains messages.csv and "
            "Connections.csv, which is all this app reads. The full archive adds media and "
            "takes far longer to arrive for no benefit here.\n\n"
            "LinkedIn emails you a download link. It expires, so download it when it "
            "arrives rather than leaving it.\n\n"
            "You get `Basic_LinkedInDataExport_<date>.zip.zip` — a DOUBLE `.zip`. That is "
            "LinkedIn's own naming, not a download fault: the archive name already ends in "
            "`.zip` and the server adds a `.zip` extension on top. It is the correct file; "
            "do not strip the second `.zip` or re-zip it before ingesting.\n\n"
            "Drop it into the Ingest modal. The app reads messages.csv and "
            "Connections.csv and ignores everything else in the archive."
        ),
    },
    {
        "id": "whatsapp-export",
        "title": "WhatsApp",
        "parent": "socials-export",
        "gist": "Export WhatsApp chats: no official bulk export, so use a third-party exporter per chat or in bulk.",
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
        "gist": "Export Facebook Messenger: Download your information, Messages only, HTML format.",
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
        "gist": "Export Android text messages: SMS Backup & Restore writes the XML file this app reads. No bulk export.",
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
        "gist": "Connect a live email mailbox over IMAP, read-only: address, password, host, port. Gmail needs an App Password.",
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
        "gist": "Export Outlook to a .pst file from desktop Outlook, or download a date range for Office 365.",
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
        "gist": "Ingesting files, and turning on embeddings so semantic or meaning search works. Embed Ingest and Delete Embeds are buttons in the Ingest modal.",
        "doc": (
            "1. Drop a file or folder and review the ready list.\n"
            "2. Press **Ingest**.\n\n"
            "The preview shows size and whether a file was already ingested. It does not "
            "count messages — that needs the full parse.\n\n"
            "EMBEDS ARE SEPARATE\n"
            "Meaning search needs embeddings, and an ingest does NOT create them. Open the "
            "**Ingest modal**; **Embed Ingest** is the button at the top. **Delete Embeds** "
            "purges the vectors alone. Nothing is lost by embedding late.\n\n"
            "DELTA IS AUTOMATIC\n"
            "Re-ingest the same account and only new rows are added. Dropping the exact "
            "same payload twice is recognised and refused, not double-written.\n\n"
            "GATES (optional, each on by default)\n"
            "- Exclude silent groups — Telegram, WhatsApp, Messenger.\n"
            "- Exclude spam groups.\n"
            "- Exclude email/Outlook threads over 10 messages with no reply.\n"
            "- Exclude sponsored LinkedIn threads (InMail, Talent Solutions, never replied to).\n\n"
            "TWO DESTRUCTIVE BUTTONS, DIFFERENT THINGS\n"
            "- **Truncate Graph DB** — empties the graph, index and embeds.\n"
            "- **Delete Spool** — empties the spool, keeps the graph."
        ),
    },
    {
        "id": "privacy",
        "title": "What is scrubbed, and when",
        "gist": "What is scrubbed before writing to the graph: phone numbers, postal addresses and card numbers become aliases.",
        "doc": (
            "These are the most sensitive files a person owns. Three consequences:\n\n"
            "1. **Everything is local.** No cloud, no telemetry, no outbound call except a "
            "loopback Ollama. The store is one file on your disk.\n"
            "2. **The scrub gate runs before the write, not after.** Phone numbers, "
            "addresses and card numbers become stable aliases (`PHONE-1`) before a row "
            "reaches the graph. The alias -> real mapping is memory-only by default: it is "
            "a re-identification key, so it is not persisted.\n"
            "3. **Refusals are visible.** Nothing is silently dropped. Unknown message "
            "types are counted, unrecognised files are reported and kept, and every ingest "
            "ends with a verdict per file.\n\n"
            "Card numbers are checked with Luhn before being treated as a card, so a "
            "random 16-digit number is not aliased as one."
        ),
    },
    {
        "id": "security-risk",
        "title": "Is my message history at risk?",
        "gist": "Is my data safe? Local-only by default. The one risk is the MCP write key, which can delete the whole graph.",
        "doc": (
            "**By default, no.** No account, no sync, no telemetry, and no outbound call "
            "except to a local Ollama. The store is one file on your disk, protected by "
            "your own filesystem permissions.\n\n"
            "The one thing that changes this is MCP, which lets another agent read the "
            "store. It is gated by two keys in `store/profile/mcp.json`:\n\n"
            "- **`read_key`** — full read, zero write. Every message, sender and entity, "
            "plus read-only Cypher. It cannot modify or delete.\n"
            "- **`write_key`** — god mode. It stands the read-only guard aside, so Cypher "
            "can DETACH DELETE the whole graph. `confirm` does not protect against that.\n\n"
            "So: use the read key unless an agent genuinely must ingest. The write key is a "
            "separate secret handed over deliberately, not a toggle.\n\n"
            "**This is a handshake, not a wall.** Anyone who can launch a process as you "
            "can read `mcp.json`. It stops a different agent quietly connecting; it does "
            "not stop malware running as you."
        ),
    },
    {
        "id": "mcp-keys",
        "title": "MCP",
        "gist": "Connect an IDE or agent over MCP: relate-comms-mcp over stdio, with a read key or a write key in store/profile/mcp.json.",
        "doc": (
            "The MCP server speaks MCP over stdio: your IDE launches it, it lives as long "
            "as the session, and dies with it. No port, no service, nothing to keep "
            "running. It is not part of `start.bat`.\n\n"
            "1. Install once so the command exists anywhere:\n"
            "     pip install -e \".[app]\"\n"
            "2. Add the client config — Zed: `settings.json` -> `context_servers`; "
            "Claude Desktop: `claude_desktop_config.json` -> `mcpServers`; "
            "Claude Code: `claude mcp add relate-comms relate-comms-mcp -e RELATE_MCP_KEY=r_...`\n\n"
            "     { \"command\": \"relate-comms-mcp\", \"env\": { \"RELATE_MCP_KEY\": \"r_...\" } }\n\n"
            "3. Start the client once. Keys are generated on the first connection, not at "
            "install — nothing prompts you. Paste a key from the `mcp.json` it wrote.\n\n"
            "To rotate keys, delete that file. Restart the client fully after a config "
            "edit — a window reload does not re-spawn child processes.\n\n"
            "A SKILL HELPS\n"
            "A tool list says what exists, not which tool answers which question. Relate "
            "publishes a skill for that: relatedb.ai/skills/relate-graphrag. Install it in "
            "your IDE's skills directory and the agent reads the retrieval pattern first."
        ),
    },
    {
        "id": "ollama-models",
        "title": "Your Ollama models",
        "gist": "Add or change your local Ollama language models: the MODELS tuple puts a model in the chat dropdown, RAW_CYPHER_MODELS lets it write Cypher.",
        "doc": (
            "The chat runs a local model through Ollama (127.0.0.1:11434). Two tuples in "
            "`relate_comms/models.py` configure it, and nothing else needs editing:\n\n"
            "MODELS = (\"their-model:latest\",)\n"
            "RAW_CYPHER_MODELS = (\"their-model:latest\",)\n\n"
            "**Slot 1 — `MODELS`** puts the model in the chat dropdown and makes it a "
            "default candidate. Do this first. It gets the four safe tools.\n\n"
            "**Slot 2 — `RAW_CYPHER_MODELS`** additionally offers `run_cypher` under "
            "'-auto-'. Add the model here only if it is strong and reliably writes Cypher "
            "against this schema. The failure is silent: a wrong property returns zero "
            "rows, so it reports 'nothing found' over data that exists. The seven "
            "templates exist so this is never needed.\n\n"
            "Both lists are empty of your models by default — the three shipped in MODELS "
            "are just what one machine had. Replace them.\n\n"
            "Check a model before trusting it:\n"
            "  python -m tools.probe_chat --model your-model:latest\n"
            "It checks the two things that matter — does it call tools at all, and does "
            "it finish before its token budget runs out."
        ),
    },
    {
        "id": "chat",
        "title": "UI agent chatbox",
        "gist": "The UI agent chatbox: read-only, four tools, one tool round per turn. Pin a tool for weak models, use -auto- for strong ones.",
        "doc": (
            "A chat over your own graph. Every answer comes from a tool call, and the "
            "trace of what it asked is shown beside the reply.\n\n"
            "Counts, names and dates are read from the store, never guessed. A `truncated` "
            "result means the answer is partial, and the reply says so.\n\n"
            "IT CAN\n"
            "- Count what is stored; search by meaning or by exact words.\n"
            "- Run the seven pre-written Cypher templates (never raw Cypher).\n"
            "- Open a thread, person or entity in the Viewer when you ask.\n"
            "- Answer questions about this app (this KB).\n\n"
            "IT CANNOT: write anything. No write toggle, no ingest, permanently.\n\n"
            "PIN OR -auto-\n"
            "A pin narrows the model to one tool: it still writes the arguments, it just "
            "does not choose. **Weak models work better pinned** — choosing is the slow, "
            "error-prone part on a CPU-only box. Strong models belong on '-auto-'.\n\n"
            "SHOWING A NODE\n"
            "Say 'show', 'display', 'open' or 'view' and the model ends its reply with "
            "`SHOW:<key>`; the Viewer opens it. Threads are the default. **This may take a "
            "second turn** — one finds the rows, the next opens one.\n\n"
            "WHICH MODELS: yours — see 'Your Ollama models'. Nothing is greyed."
        ),
    },
    {
        "id": "graph-model",
        "title": "What the nodes and edges mean",
        "gist": "What the graph nodes and edges mean: Thread, Correspondent, Message, Attachment, Place, Organization, Product.",
        "doc": (
            "Your comms become graph nodes — seven platforms folded into one structure.\n\n"
            "NODES\n"
            "- **Thread** — one conversation.\n"
            "- **Correspondent** — the other party, folded across platforms by name, phone "
            "and email.\n"
            "- **Message** — one message.\n"
            "- **Attachment** — metadata only; bytes are never read.\n"
            "- **Place / Organization / Product** — named in a message body, extracted by "
            "dictionary and rules, never by an LLM.\n\n"
            "EDGES ARE DATA, NOT GUESSES\n"
            "`from`, `to`, `reply_to` and `thread` come from the export itself. That is why "
            "this is a graph rather than a pile of documents — the structure is given, not "
            "inferred.\n\n"
            "YOUR OWN NAMES\n"
            "Your companies, brands and places appear only if they are in the "
            "dictionaries — `org_dictionary` and `place_dictionary` in "
            "`relate_comms/extract.py`. A real install is expected to add them there; the "
            "generic model alone will miss names it has never seen.\n\n"
            "MERGED NODES\n"
            "A merged node draws a grey glyph and an orange halo — the visual claim that "
            "two spellings are one person. Filter on `platforms`, never `platform`.\n\n"
            "The owner is never a Correspondent."
        ),
    },
    {
        "id": "running",
        "title": "How to start it",
        "gist": "Start the app: pip install, then python -m app on port 8100. Also start.bat on Windows.",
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

    A stats question must not pay for 18 documents, so this is what `kb()` returns by
    default. `id` and `title` are enough for a model to decide whether it needs one.
    """
    return [{"id": s["id"], "title": s["title"], "gist": s["gist"]} for s in SECTIONS]


# **BM25 over the 20 sections, so the model does not have to guess an id.**
#
# Measured 2026-12-08: a 4B given the index still called `kb(section="ollama-models")` for
# "how do I turn on embeddings" — the right answer is in the `ingest` section, and it picked
# a section whose doc merely contains the word "search". Asking a 4B to route over 18 ids is
# the same mistake as asking it to write Cypher: it fails *plausibly*. So the choice moves
# here, deterministically, exactly as the seven templates did for Cypher.
#
# **Why BM25 and not the vector index.** Eighteen short app docs against a typed question is
# a lexical problem — "embeddings", "MCP", "Outlook" are words a user types and the corpus
# contains. No embeddings to build, no store round-trip, deterministic and instant.
#
# **Field weighting is the whole trick.** A word in the title says what the section IS; the
# same word in the doc may be incidental ("search" appears in `chat`, `ingest` and
# `platforms`). Title is weighted ×3 and gist ×2 so `ollama-models` cannot win a question
# about embeddings just because it mentions search.
_STOP = frozenset("""a an and are as at be by can do does for from has have how i if in into is
 it its me my of on or our so that the their them then there these this to up was we were what
 when where which who why will with you your about see show tell need want use there here just
 also get got make made some any all like look looks way thing kind sort""".split())

# **Words that appear everywhere and so identify nothing.** "app" is in nearly every gist;
# left in, "what is this app?" ranks `running` top purely on term count. A term this common
# is dropped *only when it is the sole surviving term* — see `search()`.
_GENERIC = frozenset({"app", "message", "chat", "data", "file", "thing"})


def _tokens(text: str) -> list[str]:
    """Lowercased word tokens, stopwords dropped, a trailing `s` folded off.

    The fold is crude and deliberate: "embeddings" must match "embedding", and "models"
    must match "model". One suffix, no stemming library, no dependency.
    """
    out: list[str] = []
    for raw in str(text or "").lower().replace("_", " ").split():
        word = "".join(ch for ch in raw if ch.isalnum())
        if len(word) < 2 or word in _STOP:
            continue
        out.append(word[:-1] if len(word) > 4 and word.endswith("s") else word)
    return out


def _field_text(entry: dict[str, str]) -> str:
    """Title three times, gist twice, doc once — repetition is the field weight."""
    return " ".join(
        [entry["title"]] * 3 + [entry["gist"]] * 2 + [entry.get("doc", "")]
    )


def search(query: str, limit: int = 3) -> list[dict[str, str]]:
    """The sections whose text best matches `query`, best first. Empty on no match.

    Returns **up to `limit`** sections, each with its full `doc`, so a model that is unsure
    can answer from all of them rather than picking one. A score of 0 means a word the user
    typed appears nowhere in the KB — an honest "nothing matched" beats a nearest guess,
    because the wrong section is what produced the invented "Settings > Enable Embeddings"
    answer in the first place.
    """
    terms = _tokens(query)
    if not terms:
        return []
    # **A question made only of generic words is asking what the app IS.** "what is this app"
    # reduces to `['app']`, which every section mentions; ranking on it is noise. Once
    # `overview` exists it is the honest answer, and an empty query still returns it.
    if all(term in _GENERIC for term in terms):
        return [dict(s, score=0.0) for s in SECTIONS if s["id"] == "overview"][:1]

    docs = {s["id"]: _tokens(_field_text(s)) for s in SECTIONS}
    n = len(docs)
    avg = sum(len(d) for d in docs.values()) / max(n, 1) or 1.0

    # Document frequency per term, for the IDF half of BM25.
    df: dict[str, int] = {}
    for toks in docs.values():
        for term in set(toks):
            df[term] = df.get(term, 0) + 1

    k1, b = 1.5, 0.75
    scored: list[tuple[float, dict[str, str]]] = []
    for entry in SECTIONS:
        toks = docs[entry["id"]]
        length = len(toks) or 1
        score = 0.0
        for term in terms:
            tf = toks.count(term)
            if not tf:
                continue
            idf = math.log(1 + (n - df.get(term, 0) + 0.5) / (df.get(term, 0) + 0.5))
            score += idf * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * length / avg))
        if score > 0:
            scored.append((score, entry))

    if not scored:
        return []
    scored.sort(key=lambda pair: pair[0], reverse=True)
    # **Everything within 60% of the best is "similar enough".** A hard top-3 would pad a
    # confident single hit with two irrelevant sections; a hard top-1 would hide the second
    # section when the question genuinely spans two (export + ingest).
    best = scored[0][0]
    out = [dict(entry, score=round(score, 2)) for score, entry in scored[:limit]
           if score >= best * 0.6]
    return out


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


def kb(section_id: str | None = None, query: str | None = None) -> dict[str, Any]:
    """Store stats and app documentation, in one call.

    **Three modes, chosen by what the caller passes:**

    - `query="embeddings"` — **the one a model should use.** BM25 over every section, "
            "returning **up to three** sections with their full docs. This exists because a
        4B cannot route over 18 ids: asked about embeddings it picked a section whose doc
        merely mentions "search", then invented a settings toggle. The choice is now a
        scorer, not a guess.
    - `section_id="ingest"` — one exact section, for a caller that already knows the id.
    - neither — the index, for a caller that wants to see what exists.

    `stats` is returned in the index mode only: a how-to question is about the app, not the
    store, and the counts cost ~600 chars of budget the doc needs.
    """
    stats = tools.evidence_counts()
    stats["as_of"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if query and query.strip():
        matches = search(query)
        if matches:
            return {
                "query": query,
                "app_sections": matches,
                "match_count": len(matches),
                "app_version": APP_VERSION,
                "app_spec_date": APP_SPEC_DATE,
            }
        # **No match is reported, not papered over.** Sending an arbitrary "nearest"
        # section is what produced a confident wrong answer in the first place.
        return {
            "query": query,
            "app_sections": index(),
            "match_count": 0,
            "note": "no section matched; the index is below — pass one id as `section`",
            "app_version": APP_VERSION,
            "app_spec_date": APP_SPEC_DATE,
        }

    payload: dict[str, Any] = {
        "stats": stats,
        "app_sections": index(),
        "app_version": APP_VERSION,
        "app_spec_date": APP_SPEC_DATE,
    }
    if section_id:
        payload["app_sections"] = [section(section_id)]
    return payload
