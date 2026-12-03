# Template + search design — agreed 2026-12-02

Planning notes for the template overhaul. Not an app guide. Fold into `SEARCH-MATRIX.md` §4/§7
and `SCHEMA.md` §2 when the work lands, then delete this file.

---

## 1. Uniform result shape — already true, keep it

Every mode returns **nodes first, then messages, capped**. Verified 2026-12-02:

| mode | shape |
|---|---|
| `search_fulltext("car")` | 4 node rows, then 1 message |
| `search_vector("car")` | 4 node rows, then 4 messages |

The ordering is assembled in `tools.py` (`node_hits + name_hits`, then `per_thread[:MSG_CAP]`).
**No new coding is needed for the shape** — a user who wants messages only scrolls past the
nodes. Do not add a mode switch for it.

`search_person` and `search_thread` are the same operation as a name search: all three are
`_node_matches` `CONTAINS` against a name property. That is why the vocabulary below does not
need a separate `message` search — messages are what is left after the nodes.

## 2. `_node_matches` precision — TO EVALUATE AND WIRE

**Suspected defect, measured:** `search_vector("car")` returns `Caroline Savage`,
`North Carolina` and `Cartier Santos` as node hits, because `_node_matches` does a raw
`toLower(x.display_name) CONTAINS toLower($q)`. "car" is a substring of all three.

So the top of every result list can be junk, in every mode — and that is the list a 4b reads
before choosing a template, which is a plausible contributor to the bad template picks.

**Not yet decided:** whether to require a **word boundary** (`(\b|^)car(\b|$)`, or a
token-split comparison in Python), or to keep substring matching and rank exact hits first.
Substring is deliberate for names — `Almeida` must match `Larry Almeida RN` — so the fix has
to keep fragment matching for *names* while stopping fragments matching *different words*.

Wire it, then re-run `tools/llm_template_bench --choose`, because it may move the template
numbers without touching a single description.

## 3. Slot vocabulary — settled

One word per meaning. Every slot is a **content noun**, which `query` was not.

| slot | value | matched by |
|---|---|---|
| `topic` | words describing a subject — `car servicing`, `money` | BM25 + vector (renamed from `query`) |
| `entity` | a named company, brand or place — `Coke`, `Deutsche Bank` | `CONTAINS` on `display_name` |
| `person` | the other party — `Jacqueline Pace` | `CONTAINS` on `display_name` |
| `thread` | one conversation | key or title |
| `message` | reserved for a future template | — |
| `platform` | `email`, `sms`, `telegram`, … | exact |
| `from` / `to` | date range | ISO-8601 string compare |
| `since` | a lower bound for a drift window | ISO-8601 |
| `utc` | reserved — prefer `since`/`from`/`to` where they fit | — |

**Why `entity` stays and `query` becomes `topic`.** `entity` survives because it names a real
taxonomy (`Place|Organization|Product`) that `find_entity`'s Cypher already matches; renaming
it to `name` would lose the "one of these three labels" meaning. `query` dies because it is a
*technical* noun that tells a model nothing about what to put in it, while `topic` sits in the
same family as `entity` and `person` — a rule a small model can generalise from.

**`topic` and `entity` are close, and must be distinguished in the instruction.** `entity`
fills a *name* (`CONTAINS`); `topic` fills *keywords* (search). Swapping them returns wrong
rows, not an error.

**`words` folds into `topic`** — one free-text slot, not two.

## 4. The instruction sentence — load-bearing

Goes in `run_cypher_template`'s docstring (large-context audience, not the 1,900-char prompt
budget), immediately before the id list:

> Slots: `topic` = words describing a subject. `entity` = a named company, brand or place.
> `person` = the other party. `thread` = one conversation. `platform` = email, sms, telegram…
> `from`/`to`/`since` = dates. Fill a slot with keywords or a name, never the whole question.

The last clause matters on its own evidence: a 4b otherwise pastes the user's question into a
`topic` slot and gets a worse search.

## 5. Id scheme — planned, not yet applied

Rules:

1. **Leading noun is the output** — what comes back, not how it is computed.
2. **`_h` suffix** marks the hybrid family (uses both indexes).
3. **Slot list after the id**, `name(slot)`, because that is what the parser reads.
4. Short description after the colon; do not echo the id in words.

| now | proposed |
|---|---|
| `hybrid_messages(query)` | `topic_messages_h(topic)` |
| `hybrid_entities(query)` | `topic_entities_h(topic)` |
| `hybrid_with_subject(query)` | `topic_with_subject_h(topic)` |
| `find_entity(entity)` | unchanged |
| `find_person(person)` | unchanged |

**Why not description-first** (the owner asked): it is possible — `call()` splits on `:` or
`(` and takes the head as the id — but it needs the parser changed to take the text *after*
the last `:` instead. Cheap, and a trailing id is easier for a small model to truncate. If
tested, test it as a separate variable, not mixed into the same run as the renames.

**Not yet decided:** which templates fold to reach 12–15. Obvious candidates are
`hybrid_messages` (one column short of `hybrid_with_subject`), `thread_entities` (overlaps
`person_entities`) and `entity_mentions` (overlaps `search_body`). Decide after the uniform
shape and `_node_matches` are in, because both change what "overlaps" means.

## 6. What the measurements say about descriptions

| attempt | change | result |
|---|---|---|
| baseline | — | 4/9 template, 5/9 tool |
| 1 | rewrote all four tool descriptions | 7/9 template, **8/9 tool** |
| 2 | rewrote the `hybrid_*` `about` blurbs | 2/7 |
| 3 | glossary in the system prompt + slot guidance in the docstring | 1/7 |

**Attempt 1 is the only win, and it was tool-level.** Every template-level attempt since made
the number worse. The conclusion the evidence supports: **description text is weak leverage on
which template a 4b picks; the id tokens are what it keys on** (`person_entities` won repeatedly
because the word "entities" appears). So the id renames in §5 are the untested lever, and §2
may be a bigger one — the model may be choosing badly because the node rows it is shown are
junk.

Do not spend more prose on this before trying §2 and §5.
