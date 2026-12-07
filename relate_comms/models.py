"""Which Ollama model this project uses, and when.

One place to change the default. Every call site goes through here so a model swap is
a one-line edit, not a grep.

Measured on this box (Lenovo17, i5-12500H, CPU only, 8 sample messages, 2026-11-14):

    model          json    median wall clock   decode
    qwen3.5:4b     8/8     4.12 s              8.5 tok/s
    lfm2.5:8b      8/8     1.99 s              21.3 tok/s

lfm2.5:8b is an 8B MoE with ~1B active per token. On a CPU that is the whole point:
you read one eighth of the weights per token, and decode is bandwidth-bound.

CAVEAT: 8 easy messages is not a benchmark. Both scored perfectly, but the samples were
unambiguous. Re-run tools/compare_models.py against ~50 real redacted messages before
trusting the default on hard input.
"""
from __future__ import annotations

# **Models the chat may use.** Numbered rather than `default`/`fallback` because the
# UI offers them in a dropdown: 1 is the chat default, 2 and 3 are alternates a user
# can pick for a turn. The tuple is the single source for both `pick()` and the
# `/api/chat` health->models list, so a model swap is one line here.
#
# ⚠️ **These are the models this one CPU-only box happened to have, not a
# recommendation.** Measured 2026-12-01: only `qwen3.5:4b` completed a turn reasonably.
# A stronger model — local or hosted — will do better at tool calling and constrained
# selection, and a fork should measure its own hardware before trusting this order.
MODELS = (
    # 1 — **the default, and the one that works here.** Dense, tool-calling, and small
    #     enough to answer inside a CPU-only box's patience. Measured 2026-12-01: the only
    #     model of the three that completed a chat turn reasonably.
    "qwen3.5:4b",
    # 2 — 5.2 GB, native tool calling, and the strongest available locally on paper. In
    #     practice it stalled on a template pin (21 tokens, `done_reason: stop`, no call)
    #     while the 4B answered the same prompt correctly. A bigger count is not a
    #     better router. Kept as the second choice for a machine with more headroom.
    "qwen3:8b",
    # 3 — a reasoning-only MoE with no switch to turn the chain off. Measured 2026-12-01:
    #     it reasons for ~60 s, calls the tool correctly, then is cut off mid-thought and
    #     returns an empty reply. Kept because a user may want to watch it try.
    "lfm2.5:8b",
)

# **Which models are shown the raw-Cypher tool under `-auto-`.**
#
# ⚠️ **THIS IS A CAUTION CALIBRATED ON ONE LOCAL MACHINE, NOT A DESIGN LIMIT.**
#
# A model that cannot write Cypher fails in a way that looks like empty data:
# `MATCH (p:Product {name: 'Zoom'})` returns zero rows and raises nothing — the
# property is `display_name` — so "nothing found" is reported over data that exists.
# Measured here (Lenovo17, i5-12500H, CPU only, 2026-11-30): `lfm2.5:8b` produced four
# differently-wrong queries in four turns (a non-existent label, a non-existent property,
# unparseable syntax, then giving up); `qwen3:1.7b` printed the call as JSON rather than
# making one. 8B is the floor *for these models on this box*.
#
# **A new dev should re-measure on their own hardware and edit this tuple by their own
# results** — a 4B may be fine on a box with a GPU, and a model added here that cannot do
# it will not fail loudly, it will answer confidently from zero rows. That is the whole
# reason the list exists; nothing else depends on it, and it never blocks a call.
#
# What it actually gates: whether `run_cypher` appears in the `-auto-` tool list at all
# (`app/routers/chat.py`). It does **not** gate the pin, because the pin no longer exists:
# the UI offers `run_cypher_template` (templates) only. `run_cypher` stays available to devs through
# MCP and through `-auto-` for a capable or unknown model.
CYPHER_MODELS = ("lfm2.5:8b", "qwen3:8b")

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

    ⚠️ **A local caution, not a design limit — see the note on `CYPHER_MODELS`.** The
    server never refuses a call on this; it decides only whether `run_cypher` is put in
    front of the model at all, so a weak model cannot invent labels it will never be
    corrected on.

    **An unknown model is trusted.** A dev who has pulled their own text-to-cypher model
    should get the tool without editing a list they were never in; re-measure and add it
    to `CYPHER_MODELS` if it later proves it needs the reminder.
    """
    return model is None or model not in MODELS or model in CYPHER_MODELS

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
