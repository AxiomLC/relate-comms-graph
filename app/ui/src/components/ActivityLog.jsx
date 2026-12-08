import { useCallback, useEffect, useRef, useState } from "react";

/**
 * One activity feed for every surface that touches the store.
 *
 * **Why one feed and not three.** The search bar, the AI chat and (when built) MCP all
 * call the same `tools.REGISTRY`. A user watching the canvas wants one answer to "what
 * is touching my messages right now", not three panels that each tell a third of it.
 *
 * The feed is **in memory only** — it is a viewport trace, not a log file. A reload
 * clears it, which is correct: it describes what just happened, not what happened last
 * week.
 *
 * Entries are capped at `MAX` so a long chat session cannot grow the DOM without bound.
 */
const MAX = 20;

/**
 * The order the timing slots are written in, always the same.
 *
 * **Fixed order, only the ones that fired.** A `bm25`-only row says `bm25`; a hybrid row
 * says `embed · cypher`. Keeping the order constant means a reader scans the same position
 * every time even though the set varies — which is what lets the block sit at the row's
 * right edge with no column headers.
 *
 * `embed` first because it is the only one that is not Relate: it goes out to Ollama and
 * comes back before any graph work starts. Reading left to right is reading the pipeline.
 */
const SLOT_ORDER = ["embed", "vector", "bm25", "cypher", "graph", "open"];

/**
 * A duration with the unit that keeps it to three significant figures.
 *
 * **`ms` under a second, `s` above it.** `3458` is four digits of precision nobody
 * reads at a glance and the one number a reader cares about ("three and a half seconds") is
 * buried in it. Under 1000 stays in ms because 89ms and 0.089s are not the same claim —
 * the first is exact, the second implies false precision on a timer this coarse.
 */
function duration(ms) {
  if (ms >= 1000) return `${(ms / 1000).toFixed(2)}s`;
  if (ms >= 100) return `${Math.round(ms)}ms`;
  return `${ms.toFixed(1)}ms`;
}

/** One row of `|89ms embed|1.21s open|22ms cypher`. Nothing when there is no timing. */
function Timings({ timings }) {
  if (!timings) return null;
  const slots = SLOT_ORDER.filter((slot) => timings[slot] != null);
  if (!slots.length) return null;
  return (
    <span className="activity-timings">
      <span className="divider">|</span>
      {slots.map((slot) => (
        <span key={slot} className="slot">
          <span className="value">{duration(timings[slot])}</span>{" "}
          <span className="label">{slot}</span>
        </span>
      ))}
    </span>
  );
}

/**
 * The row's left-hand tag.
 *
 * **`CHAT tool` is a different thing from `CHAT`** and the feed must not blur them: a
 * `CHAT tool` row is one function that ran against the store, a `CHAT` row is the model
 * writing words. They carry different numbers and different trust, so they carry different
 * labels — derived here rather than stored, because `source` is still `chat` for both and
 * a second field would have to be set at every call site.
 */
function sourceLabel(entry) {
  if (entry.source === "chat" && entry.tool) return "chat tool";
  return entry.source;
}

export function useActivity() {
  const [entries, setEntries] = useState([]);
  const idRef = useRef(0);

  const push = useCallback((entry) => {
    idRef.current += 1;
    const next = {
      id: idRef.current,
      at: new Date(),
      ...entry,
    };
    // Newest at the top: prepend, then drop the overflow past MAX. Oldest-first made a
    // fresh row appear at the bottom, out of reach of the eye once the box was near full.
    setEntries((prev) => [next, ...prev.slice(0, MAX - 1)]);
    return next.id;
  }, []);

  const clear = useCallback(() => setEntries([]), []);

  return { entries, push, clear };
}

/**
 * The viewport trace, bottom-left over the canvas.
 *
 * Deliberately quiet: it is ambient, not a notification. A row appears, ages out of
 * view, and never asks for attention. The one thing it must never do is lie about
 * which surface made a call — hence the `source` tag on every row.
 */
export function ActivityLog({ entries, onClear }) {
  const [open, setOpen] = useState(true);

  if (!entries.length) return null;

  return (
    <div className={`activity${open ? " open" : ""}`}>
      <button
        className="activity-head"
        onClick={() => setOpen((value) => !value)}
        title={open ? "Collapse the activity trace" : "Show the activity trace"}
      >
        <span className="activity-dot" />
        activity
        <span className="activity-count">{entries.length}</span>
        <span className="activity-arrow">{open ? "▾" : "▸"}</span>
      </button>

      {open && (
        <>
          <div className="activity-rows">
            {entries.map((entry) => (
              <div key={entry.id} className={`activity-row ${entry.status || ""}`}>
                {/* **HH:MM, the app's own clock.** `entry.at` is set by `useActivity` at
                    push time; rendering here rather than at push means a row keeps one
                    clock and survives the ISO-vs-local question at exactly one place.
                    The store keys on UTC but this overlay is a glance, so local time is
                    the honest label for "when did that just happen". */}
                <span className="activity-time">
                  {entry.at instanceof Date
                    ? entry.at.toLocaleTimeString([], {
                        hour: "2-digit", minute: "2-digit", hour12: false,
                      })
                    : ""}
                </span>
                <span className={`activity-src ${entry.source}${entry.tool ? " tool" : ""}`}>
                  {sourceLabel(entry)}
                </span>
                <span className="activity-text">{entry.text}</span>
                {/* **The one legacy `ms`, for rows with no breakdown.** An ingest phase or
                    a UI button has a single wall time and nothing to split, so it keeps
                    the slot it always had. A row that has `timings` uses those instead —
                    showing both would double-count the same milliseconds.

                    **A plain `chat` row shows neither.** It is the model writing a reply,
                    and the same number already sits under its bubble in the chat panel;
                    repeating it here put two clocks on one action. A `chat tool` row keeps
                    its time, because that is the tool's own duration and exists nowhere
                    else. */}
                {entry.source === "chat" && !entry.tool ? null : entry.timings ? (
                  <Timings timings={entry.timings} />
                ) : entry.ms != null ? (
                  <span className="activity-ms">{duration(entry.ms)}</span>
                ) : null}
              </div>
            ))}
          </div>
          <button className="activity-clear" onClick={onClear}>
            clear
          </button>
        </>
      )}
    </div>
  );
}
