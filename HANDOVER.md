# HANDOVER.md

**What is next.** Not an app guide — that is `README.md`, `SETUP.md`, `TECHREADME.md`, `SCHEMA.md`.
This file holds the status, what is intended, and what to pick up.

---

## Where we are — 2026-12-02, end of session

**813 passed, 12 skipped, 0 failed** (`python -m pytest -m ""`), on **relate-db 1.5.0**.

The app runs on 1.5.0 with message embeds, node embeds, hybrid templates, fuzzy names and a
raw-Cypher brief for agents. **20 templates**, of which 5 use an index.

| # | owner's goal | state |
|---|---|---|
| 1 | Run fully on Relate 1.5 | ✅ installed and green |
| 2 | Template tool a dumb model cannot misuse | ✅ flat args, fuzzy + nickname names, refusals |
| 3 | Templates that showcase multi-search | ✅ 5 hybrid/hop templates |
| 4 | Node embeds on entity/thread/correspondent | ✅ 680 nodes, wired to the Utilities button |
| 5 | Demo raw `run_cypher` multi-search | ✅ `python -m tools.hybrid_demo` |

---

## Intended — what this app is for

**Showcase Relate at a hackathon.** One in-process store, two indexes, graph edges, one
statement. `SEARCH-MATRIX.md` §9 is the spec: eight combinations of B/V/H/A that no other stack
does in one query. Every template should be an instance of one of them.

| # | combination | template | state |
|---|---|---|---|
| 1 | V+H | — | to build |
| 2 | B+H | `hybrid_with_subject` | ✅ |
| 3 | B+V+H | `hybrid_with_subject` | ✅ |
| 4 | V+A | `hybrid_entities` | partial — ranks, does not count |
| 5 | V+H+A | — | to build |
| 6 | **B+V+H+A** | **`drifted_contacts`** | ✅ **built and tested 2026-12-02** |
| 7 | V+H silence | `drifted_contacts` | ✅ (silence *is* the second window) |
| 8 | V × labels | `hybrid_entities` | ✅ |

### Combo 6 is the demo — tested

*"Who did I used to talk to about money, and now don't?"*

```
drifted_contacts(query="money", since="2026-06-01")
-> Jacqueline Pace (436): older=15, recent=0, last=2026-05-17
```

Words and meaning fused → hop to the person → two time-window counts. Nothing in the text says
"drifted apart", there is no edge for it, and no `count()` finds it.

---

## Tried, not good

- **`count()` templates.** Six deleted (`messages_in_range`, `top_entities`, `platform_counts`,
  `entity_across_platforms`, `cross_platform_entities`, `threads_by_person_count`) — they were `count()` and `ORDER BY`, no index, and they diluted the pitch.
- **Entity profiles at ≥3 mentions.** My invention; it embedded 42 of 225 and made node search miss four in five. Removed — every node embeds.
- **Vector "similar contacts".** Top three separated by 0.002 — a coin flip with a number on it.
- **"Bought but never named".** Three identical rows at 0.734; that question needs `:MENTIONS`, not a vector.
- **Nested `params` tool arguments.** A 4B cannot emit `{"template":…, "params":{…}}`; every slot is now a sibling argument.
- **Fuzzy `MinimumDistance` at distance 2.** Mis-resolves short surnames (`Rose` → `Rosa`); distance 1 only.
- **`COMBINE … USING WRRF`.** Preview flag only on 1.5.0.
- **`WHERE` inside a vector `SEARCH`.** Needs `WITH [prop]` on the index; ours have none.
- **`row_number()`.** Does not exist; number lists with `collect` + `UNWIND range`.

---

## Open

1. **UI chat re-test** on `qwen3.5:4b` — the chat is the least proven part.
2. **Raw-path `CYPHER_INSTRUCTION`** — the brief exists in `SEARCH-MATRIX.md` §10; it is not yet
   in the prompt or the MCP tool description.
3. **Combos 1, 5** and the count half of 4.
4. **Nothing is committed.**

---

## Pick-up notes

1. **`SEARCH-MATRIX.md` §4 is the human list of the 20 templates, and it is hand-maintained.**
   The source of truth is `TEMPLATES` in `relate_comms/templates.py`; a test pins the *count* but
   **nothing checks the prose**. After adding or renaming a template, verify §4 by diffing the two:
   `python -c "from relate_comms import templates as t; print([x['id'] for x in t.TEMPLATES])"`.
2. **Two silent-wrong-answer traps are live and pinned by tests.** `}}` outside an f-string is one
   brace; `FOR (n:A|B|C)` in index DDL is accepted and indexes nothing.
3. **A name slot binds lower-cased** — templates compare `toLower(display_name) CONTAINS`.
4. **A nickname must match a whole word.** `meg` is a substring of `Megan Owen`; substring matching
   resolved `Margaret` to the wrong person.
5. **`embed_profiles()` runs on the Utilities button** and covers five labels; re-running it only
   touches `emb_profile IS NULL`.
6. **`python -m tools.hybrid_demo`** defaults to `car service` because it has zero leg overlap.

Suggested prompt: *"Read `HANDOVER.md` and `SEARCH-MATRIX.md` §9. Combo 6 (`drifted_contacts`) is
built. Continue with the UI chat re-test, then the raw-path `CYPHER_INSTRUCTION` brief from §10."*
