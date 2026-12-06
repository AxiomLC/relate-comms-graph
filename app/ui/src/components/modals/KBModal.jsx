import { api } from "../../lib/api.js";
import { formatBytes, formatCount } from "../../lib/format.js";
import Modal, { useFetch } from "./Modal.jsx";

/**
 * The Knowledge Base — what is in the store, and how this app works.
 *
 * Two halves, one modal, because they answer the same question from different sides:
 *
 *   top     the store's own numbers — counts, withheld aliases, platforms, types
 *   bottom  the app spec — every topic the chat's `kb` tool can read, in full
 *
 * **The evidence half is the hackathon entry.** "We withheld 98 phone numbers" is the
 * claim, and it has to be visible without opening a settings page.
 *
 * **The spec half is the same text the AI answers from.** It is collapsed by default:
 * 14 open sections is a wall of text, and the user came here for one of them. The
 * version stamp is on screen so a user can tell when the AI is working from a stale
 * copy — it is the same string the model sees.
 */
export default function KBModal({ onClose }) {
  const health = useFetch(() => api.health(), []);
  const stats = useFetch(() => api.stats(), []);
  const types = useFetch(() => api.types(), []);
  const kb = useFetch(() => api.kb(), []);

  return (
    <Modal title="Knowledge Base" onClose={onClose} side>
      <h2 className="section">Store</h2>
      {health.loading && <div className="empty">Reading…</div>}
      {health.error && <div className="error">{health.error}</div>}
      {health.data && (
        <dl className="kv">
          <dt>file</dt>
          <dd className="mono">{health.data.store}</dd>
          <dt>size</dt>
          <dd>{formatBytes(health.data.store_bytes)}</dd>
          <dt>exists</dt>
          <dd>{health.data.store_exists ? "yes" : "no — ingest something first"}</dd>
        </dl>
      )}

      <h2 className="section">Counts</h2>
      {stats.loading && <div className="empty">Counting…</div>}
      {stats.error && <div className="error">{stats.error}</div>}
      {stats.data && (
        <>
          <div className="stat-grid">
            <Stat label="messages" value={stats.data.messages} />
            <Stat label="threads" value={stats.data.threads} />
            <Stat label="correspondents" value={stats.data.correspondents} />
            <Stat label="attachments" value={stats.data.attachments} />
            <Stat label="withheld" value={stats.data.withheld_total} />
            <Stat label="non-text" value={stats.data.non_text_total} />
          </div>

          <h2 className="section">Withheld — aliased, not deleted</h2>
          {Object.keys(stats.data.withheld || {}).length === 0 ? (
            <div className="empty">
              Nothing was withheld. Either the scrub gate is off, or this store holds no
              PII in the classes it watches.
            </div>
          ) : (
            <dl className="kv">
              {Object.entries(stats.data.withheld).map(([kind, count]) => (
                <Row key={kind} label={kind.replace(/_/g, " ")} value={formatCount(count)} />
              ))}
            </dl>
          )}
          <div className="empty" style={{ paddingTop: 6 }}>
            Aliases like <code>PHONE-1</code> stay in the message bodies, so the relation
            stays visible while the value does not. The alias → real mapping is memory-only
            and is never written to disk.
          </div>

          <h2 className="section">Platforms</h2>
          <dl className="kv">
            {Object.entries(stats.data.platforms || {}).map(([platform, count]) => (
              <Row key={platform} label={platform} value={formatCount(count)} />
            ))}
          </dl>

          <h2 className="section">Not plain text</h2>
          <dl className="kv">
            {Object.entries(stats.data.non_text || {}).map(([kind, count]) => (
              <Row key={kind} label={kind} value={formatCount(count)} />
            ))}
          </dl>
          <div className="empty" style={{ paddingTop: 6 }}>
            Counted and reported, never dropped. A poll, a sticker or a call is a fact
            about the conversation even when there is no body to read.
          </div>
        </>
      )}

      <h2 className="section">Types in the store</h2>
      {types.error && <div className="error">{types.error}</div>}
      {types.data && (
        <div className="kv-pair">
          <div>
            <h2 className="section" style={{ marginTop: 0 }}>Nodes</h2>
            <dl className="kv">
              {types.data.node_types.map((type) => (
                <Row key={type.type} label={type.type} value={formatCount(type.count)} />
              ))}
            </dl>
          </div>
          <div>
            <h2 className="section" style={{ marginTop: 0 }}>Edges</h2>
            <dl className="kv">
              {types.data.edge_types.map((type) => (
                <Row key={type.type} label={type.type} value={formatCount(type.count)} />
              ))}
            </dl>
          </div>
        </div>
      )}

      {/* The app spec. Same text the chat's `kb` tool serves, so a user can read what
          the AI would answer — and notice when the two disagree. */}
      <h2 className="section">
        App
        {kb.data && (
          <span className="kb-version">
            {" "}v{kb.data.app_version} · {kb.data.app_spec_date}
          </span>
        )}
      </h2>
      {kb.loading && <div className="empty">Reading…</div>}
      {kb.error && <div className="error">{kb.error}</div>}
      {kb.data && <SectionList sections={kb.data.app_sections} />}
    </Modal>
  );
}

/**
 * The app spec, grouped.
 *
 * Sections may carry a `parent` id; those render inside the parent's `<details>` rather
 * than at the top level. That is why the five export guides sit under one "Export your
 * socials" entry instead of five sibling rows in a wall of twelve.
 *
 * Order is the order of `SECTIONS` — children keep their position within the parent.
 */
function SectionList({ sections }) {
  const isChild = (entry) => Boolean(entry.parent);
  const tops = sections.filter((entry) => !isChild(entry));
  const childrenOf = (id) => sections.filter((entry) => entry.parent === id);

  return tops.map((entry) => {
    const kids = childrenOf(entry.id);
    return (
      <details key={entry.id} className="kb-section">
        <summary>{entry.title}</summary>
        <div className="kb-doc">{entry.doc}</div>
        {kids.map((child) => (
          <details key={child.id} className="kb-section kb-child">
            <summary>{child.title}</summary>
            <div className="kb-doc">{child.doc}</div>
          </details>
        ))}
      </details>
    );
  });
}

function Stat({ label, value }) {
  return (
    <div className="stat">
      <div className="stat-value">{formatCount(value)}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
}

function Row({ label, value }) {
  return (
    <>
      <dt>{label}</dt>
      <dd>{value}</dd>
    </>
  );
}
