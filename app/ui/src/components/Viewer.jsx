import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ArrowLeft, ArrowRight, CornerDownRight, Loader2, Search } from "lucide-react";

import { api } from "../lib/api.js";
import {
  formatCount,
  formatDate,
  formatDateTime,
  monthKey,
  monthLabel,
} from "../lib/format.js";
import {
  NODE_TYPES,
  isPlaceholder,
  platformColor,
  platformLabel,
} from "../config/nodeTypes.js";

/**
 * The Viewer: two content states and a Back button (UI-Cytoscape.md §9).
 *
 *   state0  `results`  a search or an AI answer — one row per hit
 *   state1  `node`     a Thread (its messages), a Correspondent (its threads) or
 *                      one Message
 *
 * The stack itself lives in `App` (`useViewerStack`); this component renders
 * whatever `entry` currently is. That split is deliberate: the halo/fly-to rule
 * needs the stack to know whether a push came from a graph click or a result row,
 * and the camera lives in the canvas.
 *
 * Nothing here ever renders a whole thread. The 707-message thread is the test
 * case, and it pages.
 */

// How many messages one *view load* shows is decided by characters, not by count.
// Three one-sentence replies and one long paragraph should both fill the pane
// roughly once — a fixed count gives you a screen of stubs or one wall of text.
const CHAR_BUDGET = 1000;
const FETCH = 40; // rows asked of the server per request; consumed by budget
const MIN_PER_LOAD = 1; // a single long message still gets its own load

/**
 * Every platform a node spans, in the order the API gives them.
 *
 * `platform` is the single first-by-date string the source filter reads; `platforms`
 * is the full list. A merged node carries both, and they disagree on purpose — so
 * anything that *displays* platforms must read the list, never the string.
 */
function platformsOf(entry) {
  if (Array.isArray(entry?.platforms) && entry.platforms.length) {
    return entry.platforms;
  }
  return entry?.platform ? [entry.platform] : [];
}

/**
 * Is there a live text selection right now?
 *
 * **This is the copy/paste guard.** The message body, the thread title and every result
 * row are click targets that also hold text a user wants to copy. A click at the end of
 * a drag-select still fires `onClick`, so without this test selecting a phone number
 * navigated away and destroyed the selection before it could be copied.
 *
 * The test is the selection itself rather than a timer: it covers drag-select,
 * double-click-a-word and triple-click-a-line, and it never delays a genuine click.
 * `anchorNode !== focusNode` (a drag across elements) is included because some browsers
 * collapse a cross-element selection to a caret before the click lands.
 */
function hasTextSelection() {
  const selection = window.getSelection?.();
  if (!selection) return false;
  if (selection.toString().length > 0) return true;
  return selection.anchorNode !== selection.focusNode;
}

export default function Viewer({
  entry,
  theme,
  onOpen,
  onHalo,
  onFocus,
  onBack,
  canBack,
  depth,
  onOpenModal,
}) {
  return (
    <>
      <div className="pane-header">
        <span className="pane-title">Viewer</span>
        {depth > 0 && <span className="pill">{depth}</span>}
        <div className="viewer-nav">
          <button
            className="ghost icon"
            onClick={onBack}
            disabled={!canBack}
            title="Back (the camera does not move)"
          >
            <ArrowLeft size={14} />
          </button>
        </div>
      </div>

      {!entry && <EmptyViewer />}
      {entry?.kind === "results" && (
        <ResultsView
          entry={entry}
          onOpen={onOpen}
          onHalo={onHalo}
          onFocus={onFocus}
          onOpenModal={onOpenModal}
        />
      )}
      {entry?.kind === "node" && entry.nodeType === "Thread" && (
        <ThreadView entry={entry} onOpen={onOpen} />
      )}
      {entry?.kind === "node" && entry.nodeType === "Correspondent" && (
        <CorrespondentView
          entry={entry}
          onOpen={onOpen}
          onHalo={onHalo}
          onFocus={onFocus}
        />
      )}
      {entry?.kind === "node" && entry.nodeType === "Message" && (
        <MessageView entry={entry} onOpen={onOpen} />
      )}
      {/* `Correspondent` IS in `ENTITY_TYPES` — but for `ResultRow`'s routing, not for
          here. The node Viewer has a dedicated `CorrespondentView`, and letting both
          branches match rendered TWO stacked panes: the threads list, then an
          EntityView whose rows are always empty ("No threads mention this
          correspondent.") under a second set of header pills. */}
      {entry?.kind === "node" && ENTITY_TYPES.has(entry.nodeType) && entry.nodeType !== "Correspondent" && (
        <EntityView
          entry={entry}
          onOpen={onOpen}
          onHalo={onHalo}
          onFocus={onFocus}
        />
      )}
    </>
  );
}

// The four extracted kinds. One view serves all four because the store gives them
// one shape (`key`, `display_name`, `platforms`, `mention_count`) — only the label
// differs. Derived from the config so a kind added there is routed here for free.
const ENTITY_TYPES = new Set([
  ...Object.entries(NODE_TYPES)
    .filter(([, meta]) => meta.countKey === "mention_count")
    .map(([type]) => type),
  // Not an "entity" by that rule — a Correspondent has no `mention_count` — but it is
  // the same problem: a row with its own `key` and no `thread_key`, which would
  // otherwise be opened as a Message.
  "Correspondent",
]);

/* ------------------------------------------------------------------ empty */

function EmptyViewer() {
  return (
    <div className="pane-body">
      <div className="empty">
        Click a thread on the canvas to read it.
        <br />
        <br />
        Or search above — results land here, and clicking one moves the camera to
        that node.
        <br />
        <br />
        The canvas draws <strong>threads</strong> and <strong>correspondents</strong>.
        Messages are never drawn: 12,499 nodes is not drawable, 955 is. Every message
        is still in the store and still visible to the AI.
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------- results */

function ResultsView({ entry, onOpen, onHalo, onFocus, onOpenModal }) {
  const { rows, query, mode, truncated, count, error, cypher } = entry;

  if (error) {
    // **Name the mode that failed.** "Search failed" is useless: BM25, vector and
    // cypher are three different promises, and only one of them can be empty.
    const label =
      mode === "vector"
        ? "Vector search"
        : mode === "cypher"
          ? "Cypher"
          : mode === "template"
            ? "Cypher template"
            : "BM25 search";
    const needsEmbeds = mode === "vector" && /vector store empty/i.test(error);
    return (
      <div className="pane-body">
        <div className="error">
          <strong>{label}</strong> — {error}
        </div>
        {needsEmbeds && (
          <button
            style={{ marginTop: 10 }}
            onClick={() => onOpenModal?.("ingest")}
          >
            Open Ingest
          </button>
        )}
      </div>
    );
  }

  return (
    <>
      <div className="viewer-head">
        <h1 className="viewer-title">
          {mode === "cypher"
            ? "Cypher result"
            : mode === "template"
              ? `Cypher template — ${entry.template || query}`
              : `“${query}”`}
        </h1>
        <div className="viewer-sub">
          <span>{formatCount(count)} row{count === 1 ? "" : "s"}</span>
          {truncated && <span className="pill">truncated</span>}
          <span className="pill">{mode}</span>
        </div>
        {cypher && (
          <details className="trace" style={{ marginTop: 8 }}>
            <summary>show the query</summary>
            <pre>{cypher}</pre>
          </details>
        )}
      </div>

      <div className="pane-body tight">
        {!rows?.length && <div className="empty">Nothing matched.</div>}
        {(rows || []).map((row, index) => (
          <ResultRow
            key={row.key || row.id || index}
            row={row}
            onOpen={onOpen}
            onHalo={onHalo}
            onFocus={onFocus}
          />
        ))}
      </div>
    </>
  );
}

function ResultRow({ row, onOpen, onHalo, onFocus }) {
  const key = row.key || row.id || row.thread_key;
  const snippet = row.snippet || row.body || row.label || row.title || key;
  const platform = row.platform || "";
  const threadKey = row.thread_key || (row.platform && row.chat_id
    ? `${row.platform}:${row.chat_id}`
    : null);

  // **What the canvas can actually find.** A body hit carries a *message* key, but
  // the canvas draws Thread nodes — so haloing `row.key` matched nothing and the
  // camera never moved. The thread key is the node that exists.
  const canvasKey = row.type === "Thread" ? (row.key || row.id) : (threadKey || key);

  const handle = () => {
    // A result row sets BOTH halo and fly-to (UI-Cytoscape.md §10).
    if (canvasKey) onHalo?.(canvasKey);
    if (canvasKey) onFocus?.(canvasKey);

    if (row.kind === "thread" || row.type === "Thread") {
      onOpen?.({
        kind: "node",
        nodeType: "Thread",
        id: row.key || row.id,
        label: row.label || row.title || row.key,
        platform,
      });
      return;
    }
    // **An entity or a Correspondent opens its own pane.** Without this branch a Place
    // row fell through to the `Message` case below and the Viewer asked for
    // `place:louisville` as a message — "no message with key 'place:louisville'".
    if (ENTITY_TYPES.has(row.type)) {
      onOpen?.({
        kind: "node",
        nodeType: row.type,
        id: row.key || row.id,
        label: row.label || row.title || row.key,
        platform,
      });
      return;
    }
    if (threadKey) {
      onOpen?.({
        kind: "node",
        nodeType: "Thread",
        id: threadKey,
        label: row.thread_title || threadKey,
        platform,
      });
      return;
    }
    if (row.key) {
      onOpen?.({
        kind: "node",
        nodeType: "Message",
        id: row.key,
        label: row.sender_name || row.key,
        platform,
      });
    }
  };

  // A vector hit carries a cosine score 0-1; BM25 carries an unbounded score that
  // means nothing to a reader. Show a percentage only where it is a percentage.
  const match = typeof row.score === "number" && row.match === "body" && row.score <= 1
    ? Math.round(row.score * 100)
    : null;

  // **The meta names who the conversation is WITH, not who typed it.** When the owner
  // sent the message, `sender_name` is a placeholder (account name, a bare phone
  // number, empty) and the row read "you · you" — measured 2026-12-04 on the Nando
  // sauce turns. The server resolves each hit's thread correspondents into
  // `thread_corr` (`_message_context`), and that is the name a user recognises;
  // `sender_name` is the fallback for an old result without it, and `is_self` shows
  // once, as the plain fact "you sent this".
  const corr = (row.thread_corr || []).join(", ");
  const who = corr || row.sender_name || "";

  return (
    <button className="result-row" onClick={handle}>
      <div className="result-snippet">{snippet}</div>
      <div className="result-meta">
        {match != null && <span className="result-match">{match}% match</span>}
        {match != null ? " · " : ""}
        {/* **A merged row spans platforms, it does not have one.** `platform_count`
            comes from `_project_template_row` for template rows whose only platform
            data is the `platforms` list; rendering `platformLabel("")` read as
            "unknown" — measured 2026-12-04 on the `who_topic_h`("refrigerator") rows,
            where every merged Correspondent showed a blank.

            **Name them when the row carries the list.** "3 platforms" is a count, not
            an answer — the question a merged row exists to raise is *which* three. A
            search row from `search_vector`/`search_fulltext` carries `platforms`; a
            template row may carry only the count, so both paths are kept. */}
        {platformsOf(row).length > 1
          ? platformsOf(row).map(platformLabel).join(" · ")
          : row.platform_count > 1
            ? `${row.platform_count} platforms`
            : platformLabel(platform)}
        {row.ts_utc ? ` · ${formatDateTime(row.ts_utc)}` : ""}
        {who ? ` · ${who}` : ""}
        {row.is_self ? " · you" : ""}
      </div>
    </button>
  );
}

/* ----------------------------------------------------------------- thread */

function ThreadView({ entry, onOpen }) {
  const [data, setData] = useState(null);
  const [messages, setMessages] = useState([]);
  const [total, setTotal] = useState(0);
  const [query, setQuery] = useState("");
  const [histogram, setHistogram] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [hasMore, setHasMore] = useState(false);
  const [error, setError] = useState(null);

  const scrollRef = useRef(null);
  // Rows fetched but not yet shown, and how far into the thread we have read.
  const buffer = useRef([]);
  const cursor = useRef(0);
  const exhausted = useRef(false);
  const busy = useRef(false);
  // How many view loads have been shown, and the message count at each boundary.
  // `marks[i]` is the index in `messages` where load `i` began — that is what makes
  // "previous page" a real step rather than a scroll-to-top.
  const marks = useRef([0]);
  const [page, setPage] = useState(0);

  /** Pull one server page into the buffer. */
  const fetchPage = useCallback(
    async (nextQuery) => {
      const page = await api.thread(entry.id, {
        skip: cursor.current,
        limit: FETCH,
        q: nextQuery || null,
      });
      setData(page.thread);
      setTotal(page.total);
      setHasMore(page.has_more);
      cursor.current += page.messages.length;
      buffer.current.push(...page.messages);
      if (!page.has_more) exhausted.current = true;
    },
    [entry.id],
  );

  /**
   * Show the next view load: consume buffered rows until the character budget is
   * spent, fetching more if the buffer runs dry. Always shows at least one message,
   * so a single very long body is a load of its own rather than an empty pane.
   */
  const fill = useCallback(
    async (nextQuery, { append = false } = {}) => {
      if (busy.current) return;
      busy.current = true;
      if (append) setLoadingMore(true);
      else setLoading(true);
      setError(null);

      try {
        const batch = [];
        let chars = 0;

        while (chars < CHAR_BUDGET) {
          if (!buffer.current.length) {
            if (exhausted.current) break;
            await fetchPage(nextQuery);
            if (!buffer.current.length) break;
          }
          const message = buffer.current.shift();
          batch.push(message);
          chars += (message.body || "").length;
          if (batch.length >= MIN_PER_LOAD && chars >= CHAR_BUDGET) break;
        }

        if (append) {
          setMessages((prev) => {
            marks.current.push(prev.length);
            return [...prev, ...batch];
          });
          setPage((value) => value + 1);
        } else {
          marks.current = [0];
          setPage(0);
          setMessages(batch);
        }
      } catch (err) {
        setError(err.message);
      } finally {
        busy.current = false;
        setLoading(false);
        setLoadingMore(false);
      }
    },
    [fetchPage],
  );

  /** Start over: clear the buffer, the cursor and the pane. */
  const restart = useCallback(
    (nextQuery) => {
      buffer.current = [];
      cursor.current = 0;
      exhausted.current = false;
      marks.current = [0];
      setPage(0);
      setMessages([]);
      fill(nextQuery, { append: false });
    },
    [fill],
  );

  // A different thread is a different conversation: reset everything.
  useEffect(() => {
    setQuery("");
    setHistogram(null);
    setData(null);
    restart("");
  }, [restart]);

  // The monthly histogram is one cheap aggregate, and it is what makes the arc
  // ("worked together → went quiet") a fact rather than a caption.
  useEffect(() => {
    let cancelled = false;
    api
      .search({
        mode: "cypher",
        query:
          "MATCH (t:Thread {key: $k})<-[:IN]-(m:Message) " +
          "RETURN substring(m.ts_utc, 0, 7) AS month, count(m) AS n ORDER BY month",
        params: { k: entry.id },
        limit: 500,
      })
      .then((result) => {
        if (!cancelled) setHistogram(result.rows || []);
      })
      .catch(() => {
        if (!cancelled) setHistogram(null);
      });
    return () => {
      cancelled = true;
    };
  }, [entry.id]);

  const runSearch = (value) => {
    setQuery(value);
    restart(value);
  };

  const loadMore = () => fill(query, { append: true });

  /**
   * Step back one view load.
   *
   * The rows are already in `messages`, so this is a pure slice — no request, no
   * cursor movement. That is what makes it a page step rather than a re-query, and
   * it is why the buffer is never rewound: going forward again re-shows what was
   * already fetched.
   */
  const previousPage = () => {
    if (page === 0) return;
    // `marks[page]` is where the current load began, so slicing to it drops exactly
    // the last load and leaves the earlier ones intact.
    const end = marks.current[page];
    setMessages((prev) => prev.slice(0, end));
    setPage((value) => value - 1);
    scrollRef.current?.scrollTo({ top: 0 });
  };

  // Scrolling near the bottom loads the next view load. The button stays as the
  // explicit path — a scroll handler alone is unusable with a trackpad that
  // overshoots, and it is the only way to page with the keyboard.
  const onScroll = () => {
    const node = scrollRef.current;
    if (!node || loadingMore || loading) return;
    const remaining = node.scrollHeight - node.scrollTop - node.clientHeight;
    if (remaining < 240) loadMore();
  };

  const thread = data || {
    title: entry.label,
    platform: entry.platform,
    correspondents: [],
    message_count: entry.messageCount,
  };

  return (
    <>
      <div className="viewer-head">
        <h1 className="viewer-title">{thread.title || entry.label}</h1>
        <div className="viewer-sub">
          <span className="pill kind">Thread</span>
          <span className="pill platform" style={{ color: platformColor(thread.platform) }}>
            {platformLabel(thread.platform)}
          </span>
          {thread.is_group && <span className="pill">group</span>}
          <span>{formatCount(thread.message_count ?? total)} messages</span>
          {thread.correspondents?.length > 0 && (
            <span>{thread.correspondents.slice(0, 3).join(", ")}</span>
          )}
        </div>
        {entry.notDrawn && (
          <div className="viewer-warn">This node is not visible on the canvas.</div>
        )}
        <Arc thread={thread} histogram={histogram} />
      </div>

      <div className="thread-search">
        <input
          type="search"
          placeholder="Search inside this thread…"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") runSearch(event.target.value.trim());
            if (event.key === "Escape") {
              setQuery("");
              runSearch("");
            }
          }}
        />
      </div>

      <div className="pane-body tight thread-body" ref={scrollRef} onScroll={onScroll}>
        {loading && <div className="empty">Loading…</div>}
        {error && <div className="error">{error}</div>}
        {!loading && !error && !messages.length && (
          <div className="empty">
            {query ? "No message in this thread matches." : "This thread has no messages."}
          </div>
        )}
        {messages.map((message, index) => (
          <MessageRow
            key={message.key}
            message={message}
            first={index === 0}
            onOpen={() =>
              onOpen?.({
                kind: "node",
                nodeType: "Message",
                id: message.key,
                label: message.sender_name,
                platform: thread.platform,
              })
            }
          />
        ))}
        {loadingMore && (
          <div className="empty" style={{ padding: "10px 0" }}>
            <Loader2 size={13} className="spin" /> loading…
          </div>
        )}
      </div>

      <div className="pager">
        <span className="pager-info">
          {formatCount(messages.length)} of {formatCount(total)}
          {query ? " matching" : ""}
          {marks.current.length > 1 && ` · page ${page + 1}/${marks.current.length}`}
        </span>
        <div style={{ display: "flex", gap: 6 }}>
          <button
            className="ghost"
            onClick={previousPage}
            disabled={loading || page === 0}
            title="Previous page"
          >
            <ArrowLeft size={13} /> Newer
          </button>
          <button onClick={loadMore} disabled={!hasMore || loadingMore} title="Next page">
            {loadingMore ? <Loader2 size={13} className="spin" /> : <ArrowRight size={13} />}
            Older
          </button>
        </div>
      </div>
    </>
  );
}

function MessageRow({ message, onOpen, first }) {
  const isKind = message.raw_kind && message.raw_kind !== "text";
  const body = message.body || (isKind ? `(${message.raw_kind})` : "(empty)");

  return (
    <div className={`msg${first ? " first" : ""}`}>
      {/* A thin meta line per message: who, when, and what kind. It sits ABOVE the
          body so a run of short replies reads as a list of attributed lines rather
          than an unattributed wall. */}
      <div className="msg-who">
        <span className={`name${message.is_self ? " self" : ""}`}>
          {message.is_self ? "you" : message.sender_name || "unknown"}
        </span>
        <span className="when">{formatDateTime(message.ts_utc)}</span>
        {isKind && <span className="pill">{message.raw_kind}</span>}
      </div>
      <div
        className={`msg-body${isKind && !message.body ? " kind" : ""}`}
        onClick={() => {
          // The same copy/paste guard as the result rows: a click that ends a
          // drag-select must not navigate, or the selection is destroyed.
          if (hasTextSelection()) return;
          onOpen?.();
        }}
        style={{ cursor: "pointer" }}
        title="Open this message"
      >
        {body}
      </div>
      {message.attachments?.length > 0 && (
        <div className="msg-attach">
          {message.attachments.map((attachment) => (
            <div key={attachment.key}>
              📎 {attachment.path || attachment.key}
              {attachment.mime ? ` · ${attachment.mime}` : ""}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/**
 * The arc, from the graph — not a caption written by hand.
 *
 * The sparkline is the monthly histogram. The text line that used to sit above it
 * (`first … · N months · quiet for …`) is gone: the thread title now carries the
 * person and the date range, so the line repeated it. The hover and the dates below
 * the sparkline stay.
 */
function Arc({ thread, histogram }) {
  if (!thread.first_ts && !thread.last_ts) return null;
  if (!histogram?.length) return null;
  return <Sparkline rows={histogram} />;
}

function Sparkline({ rows }) {
  const series = useMemo(() => {
    const map = new Map(rows.map((row) => [row.month, row.n]));
    const keys = [...map.keys()].sort();
    if (!keys.length) return [];
    // Fill the gaps: a month with no messages is information, not a missing bar.
    const [startYear, startMonth] = keys[0].split("-").map(Number);
    const [endYear, endMonth] = keys[keys.length - 1].split("-").map(Number);
    const out = [];
    let year = startYear;
    let month = startMonth;
    let guard = 0;
    while ((year < endYear || (year === endYear && month <= endMonth)) && guard < 400) {
      const key = `${year}-${String(month).padStart(2, "0")}`;
      out.push({ key, n: map.get(key) || 0 });
      month += 1;
      if (month > 12) {
        month = 1;
        year += 1;
      }
      guard += 1;
    }
    return out;
  }, [rows]);

  if (!series.length) return null;
  const max = Math.max(...series.map((point) => point.n), 1);

  return (
    <>
      <div className="spark" title="messages per month">
        {series.map((point) => (
          <div
            key={point.key}
            className={`spark-bar${point.n === 0 ? " empty" : ""}`}
            style={{ height: `${Math.max(2, (point.n / max) * 100)}%` }}
            title={`${monthLabel(`${point.key}-01`)}: ${point.n}`}
          />
        ))}
      </div>
      <div className="spark-axis">
        <span>{monthLabel(`${series[0].key}-01`)}</span>
        <span>{monthLabel(`${series[series.length - 1].key}-01`)}</span>
      </div>
    </>
  );
}

/* ---------------------------------------------------------- correspondent */

function CorrespondentView({ entry, onOpen, onHalo, onFocus }) {
  const [rows, setRows] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    setRows(null);
    setError(null);
    api
      .search({
        mode: "cypher",
        query:
          "MATCH (t:Thread)-[:WITH]->(c:Correspondent {key: $k}) " +
          "OPTIONAL MATCH (t)<-[:IN]-(m:Message) " +
          "RETURN t.key AS key, t.title AS label, t.platform AS platform, " +
          "       count(m) AS n, max(m.ts_utc) AS last_ts " +
          "ORDER BY last_ts DESC",
        params: { k: entry.id },
        limit: 200,
      })
      .then((result) => {
        if (!cancelled) setRows(result.rows || []);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, [entry.id]);

  const openThread = (row) => {
    onHalo?.(row.key);
    // `onFocus` returns false when the thread is not drawn on the canvas.
    const drawn = onFocus?.(row.key);
    onOpen?.({
      kind: "node",
      nodeType: "Thread",
      id: row.key,
      label: row.label,
      platform: row.platform,
      notDrawn: drawn === false,
    });
  };

  return (
    <>
      <div className="viewer-head">
        <h1 className="viewer-title">{entry.label}</h1>
        <div className="viewer-sub">
          <span className="pill kind">Correspondent</span>
          {/* **One pill per platform, from the list.** `platform` is the single
              first-by-date string the source filter reads; `platforms` is the full
              list. A merged Correspondent carries both and they disagree on purpose,
              so rendering `entry.platform` showed one pill on a three-platform person
              and the node looked single-platform — the exact claim the merged glyph
              exists to make.

              The old comment here argued for one line "like Thread/Entity/Message".
              That was wrong twice: `EntityView` already renders one pill per platform,
              and a Thread genuinely has one platform while a merged Correspondent does
              not. The rows below still carry their own `· Platform`, which is a
              different fact (which thread) and does not duplicate this. */}
          {platformsOf(entry).map((platform) => (
            <span
              key={platform}
              className="pill platform"
              style={{ color: platformColor(platform) }}
              title={`Seen on ${platformLabel(platform)}`}
            >
              {platformLabel(platform)}
            </span>
          ))}
          {entry.merged && (
            <span
              className="pill merged"
              title={`Same canonical name seen on ${platformsOf(entry).length} platforms — a spelling match, not a verified identity`}
            >
              Merged
            </span>
          )}
          {isPlaceholder(entry.label) && <span className="pill">placeholder account</span>}
        </div>

        {entry.notDrawn && (
          <div className="viewer-warn">This node is not visible on the canvas.</div>
        )}
      </div>

      <div className="pane-body tight">
        {error && <div className="error">{error}</div>}
        {!rows && !error && <div className="empty">Loading…</div>}
        {rows?.length === 0 && <div className="empty">No threads for this correspondent.</div>}
        {(rows || []).map((row) => (
          <button
            key={row.key}
            className="result-row"
            onClick={() => {
              if (hasTextSelection()) return;
              openThread(row);
            }}
          >
            <div className="result-snippet">{row.label || row.key}</div>
            <div className="result-meta">
              {formatCount(row.n)} messages
              {row.last_ts ? ` · last ${formatDate(row.last_ts)}` : ""}
              {row.platform ? ` · ${platformLabel(row.platform)}` : ""}
            </div>
          </button>
        ))}
      </div>
    </>
  );
}

/* ------------------------------------------------------------------ entity */

/**
 * Person / Place / Organization / Product — a name found in a message body.
 *
 * **The list is the threads the entity CAME FROM, and reaching them needs a hop.**
 * `MENTIONS` is Message-anchored (`Message-[:MENTIONS]->Entity`), not Thread-anchored —
 * a Thread never mentions anything directly. The query below therefore reads a message,
 * follows it to its thread, and groups. Messages stay invisible; they are the join, not
 * the result.
 *
 * Ordering is FIRST APPEARANCE, oldest thread first — the same order the platform pills
 * use. "Most recent first" hid the origin of a long-running relationship at the bottom
 * of the list, which is the one thing this view exists to show.
 */
function EntityView({ entry, onOpen, onHalo, onFocus, onMissing }) {
  const [rows, setRows] = useState(null);
  const [error, setError] = useState(null);
  const meta = NODE_TYPES[entry.nodeType] || {};

  useEffect(() => {
    let cancelled = false;
    setRows(null);
    setError(null);
    api
      .search({
        mode: "cypher",
        query:
          "MATCH (m:Message)-[:MENTIONS]->(e {key: $k}) " +
          "MATCH (m)-[:IN]->(t:Thread) " +
          "RETURN t.key AS key, t.title AS label, t.platform AS platform, " +
          "       count(DISTINCT m) AS n, min(m.ts_utc) AS first_ts, " +
          "       max(m.ts_utc) AS last_ts " +
          "ORDER BY first_ts ASC",
        params: { k: entry.id },
        limit: 200,
      })
      .then((result) => {
        if (!cancelled) setRows(result.rows || []);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, [entry.id]);

  const openThread = (row) => {
    const node = {
      kind: "node",
      nodeType: "Thread",
      id: row.key,
      label: row.label,
      platform: row.platform,
    };
    // Halo + camera FIRST, then switch the Viewer: `focus` is a no-op for a node the
    // canvas does not hold, and it reports that so the Viewer can say so.
    onHalo?.(row.key);
    const drawn = onFocus?.(row.key);
    onOpen?.(drawn === false ? { ...node, notDrawn: true } : node);
  };

  return (
    <>
      <div className="viewer-head">
        <h1 className="viewer-title">{entry.label}</h1>
        <div className="viewer-sub">
          <span className="pill kind">{meta.label || entry.nodeType}</span>
          {/* Same rule as `CorrespondentView`: the list, never the single string. */}
          {platformsOf(entry).map((platform) => (
            <span
              key={platform}
              className="pill platform"
              style={{ color: platformColor(platform) }}
              title={`Seen on ${platformLabel(platform)}`}
            >
              {platformLabel(platform)}
            </span>
          ))}
          {entry.merged && (
            <span
              className="pill merged"
              title={`Same canonical name seen on ${platformsOf(entry).length} platforms — a spelling match, not a verified identity`}
            >
              Merged
            </span>
          )}
        </div>

        {entry.notDrawn && (
          <div className="viewer-warn">This node is not visible on the canvas.</div>
        )}
      </div>

      <div className="pane-body tight">
        {error && <div className="error">{error}</div>}
        {!rows && !error && <div className="empty">Loading…</div>}
        {rows?.length === 0 && (
          <div className="empty">
            No threads mention this {String(meta.label || "entity").toLowerCase()}.
          </div>
        )}
        {(rows || []).map((row) => (
          <button
            key={row.key}
            className="result-row"
            onClick={(event) => {
              if (hasTextSelection()) return;
              void event;
              openThread(row);
            }}
          >
            <div className="result-snippet">{row.label || row.key}</div>
            <div className="result-meta">
              {formatCount(row.n)} message{row.n === 1 ? "" : "s"}
              {row.first_ts ? ` · first ${formatDate(row.first_ts)}` : ""}
              {row.platform ? ` · ${platformLabel(row.platform)}` : ""}
            </div>
          </button>
        ))}
      </div>
    </>
  );
}

/* ----------------------------------------------------------------- message */

function MessageView({ entry, onOpen }) {
  const [message, setMessage] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let cancelled = false;
    setMessage(null);
    setError(null);
    api
      .message(entry.id)
      .then((result) => {
        if (!cancelled) setMessage(result);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message);
      });
    return () => {
      cancelled = true;
    };
  }, [entry.id]);

  return (
    <>
      <div className="viewer-head">
        <h1 className="viewer-title">{message?.thread_title || entry.label || "Message"}</h1>
        <div className="viewer-sub">
          {message && (
            <>
              <span className="pill kind">Message</span>
              <span className="pill platform" style={{ color: platformColor(message.platform) }}>
                {platformLabel(message.platform)}
              </span>
              <span>{formatDateTime(message.ts_utc)}</span>
              <span>{message.is_self ? "you" : message.sender_name || "unknown"}</span>
            </>
          )}
        </div>
      </div>

      <div className="pane-body">
        {error && <div className="error">{error}</div>}
        {!message && !error && <div className="empty">Loading…</div>}
        {message && (
          <>
            {message.reply_to && (
              <div className="trace" style={{ marginBottom: 10 }}>
                <div style={{ color: "var(--muted)" }}>
                  <CornerDownRight size={11} /> replying to {message.reply_to.sender_name}
                </div>
                <div style={{ marginTop: 3 }}>{message.reply_to.body}</div>
              </div>
            )}
            <div className="msg-body">{message.body || `(${message.raw_kind})`}</div>
            {message.attachments?.length > 0 && (
              <div className="msg-attach" style={{ marginTop: 10 }}>
                {message.attachments.map((attachment) => (
                  <div key={attachment.key}>
                    📎 {attachment.path || attachment.key}
                    {attachment.mime ? ` · ${attachment.mime}` : ""}
                  </div>
                ))}
              </div>
            )}
            {message.thread_key && (
              <button
                className="ghost"
                style={{ marginTop: 14 }}
                onClick={() =>
                  onOpen?.({
                    kind: "node",
                    nodeType: "Thread",
                    id: message.thread_key,
                    label: message.thread_title,
                    platform: message.platform,
                  })
                }
              >
                <Search size={13} /> open the whole thread
              </button>
            )}
          </>
        )}
      </div>
    </>
  );
}
