"""Which Ollama model this project uses, and when.

**Everything model-specific in this app is in this file and nowhere else.** A fork replaces
`MODELS` with its own tags and is done — that tuple drives the chat dropdown, the default, and
the health response. No UI control is greyed out by model choice.

`RAW_CYPHER_MODELS` is the separate raw-Cypher opt-in (see the note beside it). It is empty here
because the models installed on this machine are small and mangle Cypher; a fork adds its own
once measured.

**The three entries in `MODELS` are not a recommendation.** They are what one CPU-only machine
happened to have. Pick your own with `tools/probe_chat.py`, which checks the two things that
actually matter: does the model call tools at all, and does it finish before its token budget
runs out.
"""
from __future__ import annotations

# **Models the chat may use.** Numbered rather than `default`/`fallback` because the
# UI offers them in a dropdown: 1 is the chat default, 2 and 3 are alternates a user
# can pick for a turn. The tuple is the single source for both `pick()` and the
# `/api/chat` health->models list, so a model swap is one line here.
#
# ⚠️ **These three are what one CPU-only machine happened to have installed.** They are not
# a recommendation and the app is not tuned to them. **Replace this tuple with your own
# models**; a fork on better hardware should. Nothing else in the app needs editing — the
# dropdown, `pick()` and the health response all read this tuple.
MODELS = (
    "qwen3.5:4b",
    "qwen3:8b",
    "lfm2.5:8b",
)

# **Which models are offered the raw-Cypher tool under `-auto-`.**
#
# **Empty on this machine, and that is the expected state.** Every model installed here is
# a small one, and a small model writing Cypher fails *silently*: `MATCH (p:Product {name:
# 'Zoom'})` returns zero rows and raises nothing (the property is `display_name`), so "nothing
# found" is reported over data that exists. That is why `run_cypher` is withheld from `-auto-`
# here and why the templates exist.
#
# **A fork SHOULD add its own models to this tuple.** A stronger local model — or any model
# that has proved it writes this schema correctly — goes here and gets `run_cypher` under
# `-auto-`. This is a one-line change; there is nothing else to edit, and no UI change: no pin
# is ever greyed out. Measure before adding (a wrong query looks like an empty store, not an
# error), but measure on YOUR hardware — model size is not the rule.
#
# What it gates: whether `run_cypher` appears in the `-auto-` tool list at all
# (`app/routers/chat.py`). It never gates the pin — `run_cypher` is not pinnable, because a pin
# would freeze a model onto its weakest tool. `run_cypher_template` is always available.
RAW_CYPHER_MODELS: tuple[str, ...] = ()

# **Every model is allowed to name the node to open.** There is no list here any more:
# measured 2026-11-30, `qwen3.5:4b` copied `messenger:9000004` out of a tool result
# correctly and simply was never told it could — the restriction was cost with no gain.
# The safety does not come from the list, it comes from verification: `_shown_node` only
# opens a key that appears in this turn's own tool results, so a hallucinated key can
# never reach the Viewer whatever model emitted it.
#
# The marker is a reply convention, not a tool: the model already holds the keys, so a
# `show_node` tool would fetch nothing and add a fifth entry to a four-item dropdown.


def cypher_capable(model: str | None) -> bool:
    """May this model be offered the raw-Cypher tool under `-auto-`?

    ⚠️ **A local caution, not a design limit — see the note on `RAW_CYPHER_MODELS`.** The
    server never refuses a call on this; it decides only whether `run_cypher` is put in
    front of the model at all, so a weak model cannot invent labels it will never be
    corrected on.

    **An unknown model is trusted.** A dev who has pulled their own text-to-cypher model
    should get the tool without editing a list they were never in; re-measure and add it
    to `RAW_CYPHER_MODELS` if it later proves it needs the reminder.
    """
    return model is None or model not in MODELS or model in RAW_CYPHER_MODELS

# The embedding model. **`nomic-embed-text` since 2026-12-07** — 768d, a drop-in for the
# index dimension. Swapped from `embeddinggemma` because the latter could not separate real
# topics from noise on this corpus (real/noise top-1 bands overlapped fully even after task
# prefixes — `more_docs/EmbedQueryResearch.md` §0/§7, `tools/embed_bands.py`). nomic v1.5 uses its own task
# prefixes (`search_document:` / `search_query:`), applied in `tools._doc_text`/`_query_text`.
# The index dimensions (`tools.EMBED_DIMENSIONS`) stay 768, so switching needs only a re-embed.
EMBED_MODEL = "nomic-embed-text"

# Ask for no reasoning. Honoured by qwen3.5:4b; a NO-OP on lfm2.5:8b, which is a
# reasoning-only model with no switch (Liquid AI: "Can switch off: No"). Kept because
# it is the only legal value there and it is load-bearing on the fallback model.
#
# The old "368 tokens / 39.1 s -> 10 tokens / 1.4 s" note was measured on a model
# that honours the flag. It does NOT describe lfm2.5:8b.
THINK = False

# Speed knobs, CPU-only box. Every one of these was chosen from measurement or from
# the engine's own defaults, not taste:
#
#   num_ctx      8192  prefill is the CPU bottleneck; unused context still costs.
#   num_predict  2048  MUST be set. The default (-1) lets reasoning tokens eat the
#                      whole budget, and the model is then cut off mid-thought with
#                      an EMPTY answer. That is the empty-reply bug.
#   num_thread      4  the i5-12500H is 4 P-cores + 8 E-cores. llama.cpp scales
#                      poorly onto E-cores and oversubscribing often LOSES tok/s.
#                      Raise to 6/8 only if a local benchmark says so.
OPTIONS = {
    "temperature": 0,
    "num_ctx": 8192,
    "num_predict": 2048,
    "num_thread": 4,
}

# **How long the model stays in RAM after the last request.** `-1` keeps it loaded
# forever; `"5m"` evicts it after five idle minutes and frees the ~5 GB it holds.
#
# Until 2026-11-30 this was `-1` "because a cold load is pure latency", and it was wrong
# for a desktop app: a 5 GB process sitting idle after one question. **This value is sent
# on every request and overrides `OLLAMA_KEEP_ALIVE`**, so the env var alone could not fix
# it — the machine had `5m` intended in `tools/set_ollama_env.ps1` while Ollama reported
# `-1`, because this module kept asking for `-1`.
#
# The trade is one cold load (~5-10 s on this CPU-only box) on the first question after a
# pause, against 5 GB returned to the OS. For an occasional-question desktop app the
# second is worth more.
KEEP_ALIVE = "5m"

# **The embedder's own keep-alive, and it is deliberately longer than the chat model's.**
# They are different costs: the chat model holds ~5 GB and deserves eviction, the embedder
# holds ~140 MB and does not. Sent on every `/api/embed` request, on the same rule as
# `KEEP_ALIVE` — the request wins, so the env var cannot fix a cold start this file asks
# for.
#
# Measured 2026-12-08: `search_vector` logged **87,000 ms** in the Activity feed, and the
# time was a cold load of `nomic-embed-text`, not a Relate query. Without this the model is
# evicted after every idle pause and the next semantic search pays the load again.
EMBED_KEEP_ALIVE = "20m"


def pick(task: str, explicit: str | None = None) -> str:
    """Choose a model for a task.

    `explicit` wins (the UI dropdown). Default is index 0 of `MODELS`, which is
    `qwen3.5:4b` — the only model that completes a turn on this box. The two long-form
    tasks prefer the dense model (index 2) because a wrong structured answer is expensive
    and they value consistency over speed.
    """
    if explicit:
        return explicit
    if task in {"thread_summary", "semantic_pii"}:
        return MODELS[2]
    return MODELS[0]
