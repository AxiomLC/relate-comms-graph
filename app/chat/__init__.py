"""Local-only chat. Talks to Ollama on loopback; there is no cloud path.

Hard rules:

- **No outbound calls.** The only HTTP client target is `OLLAMA_HOST`
  (default 127.0.0.1:11434). If it is unreachable, the UI hides the chat box and
  everything else keeps working.
- **Same tools as MCP.** Binds `relate_comms.tools`, never re-implements a query.
- **Read-only, permanently.** Chat has never had a UI write toggle and never will:
  `_CHAT_TOOLS` in `app/routers/chat.py` is only READ tools. Writing from a
  conversational box is the one place a misread model turn costs data, so `ingest`
  is not available here — it lives on the Ingest modal and the MCP write key.
- Model default comes from `relate_comms.models.pick(task)`. Measured on this
  box: lfm2.5:8b (MoE, 21 tok/s) over qwen3.5:4b (8.5 tok/s), 8 samples only.

Not implemented. Target interface:

    POST /api/chat {message}
      -> {"reply", "tool_calls": [{name, args, result}]}

The tool call trace is shown in the UI on purpose: transparency is the pitch.
"""
