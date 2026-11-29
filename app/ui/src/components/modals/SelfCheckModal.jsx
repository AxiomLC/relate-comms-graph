import { api } from "../../lib/api.js";
import Modal, { useFetch } from "./Modal.jsx";

/**
 * The self-check log, docked over the chat pane.
 *
 * **Why a modal and not a badge.** The boot log is gone in three seconds and the
 * console scrolls away. This is the durable record: every check, what it protects,
 * and the file to open if you doubt it. A green tick you cannot verify is a green tick
 * you take on faith.
 *
 * **It re-runs the checks on open.** Reading a file would show whatever the last boot
 * found, which is exactly the wrong answer when you opened this *because* something
 * changed. The suite is ~0.5 s once the app is imported.
 */
export default function SelfCheckModal({ onClose }) {
  const report = useFetch(() => api.selfcheck(), []);

  const checks = report.data?.checks || [];
  const critical = checks.filter((c) => !c.ok && c.severity === "critical");
  const warnings = checks.filter((c) => !c.ok && c.severity === "warn");

  return (
    <Modal title="Self-check" onClose={onClose} side left>
      {report.loading && <div className="empty">Running the checks…</div>}
      {report.error && <div className="error">{report.error}</div>}

      {report.data && (
        <>
          <div className={`selfcheck-verdict ${report.data.ok ? "good" : "bad"}`}>
            {report.data.ok
              ? `all clear · ${checks.length} checks · ${Math.round(report.data.ms)} ms`
              : `${critical.length} critical failure(s)`}
            {warnings.length > 0 && ` · ${warnings.length} warning(s)`}
          </div>

          {!report.data.ok && (
            <div className="error" style={{ marginBottom: 10 }}>
              The app should not be running. Close it and fix the failures below, or start
              it deliberately with <code>python -m app --allow-unsafe</code>.
            </div>
          )}

          {checks.map((check) => (
            <div
              key={check.id}
              className={`selfcheck-row ${check.ok ? "good" : check.severity === "critical" ? "bad" : "warn"}`}
            >
              <div className="selfcheck-head">
                <span className="selfcheck-mark">
                  {check.ok ? "✓" : check.severity === "critical" ? "✕" : "!"}
                </span>
                <span className="selfcheck-title">{check.title}</span>
                <span className="selfcheck-ms">{check.ms.toFixed(0)} ms</span>
              </div>
              <div className="selfcheck-detail">{check.detail}</div>
              {check.why && <div className="selfcheck-why">{check.why}</div>}
              {check.source && (
                <div className="selfcheck-source">
                  check: <code>{check.source}</code>
                </div>
              )}
            </div>
          ))}

          <div className="empty" style={{ paddingTop: 10 }}>
            Run it yourself: <code>python scripts/selfcheck.py</code> — the same checks, in
            the console, with a non-zero exit on a critical failure.
          </div>
        </>
      )}
    </Modal>
  );
}
