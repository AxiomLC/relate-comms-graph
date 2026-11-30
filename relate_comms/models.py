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
MODELS = (
    # 1 — default chat model. Dense-answer MoE; always calls tools but is slow on a
    #     CPU-only box because it emits a thinking chain before every tool decision.
    "lfm2.5:8b",
    # 2 — 5.2 GB, native tool calling, and the smallest general model that writes usable
    #     Cypher. Measured 2026-11-30: the alternative below it (`qwen3:1.7b`) printed a
    #     tool call instead of making one, and `qwen3.5:4b` is not 8B. Below 8B the
    #     general-purpose models do not reliably do tool calling *and* Cypher.
    "qwen3:8b",
    # 3 — fallback for long-form tasks where consistency beats speed.
    "qwen3.5:4b",
)

# **Which models may write Cypher.** `run_cypher` is the one pin whose arguments are a
# program, and a model that cannot write one fails in a way that looks like empty data:
# `MATCH (p:Product {name: 'Zoom'})` returns zero rows and no error. Measured on this
# box: lfm2.5:8b produced four differently-wrong queries in four turns (a non-existent
# label, a property that does not exist, unparseable syntax, then giving up);
# qwen3:1.7b printed the call as JSON. 8B is the floor for a general model. The UI greys
# the pin out below it rather than letting the user find out from a wrong answer.
CYPHER_MODELS = ("lfm2.5:8b", "qwen3:8b")

# `-auto-` never needs this list: with no pin the model picks from the whole toolset and
# the schema-correcting prompt applies. The floor is about *pinning* Cypher.

# **Which models may name the one node to open.** The chat returns a `shown` node only
# when the model asked for it with a `SHOW:<key>` line, and only when it was told to. Both
# halves matter: a small model that invents a key is caught by verification, but a small
# model that emits `SHOW:` by chance should not be obeyed at all, so it is never told.
#
# The marker is a reply convention, not a tool: the model already has the keys in the tool
# result, so there is nothing to fetch and nothing to add to the four-tool dropdown.
SHOW_NODE_MODELS = ("qwen3:8b",)


def can_show_node(model: str | None) -> bool:
    """May this model be told about the `SHOW:<key>` marker? Unknown models are trusted.

    Same asymmetry as `cypher_capable`: a dev running a stronger local model should get
    the feature without editing a list, and the verification in `_shown_node` is what
    makes that safe.
    """
    return model is None or model not in MODELS or model in SHOW_NODE_MODELS

def cypher_capable(model: str | None) -> bool:
    """May this model be handed the Cypher pin? Unknown models are trusted.

    Trusting an unknown name is deliberate: a dev who has pulled a local
    `text-to-cypher-Gemma` should not be blocked by a list they were never in. The
    list exists to *warn*, not to gate, and the server never refuses the call — this
    only drives the UI's greyed option and its tooltip.
    """
    return model is None or model not in MODELS or model in CYPHER_MODELS

EMBED_MODEL = "embeddinggemma"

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

    `explicit` wins (the UI dropdown). Default is index 0 of `MODELS`. The two
    long-form tasks prefer the dense model (index 2) because a wrong structured
    answer is expensive and they value consistency over speed.
    """
    if explicit:
        return explicit
    if task in {"thread_summary", "semantic_pii"}:
        return MODELS[2]
    return MODELS[0]
