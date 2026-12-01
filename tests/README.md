# tests/

## Which tests to run — read this first

**Do not run the whole suite for every edit.** It is 690 tests and ~52 s, and 45 s of that
is ingest, adapters and subprocesses that a UI, chat, tool-signature or MCP-binding change
cannot possibly affect. Run the lane that matches what you touched.

```bash
python -m pytest -q                 # fast lane, ~25 s — the default
python -m pytest -q -m slow         # only the slow lane
python -m pytest -q -m ""           # everything, before calling a step done
```

`addopts = "-m 'not slow'"` in `pyproject.toml` makes the fast lane the default, so a bare
`pytest` never pays for a world rebuild. `-m ""` is the escape hatch that deselects nothing.

### Pick by what you changed

| You changed | Run | Time |
|---|---|---|
| `app/ui/src/**` (any `.jsx`, `.css`, `theme.js`) | **no test exists** — `npm run build` is the check | 2 s |
| `app/routers/chat.py` | `tests/test_chat.py` | 0.2 s |
| `relate_comms/tools.py` (search, slice, cypher) | `test_tools.py test_search.py test_cypher_guard.py` | 7 s |
| `app/mcp/**` | `test_mcp_server.py test_mcp_config.py test_mcp_activity.py` | 1 s |
| `app/jobs.py` | `test_jobs.py` | 0.2 s |
| `relate_comms/canon.py` | `test_canon.py test_canon_wiring.py test_products.py` | 6 s |
| `relate_comms/extract.py` | `test_extract_places.py test_extract_hygiene.py` | 7 s |
| `relate_comms/link.py` | `test_link.py` | 4 s |
| `relate_comms/scrub.py` | `test_scrub.py` | 0.1 s |
| `app/chat_trace.py` | `test_chat_trace.py` | 0.3 s |
| `scripts/selfcheck.py` | `test_selfcheck.py` | 1.5 s |
| one adapter (`adapters/*.py`) | that adapter's `test_<platform>_ingest.py` | 2 s |
| `relate_comms/ingest.py` | `test_ingest_pipeline.py test_delta.py test_stage_artifacts.py` | 35 s |
| `sample_writer/**` | `test_sample_writer.py` | 7 s |
| **anything in the chat/tool layer** | the 8-file set below | **8 s** |

**The chat and tool layer set** — chat, tools, search, cypher guard, jobs, MCP
server/config/activity. (Named for `PARAMS.md`, the design record this lane was built
against; the doc is gone, the lane is not.)

```bash
python -m pytest -q tests/test_chat.py tests/test_tools.py tests/test_search.py \
  tests/test_cypher_guard.py tests/test_jobs.py tests/test_mcp_server.py \
  tests/test_mcp_config.py tests/test_mcp_activity.py
```

127 tests, 8 s. None of them touches an adapter, an extractor or the sample world.

### The rule

1. **Targeted file(s) while iterating.** Seconds, not minutes.
2. **`pytest -q` (fast lane) before you call a step done.** 25 s.
3. **`pytest -q -m ""` before a rebuild, a release, or a change to `ingest.py`,
   `writer.py`, `canon.py`, `extract.py` or `link.py`.** Those are the files where a
   change in one place breaks a test three files away.

**Why 25 s and not 5 s:** almost all of the fast lane is import time — `relate_comms.tools`
pulls in `extract`, and `extract` used to pull in `spacy` → `torch` at module level (1.9 s per
process). That import is now lazy, so the lane is ~28 s and falling.

---

`python -m pytest tests -q -m ""` → **690 passed, 10 skipped**, ~52 s.

Two kinds of test live here, and they answer different questions:

| | Answers | Cost |
|---|---|---|
| **Unit / rule tests** | "did this specific decision break?" | ms |
| **Generated-world tests** | "is the whole pipeline still sane?" | seconds |

A re-ingest tells you volume and shape; it cannot tell you that one rule flipped. The
`Kensington Market` truncation was invisible in a 700-node graph and obvious in a test.
Keep both.

---

## Where the payloads come from

**Nothing here reads your personal exports.** Every "real" file is a **generated sample
world**, committed under `spool/real/`, so the suite runs on any clone.

| Test | Payload | Shape |
|---|---|---|
| `test_sms_ingest.py` | `spool/real/sms/sms-20261101000000.xml` | Android *SMS Backup & Restore*, 129 msgs, 30 chats, text only |
| `test_linkedin_ingest.py` | `spool/real/linkedin/Basic_LinkedInDataExport_11-01-2026.zip.zip` | LinkedIn zip, 167 msgs |
| `test_messenger_ingest.py` | `spool/real/messenger/facebook-sampleuser-2026-11-01-1G300tUX.zip` | Messenger zip, 668 msgs |
| `test_whatsapp_ingest.py` | `spool/real/whatsapp/whatsapp-chats-20261101.zip` | **HTML** dialect, 136 msgs |
| `test_outlook_ingest.py` | `tests/fixtures/outlook/Outlook.pst`, else `spool/real/outlook/**/*.pst` | Aspose sample mailbox |

`spool/real/gmail/`, `spool/real/imap/` and `spool/real/outlook/` are **empty by design**.
Email is one platform with many providers, and a mailbox is not a file you can commit —
those legs are exercised by `test_sample_writer.py`'s `.eml` tree instead. The Outlook
test falls back to `spool/real/outlook/` so a real drop-in `.pst` is picked up when one
appears, and skips cleanly when none does.

**A `.pst` cannot be generated in pure Python** — libpff reads the container format but
does not write it — which is why that one fixture is committed rather than generated.

---

## What `sample_writer` produces, and what is covered

`sample_writer/config.py::VARIANTS` is the source of truth. Every artifact it writes is
tested, or is a documented gap:

| Platform | Variants written | Covered by |
|---|---|---|
| `email` | `eml` | `test_email_eml_tree_parses_through_the_real_parser`, boundary tests |
| `telegram` | `bulk`, `single` | `test_telegram_bulk_ingests`; `single` via `test_ingest_pipeline.py` |
| `whatsapp` | `web` (native `chat.txt`), `html` | both dialects, including parser routing |
| `messenger` | `zip`, `dir` | `test_messenger_*`; `dir` reaches `ingest` as one batch |
| `linkedin` | `zip`, `dir` | `zip` parsed; `dir` is a documented gap (CSVs are inputs) |
| `sms` | `xml`, `xml_zip`, `json_app` | `xml` + `xml_zip` parse; `json_app` is a **negative case** |
| `outlook` | `copy` | `test_outlook_ingest.py` |

`test_every_artifact_is_either_detected_or_documented` walks the whole generated tree and
fails on any artifact that neither detects nor appears in its `known_gaps` tuple. That is
the guard against a new variant being written and silently untested.

### Wiring a new format

When `VARIANTS` gains a shape, three things are needed:

1. **A writer** in `sample_writer/writers/<platform>.py`.
2. **A test** that the artifact detects and parses — add it next to the existing
   per-platform tests in `test_sample_writer.py`.
3. **A decision** for `test_every_artifact_is_either_detected_or_documented`: either the
   artifact detects (nothing to do), or it is a deliberate gap and gets an entry in
   `known_gaps` with a reason.

A format the app is *meant* to reject (`sms_json_app`) is as valuable as one it accepts:
it pins "we do not guess".

---

## Speed

The full suite is ~52 s, dominated by whole-world generation, not by test count. (It used to be
dominated by `spacy.load` too; `extract.py` now imports spaCy lazily, which took 30 s off the
suite and 1.8 s off every server start.) Two rules keep it there:

- **Never call `spacy.load` in a test.** Use `extract._ensure_model()` (cached per
  process), or a module-scoped fixture. A bare `spacy.load` costs ~1 s each time.
- **Generate a world once per module**, not per test — `@pytest.fixture(scope="module")`
  on `generated` and `world`.

If it needs to go faster, `pytest-xdist -n auto` is the next lever; the tests are
independent and share no store.

---

## The flush fidelity test — why it exists

`test_flush_is_byte_identical_for_every_node_and_edge` in `test_search.py` is the most
important test in this directory. Read it before changing `tools.flush_embeddings`.

**Why.** Relate has no compaction. Deleting a property (`REMOVE m.emb`) frees no disk;
the file only grows. So "delete the vectors" is implemented as **our own Python rewrite**:
read every node and edge, write them into a fresh `.rl`, swap it in. That is a copy of
the user's entire graph, written by hand — the highest-risk code in the app.

The test dumps every node's labels and every property, and every edge's type, endpoints
and properties, before and after, and asserts the two sets are identical. It also
asserts every index definition survives.

**It has already caught two real bugs:**

1. The rebuild copied nodes and edges but **not indexes**, so BM25 search broke after a
   vector flush — a mode that has nothing to do with vectors.
2. Recreating only the indexes for labels that *hold nodes* lost `place_key` and
   friends on a store whose entity legs were empty.

**Compare index definitions, not names.** The live store's indexes carry auto-generated
names (`Message_key`) from an older `_SCHEMA`; a rebuild replays the current one and
names them `msg_key`. Same index, different label.

**If you add a property type or a relationship property to the writer, this test is what
stops the flush from silently dropping it.**

---

## Conventions

- **Assert properties, not counts, against generated worlds.** The generator's shares are
  dice over a population, so an exact entity count is flaky by construction. Assert a
  floor, a share within tolerance, or a structural invariant.
- **One-sided assertions for fuzz.** `BODY_FUZZY = 0.15` means "not zero and roughly
  there", never "exactly 15%".
- **Read the knob, never the literal.** `config.BODY_FUZZY`, not `0.15` — the knob moved
  from 0.07 to 0.15 in one pass and tests that hardcoded it would have lied.
- **A test that skips on every machine is not a test.** If a payload cannot be committed,
  generate it or delete the test.
