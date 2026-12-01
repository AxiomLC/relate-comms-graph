import { useEffect, useRef, useState } from "react";
import {
  BookOpen,
  ChevronDown,
  Loader2,
  Orbit,
  Palette,
  SlidersHorizontal,
  Sparkles,
  Upload,
} from "lucide-react";

import { api } from "../lib/api.js";

/**
 * The title bar. Every control is a button here — nothing lives in a settings page
 * (UI-Cytoscape.md §1).
 *
 * The offline badge is not decoration: it is the product claim, and it stays
 * visible at all times.
 */
export default function CommandBar({
  onSearch,
  searchMode,
  onSetSearchMode,
  chatOpen,
  onToggleChat,
  onOpenModal,
  storeOk,
  stats,
  platformsFiltered,
  activePlatforms,
  totalPlatforms,
  embedStatus,
  mcpConnected,
  searching = false,
}) {
  const [query, setQuery] = useState("");
  // **The template picker, Cypher mode only.** Cypher is the one mode where the user cannot
  // guess the syntax, and 20 pre-written queries already exist for the chat — showing them
  // here means a person and a model ask the graph the same questions, instead of the user
  // writing `MATCH` against a schema they have not read.
  const [templates, setTemplates] = useState(null);
  const [picking, setPicking] = useState(false);
  const [chosen, setChosen] = useState(null);
  const [slots, setSlots] = useState({});
  const pickerRef = useRef(null);

  useEffect(() => {
    if (searchMode !== "cypher" || templates) return;
    api.templates().then((r) => setTemplates(r.templates || [])).catch(() => setTemplates([]));
  }, [searchMode, templates]);

  // A click outside closes the picker — same rule as the boot log: a popover that traps the
  // user is worse than no popover.
  useEffect(() => {
    if (!picking) return undefined;
    const close = (event) => {
      if (pickerRef.current && !pickerRef.current.contains(event.target)) setPicking(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [picking]);

  const runTemplate = () => {
    if (!chosen) return;
    const missing = (chosen.slots || []).filter((s) => !String(slots[s] || "").trim());
    if (missing.length) return;
    // **The slots are the query.** A template runs through `run_query`, not through raw
    // Cypher, so the search that fires is the same one the chat would make.
    onSearch({ template: chosen.id, params: slots }, "run_query");
    setPicking(false);
  };

  const submit = () => {
    const text = query.trim();
    if (text && !searching) onSearch(text, searchMode);
  };

  // Vector search is only meaningful once the store has vectors. `missing > 0` is
  // the honest test: a half-embedded store still answers, just from fewer messages.
  const vectorNeedsEmbeds =
    searchMode === "vector" && embedStatus && embedStatus.missing > 0;

  const MODES = [
    {
      key: "fulltext",
      label: "search",
      hint: "BM25 full-text — ranked, word matching, plus correspondent names",
    },
    {
      key: "vector",
      label: "vector",
      hint: "Semantic — matches meaning, tolerates typos. Needs embeddings.",
    },
    {
      key: "cypher",
      label: "cypher",
      hint: "Raw read-only Cypher against the graph",
    },
  ];

  return (
    <header className="titlebar">
      <span
        className={`badge${mcpConnected ? " mcp" : ""}`}
        title={
          mcpConnected
            ? "An MCP client is reading this store right now"
            : storeOk
              ? "store loaded · nothing leaves this machine"
              : "no store yet"
        }
      >
        {/* Three states, three colours: no store (amber), MCP connected (yellow),
            otherwise green. MCP outranks the store state because it is the one thing
            the user needs to notice. */}
        <span
          className={`dot${mcpConnected ? " mcp" : storeOk ? "" : " warn"}`}
        />
        {mcpConnected ? "MCP being accessed" : "offline - safe"}
      </span>

      <input
        className="searchbox"
        type="search"
        placeholder={
          searching
            ? "searching…"
            : searchMode === "cypher"
              ? chosen
                ? `${chosen.id} — fill the fields`
                : "Pick a template, or type Cypher"
              : searchMode === "vector"
                ? "Describe what you are looking for…"
                : "Search messages…"
        }
        value={query}
        onChange={(event) => setQuery(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter") submit();
        }}
      />
      {/* **A spinner in the control that was used.** The only progress indicator was a
          chip over the canvas, far from the search box and invisible once the pane is
          open — so a slow vector query (a 2k-store embed scan) read as "nothing happened". */}
      {searching && (
        <span className="search-spinner" title="Searching…" aria-label="Searching">
          <Loader2 size={13} className="spin" />
        </span>
      )}
      {searchMode === "cypher" && (
        <div className="template-picker" ref={pickerRef}>
          <button
            className="ghost icon"
            title="Pick a pre-written query"
            onClick={() => setPicking((open) => !open)}
            disabled={disabled || busy}
          >
            <ChevronDown size={13} />
          </button>
          {picking && (
            <div className="template-menu" role="menu">
              {(templates || []).map((t) => (
                <button
                  key={t.id}
                  role="menuitem"
                  className={`template-item${chosen?.id === t.id ? " on" : ""}`}
                  title={t.about}
                  onClick={() => {
                    setChosen(t);
                    setSlots({});
                    // The id goes in the box so the user can see what will run.
                    setQuery(t.id);
                    setPicking(false);
                  }}
                >
                  <span className="template-id">{t.id}</span>
                  <span className="template-about">{t.about}</span>
                </button>
              ))}
            </div>
          )}
        </div>
      )}
      {chosen && (
        <div className="template-slots">
          {(chosen.slots || []).map((slot) => (
            <input
              key={slot}
              className="chat-control"
              placeholder={slot}
              value={slots[slot] || ""}
              onChange={(e) => setSlots((s) => ({ ...s, [slot]: e.target.value }))}
            />
          ))}
          <button className="ghost" onClick={runTemplate} disabled={disabled || busy}>
            Run
          </button>
        </div>
      )}

      {/* **The mode radios, always visible.** No button to reveal them: they are
          three words, and hiding three words behind a click bought nothing. */}
      <div className="mode-radios" role="radiogroup" aria-label="Search mode">
        {MODES.map((mode) => (
          <label
            key={mode.key}
            className={`mode-radio${mode.key === searchMode ? " on" : ""}`}
            title={mode.hint}
          >
            <input
              type="radio"
              name="search-mode"
              checked={mode.key === searchMode}
              onChange={() => onSetSearchMode(mode.key)}
            />
            {mode.label}
          </label>
        ))}
      </div>

      {vectorNeedsEmbeds && (
        <button
          className="warn-pill"
          onClick={() => onOpenModal("utilities")}
          title={
            `${embedStatus.missing.toLocaleString()} of ` +
            `${embedStatus.total.toLocaleString()} messages have no vector. ` +
            "Open Utilities to run Embed now."
          }
        >
          run embeds
        </button>
      )}

      <span className="spacer" />

      {stats && (
        <span className="badge" style={{ textTransform: "none", letterSpacing: 0 }}>
          {Number(stats.messages || 0).toLocaleString()} msgs ·{" "}
          {Number(stats.threads || 0).toLocaleString()} threads
        </span>
      )}

      <button
        className={chatOpen ? "active" : "ghost"}
        onClick={onToggleChat}
        title="Toggle the AI chat"
      >
        <Sparkles size={13} /> AI
      </button>
      <button className="ghost" onClick={() => onOpenModal("ingest")} title="Bring in an export">
        <Upload size={13} /> Ingest
      </button>


      <button
        className="ghost"
        onClick={() => onOpenModal("canvas")}
        title="What is drawn: sort, node count, node types, platform clusters"
      >
        <Palette size={13} /> Canvas
      </button>
      {/* Its own button, not a sub-page of Canvas: this panel is tuned while watching
          the graph, so it docks to the right instead of covering the canvas. */}
      <button
        className="ghost"
        onClick={() => onOpenModal("gravity")}
        title="Gravity — force simulation and label threshold, live"
      >
        <Orbit size={13} /> Gravity
      </button>
      {/* **KB sits after Gravity and before Utilities.** It is reference material — read
          once, then left alone — so it belongs beside the other "look at the app"
          controls rather than up with the actions (AI, Ingest). */}
      <button
        className="ghost"
        onClick={() => onOpenModal("kb")}
        title="Knowledge Base — what is stored, and how this app works"
      >
        <BookOpen size={13} /> KB
      </button>
      {/* Icon only, by request: the title bar is already dense, and this control
          is used far less often than the ones beside it. */}
      <button
        className={`ghost icon${platformsFiltered ? " active" : ""}`}
        onClick={() => onOpenModal("utilities")}
        title={
          platformsFiltered
            ? `Platforms filtered — ${activePlatforms} of ${totalPlatforms} on`
            : "Utilities — choose which platforms are shown"
        }
        aria-label="Utilities"
      >
        <SlidersHorizontal size={14} />
      </button>
    </header>
  );
}
