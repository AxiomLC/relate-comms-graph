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

1. **Template choice is NOT solved.** Tool-level choice is: `--choose` went 5/9 → 8/9 right
tool after rewriting the four descriptions, and that holds. **Template-level choice went
backwards under three further attempts** (7/9 → 2/7 → 1/7) — more description text made it
worse, because a 4b keys on id tokens. Untested levers, both in `SCRATCH-template-scheme.md`:
   - **`_node_matches` precision.** `search_vector("car")` returns `Caroline Savage` and
     `North Carolina`; the model chooses from that junk list. Evaluate and wire a word-boundary
     (or exact-first) rule that still allows `Almeida` to match `Larry Almeida RN`.
   - **Id renames:** `hybrid_*` → `topic_*_h` with the leading noun as the output type.
   Settled slot vocabulary: `topic`, `entity`, `person`, `thread`, `platform`, `from`/`to`/
   `since` (`query`→`topic`, `words`→`topic`, `entity` keeps its name).
2. **Fold the template list to 12–15**, once §1's two levers are in — both change what
   "overlaps" means. Candidates: `hybrid_messages`, `thread_entities`, `entity_mentions`.
3. **Raw-path `CYPHER_INSTRUCTION`** — ✅ wired and verified (four probe rounds, 8/8 at one
   attempt). This measures the *raw Cypher* path only; it says nothing about template choice.
4. **Combos 1, 5** and the count half of 4.
5. **Nothing is committed.**

---

## Testing `qwen3.5:4b` on template selection — the procedure

**The instrument is `tools/llm_template_bench.py --choose`.** It offers the model all four chat
tools (`kb`, `search_vector`, `search_fulltext`, `run_cypher_template`), no pin, and scores what
it picked against a hand label. Nothing about it reaches the app; it is a harness around
`relate_comms.tools` and a live Ollama.

### Before you run

- **Ollama must be up and the model pulled.** `curl -s http://127.0.0.1:11434/api/tags` returns
  the list; `qwen3.5:4b` should be in it. It is *not* the app — nothing needs restarting.
- **The store must hold data.** The labels name real people (`Jacqueline Pace`, `Milton`), so a
  truncated or empty store fails cases for the wrong reason.
- **Check embeds.** `--choose` does not need them, but any hand-run follow-up does:
  `python -c "from relate_comms import tools; print(tools.embed_status())"`.

### The runs

```bash
python -m tools.llm_template_bench --choose            # 12 cases, ~4 min
python -m tools.llm_template_bench --choose --wide     # 33 cases, ~15 min
python -m tools.llm_template_bench --choose --only hybrid_with_subject   # 4 cases, ~1.5 min
```

Use `--only` while iterating. The id you pass is matched against both the pinned `template` and
the expected one, so `--only hybrid_with_subject` selects its cases wherever they sit.

### Reading the output

Per case it prints a line **before** the call and one after: the prompt, elapsed ms, and what was
chosen. Then a summary:

```
  right tool      n/12      the tool the label says fits was called
  right template  n/12      for a template answer, the id matched the label
    template wanted   n/10  split out, so 'never picks a template' is visible
    no template fits  n/2   catches 'always picks a template'
```

**The two numbers move independently and mean different things.** `right tool` is the
tool-boundary question (template vs `search_vector` vs `kb`); `right template` is the in-enum
question. The only clean win so far was on the first: 5/9 → 8/9.

### Hangs and slowness — read this before concluding the bench is broken

**Nothing hangs. A run that looks stuck is the model answering instead of calling.** Measured
on this box 2026-12-02:

| what the model did | tokens | time |
|---|---|---|
| called a tool | ~54 | 8–22 s |
| answered in prose | ~835 | **100+ s** |

So **a slow case is a failed case**, and the average run time rises exactly when the model does
badly. If a run is far slower than 4 minutes, stop it and look at which prompt it is on — one
prose answer costs more than five tool calls.

**A real 20-minute run happened and was not a bug in the model.** Two causes, both fixed:
- the bench sent only `temperature: 0`, so the model had no `num_thread`/`num_predict` and
  unloaded between calls. It now sends `models.OPTIONS` and `models.KEEP_ALIVE`, like the app.
- 33 cases × ~37 s is 20 minutes. Hence `--wide` off by default.

**If it truly stops printing**, the call is stuck in `httpx.post(..., timeout=180)`. Ctrl-C and
re-run a single `--only`; a per-case print means you can always see the last prompt that started.

### What may need tweaking on the test after the upcoming edits

These are the places the `_node_matches` fix and the id renames can break the harness rather
than the app:

1. **`--only` takes ids, and the renames change them.** After `hybrid_*` → `topic_*_h`, an old
   `--only hybrid_messages` selects **nothing** and prints `no matching cases` with exit 2. The
   filter also matches `expect_template`, so update `CASES`/`WIDE_CASES` in the same commit or
   you will measure an empty set.
2. **`CASES` labels are hand-written and can be wrong.** This has happened twice: "every message
   mentioning Boberry" was labelled `search_fulltext` when `search_body` fits better, and the
   first wide run labelled a clean `entity_mentions` answer as a miss. **A label that disagrees
   with the id list is a benchmark error, not a model error** — read the enum before scoring.
3. **`_node_matches` precision may change the *node* results the model sees**, not just the
   bench. If nodes become stricter, prompts whose label assumed a node hit may return fewer
   rows — re-check `rows_with_handle`/relevance, not only the pick.
4. **The `kb` cases will always be slow if the model answers in prose.** They are the ones that
   should pick `kb`; a model that instead explains data privacy writes ~835 tokens. Keep them,
   but expect the run's clock to be dominated by them.
5. **Do not "fix" a bad score by adding description text.** Three attempts at that went
   7/9 → 2/7 → 1/7. Change a lever (ids, node precision), then measure.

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
7. **`SEARCH-MATRIX.md` section numbers have moved.** There is no §9 or §10 any more; the
   combinations table is §6 and the raw-Cypher brief is §7. Check the outline rather than
   trusting an old reference.

Suggested prompt: *"Read `HANDOVER.md` and `SCRATCH-template-scheme.md` §2. Wire the
`_node_matches` precision fix — keep fragment matching for names (`Almeida` in `Larry Almeida
RN`) — then re-run `python -m tools.llm_template_bench --choose` and compare `right tool` and
`right template` against 8/9 and 7/9."*
