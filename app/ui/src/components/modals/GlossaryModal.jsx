import Modal from "./Modal.jsx";

/**
 * The `?` beside Truncate Graph DB: what the three destructive-ish controls actually do.
 *
 * Written in the user's terms, not the schema's. Every claim here is checked against the
 * code, because this modal is the only place a user learns the difference between the
 * spool and the graph before deleting one of them:
 *
 *   - embeds are separate and purgeable alone — `search.py` `/embed` vs `/embed/flush`
 *   - the spool is a copy of the drop, and same-name downloads overwrite (`ingest.stage`)
 *   - truncate removes the store, the manifest and the identity (`tools.truncate_store`)
 */
export default function GlossaryModal({ onClose }) {
  return (
    <Modal
      title="What these buttons do"
      onClose={onClose}
      side
      footer={
        <>
          <span className="spacer" />
        </>
      }
    >
      <h2 className="section">Embed</h2>
      <p className="empty" style={{ paddingTop: 0 }}>
        Building search vectors is deliberately separate from Ingest. It is slow — a
        large store is hours of work — so running it as part of an ingest would make every
        ingest look hung. Nothing is lost by embedding later.
      </p>
      <p className="empty" style={{ paddingTop: 0 }}>
        It runs on your own machine through local Ollama; see <b>SETUP.md</b> for the
        model. <b>Delete Embeds</b> removes the vectors and reclaims the disk — the
        messages themselves stay. You can purge and rebuild them at any time.
      </p>

      <h2 className="section">Spool</h2>
      <p className="empty" style={{ paddingTop: 0 }}>
        The spool is a copy of what you dropped in — same file, same name, kept for your
        reference. Your original download is never moved or deleted.
      </p>
      <p className="empty" style={{ paddingTop: 0 }}>
        A download that arrives with the <b>same name</b> overwrites the old copy; a
        differently-named one (most dated exports) is kept <b>as an additional copy</b>.
        Nothing is deleted automatically.
      </p>
      <p className="empty" style={{ paddingTop: 0 }}>
        It can be deleted at any time. It is a safe repository, not something the graph
        depends on — re-drop the file and ingest it again.
      </p>

      <h2 className="section">Truncate Graph DB</h2>
      <p className="empty" style={{ paddingTop: 0 }}>
        Wipes the whole graph: every message, thread, correspondent, entity, plus the
        index, the embeddings and the record of what was already ingested. The store
        starts empty, as on a first run.
      </p>
      <p className="empty" style={{ paddingTop: 0 }}>
        It does <b>not</b> delete your spool — that is its own button.
      </p>
    </Modal>
  );
}
