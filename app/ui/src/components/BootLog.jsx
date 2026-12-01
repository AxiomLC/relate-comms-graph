import { useEffect, useRef, useState } from "react";

import { api } from "../lib/api.js";

/**
 * The boot log — the first thing the page shows, before the app fades in behind it.
 *
 * **Why it lives on the page and not in the console.** The console window scrolls away
 * and is gone by the time you look; the page is where you already are. So the checks
 * tick down here, in the same place you are about to use, and the result stays
 * reachable afterwards from the badge.
 *
 * **It does not delay the app.** The canvas, the graph and the store all load in
 * parallel — this is an overlay, not a gate. The only thing it waits for is its own
 * request, which is ~0.5 s once the server is up.
 *
 * **A critical failure is orange and stays.** It does not fade out on a timer, because
 * a warning that disappears is a warning nobody read. The user dismisses it.
 */

const LINE_DELAY = 90; // ms between lines — fast enough to feel live, slow enough to read
// **The log lingers after the last line.** A pass used to fade 550 ms after the final
// check, which is not long enough to read nine lines you have just watched appear.
// Four seconds is the point where you can actually scan it, and it is still short
// enough not to feel like a splash screen.
const LINGER_MS = 4000;

export default function BootLog({ onDone, onViewLog }) {
  const [report, setReport] = useState(null);
  const [error, setError] = useState(null);
  const [shown, setShown] = useState(0);
  const [leaving, setLeaving] = useState(false);
  const timer = useRef(null);

  // One request. The server runs the checks itself, so there is no file to poll and no
  // chance of showing a stale answer from a previous boot.
  useEffect(() => {
    let cancelled = false;
    api
      .selfcheck()
      .then((result) => {
        if (!cancelled) setReport(result);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  // Reveal one line at a time. The checks already finished; this is presentation, so a
  // 9-check run reads as a sequence rather than a wall that appeared at once.
  useEffect(() => {
    if (!report) return undefined;
    if (shown >= report.checks.length) {
      // A passing run lingers, then fades. A failing one waits to be dismissed.
      if (report.ok) {
        timer.current = setTimeout(() => setLeaving(true), LINGER_MS);
      }
      return undefined;
    }
    timer.current = setTimeout(() => setShown((n) => n + 1), LINE_DELAY);
    return () => clearTimeout(timer.current);
  }, [report, shown]);

  // Fade, then unmount. `onDone` is what lets App stop rendering the overlay.
  useEffect(() => {
    if (!leaving) return undefined;
    timer.current = setTimeout(onDone, 420);
    return () => clearTimeout(timer.current);
  }, [leaving, onDone]);

  const failed = report && !report.ok;
  const warnings = report ? report.checks.filter((c) => !c.ok && c.severity === "warn") : [];

  // **Clicking outside dismisses it, at any point.** The overlay is a build check, not a
  // dialog: a user who wants to get on with their day must not wait for eleven lines to
  // tick down, and the log stays reachable from the badge afterwards. Only a *critical*
  // failure blocks, because that one says the data may be exposed.
  const backdropDismissable = !failed;

  return (
    <div
      className={`bootlog${leaving ? " leaving" : ""}${failed ? " failed" : ""}`}
      onClick={(event) => {
        // `currentTarget`, not `target`: a click on an inner line must not dismiss it.
        if (event.target === event.currentTarget && backdropDismissable) setLeaving(true);
      }}
    >
      <div className="bootlog-inner">
        <div className="bootlog-head">
          <span className="bootlog-title">relate-comms</span>
          <span className="bootlog-sub">checking this machine stays private</span>
        </div>

        {error && (
          <div className="bootlog-line bad">
            <span className="bootlog-mark">!</span>
            <span className="bootlog-text">could not reach the server: {error}</span>
          </div>
        )}

        {report &&
          report.checks.slice(0, shown).map((check) => (
            <div
              key={check.id}
              className={`bootlog-line ${check.ok ? "good" : check.severity === "critical" ? "bad" : "warn"}`}
            >
              <span className="bootlog-mark">{check.ok ? "✓" : check.severity === "critical" ? "✕" : "!"}</span>
              <span className="bootlog-text">
                {check.title}
                <span className="bootlog-detail">{check.detail}</span>
              </span>
            </div>
          ))}

        {report && shown >= report.checks.length && (
          <div className="bootlog-foot">
            {report.ok ? (
              <span className="bootlog-verdict good">
                all clear · {report.checks.length} checks · {Math.round(report.ms)} ms
                {warnings.length > 0 && ` · ${warnings.length} warning${warnings.length === 1 ? "" : "s"}`}
              </span>
            ) : (
              <span className="bootlog-verdict bad">
                {report.checks.filter((c) => !c.ok && c.severity === "critical").length} critical
                failure(s) — your messages may be exposed
              </span>
            )}
            {/* **The log stays reachable.** The overlay is gone in three seconds; this
                button is how you get back to it, and it is the only place the file
                paths live. */}
            <button
              className="bootlog-dismiss"
              onClick={() => {
                onViewLog?.();
                setLeaving(true);
              }}
            >
              view log
            </button>
            {!report.ok && (
              <button className="bootlog-dismiss danger" onClick={() => setLeaving(true)}>
                continue anyway
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
