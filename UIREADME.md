# UIREADME.md

**The UI app, for an AI picking it up cold.** Shape, config locations, the renderer's real
limits, and the traps that each cost a day. Only what is built and verified in a browser.

Backend: [`ARCHITECTURE.md`](ARCHITECTURE.md). Data/search: [`SEARCH.md`](SEARCH.md).

---

## 1. Shape

React 19 + esbuild. `app/static/dist/app.js` is **committed** — a clone runs with no npm.

```
app/ui/src/
  App.jsx                 shell: theme, viewer stack, chat, modals, platform filter
  components/
    GraphCanvas.jsx       Cytoscape + fcose. ~1,765 lines. Icons are the only node look.
    Viewer.jsx            thread/message pane, Back, paging, per-thread search
    ChatPanel.jsx         Ollama chat + tool trace
    CommandBar.jsx        title bar: badge, search, mode radios, modal buttons
    ActivityLog.jsx       one trace for search / chat / MCP
    BootLog.jsx           self-check card on every load
    modals/               Modal.jsx + Slider/Check/TextField, then the seven below
  config/
    theme.js              EVERY tunable. Only the user's overrides persist.
    nodeTypes.js          NODE_TYPES — the single declaration of a kind
  lib/
    api.js                the only server call site
    useViewerStack.js     persisted state timeline
  styles/globals.css      `npm run build` also runs `build:css`
```

**`npm run build` after any `.jsx` / `.css` / `theme.js` / `nodeTypes.js` edit.** Python edits
need only a server restart. `build` runs `build:css` as a second step — before that, a new CSS
rule silently never reached the browser (`index.html` loads `dist/app.css` separately).

### The modals

| Modal | Owns | Applies |
|---|---|---|
| **Ingest** | drop zone, IMAP, window/tz/gates, **Embed Ingest + Delete Embeds**, truncate, spool delete, log | per action |
| **Canvas** | sort, limit, per-kind visibility radios, hide-silent, **Utility sub-modal** | **Re-run layout** |
| **Gravity** | fcose physics + ring | **Re-run layout** |
| **KB** | evidence panel + the whole app spec, one `<details>` per topic | live |
| **SelfCheck** | the boot checks, re-runnable from the badge | live |

**Embeds, Truncate and Delete Spool all live in the Ingest modal**, not Utilities. The
**Utility** platform filter (which narrows every surface) is now a sub-modal opened from the
bottom of **Canvas** — it is a view toggle, not an ingest step.

`modals/SetupModal.jsx` exists but is **not mounted** in `App.jsx` — treat it as unwired, not
as a surface you can open.

**Truncate vs Spool delete are two decisions.** Truncate empties the graph (and always its
`ingested.json` and `identity.json`). Spool delete empties `spool/real/` and keeps the graph.
Neither implies the other.

**Canvas and Gravity hold values and apply on a button** — they do not write per slider move.
That was a double-fetch bug (`App.jsx` watched the filter *and* the modal called `onReload`).

**The KB modal returns all sections; the chat's `kb` tool returns one.** A model must never
get the whole spec, a human is reading. Same data, different truncation — do not merge.

### Activity trace

`ActivityLog.jsx` + `useActivity()`. In memory, capped 40 rows, collapsible. Rows carry
`source` (`search` / `chat` / `mcp`), the call, ms, and red on failure.

**MCP rows arrive by polling** — a separate process appends to
`store/profile/mcp.activity.jsonl`; `App.jsx` drains it every 10 s via `/api/activity`.
Draining, not tailing: each row shows once.

### Badge

| State | Dot | Text |
|---|---|---|
| store loaded | green | `offline - safe` |
| no store | amber | `offline - safe` |
| MCP connected | **yellow, pulsing** | `MCP being accessed` |

Yellow outranks store state. `mcp_active` is true only while `mcp.heartbeat` is <120 s old; a
missing, stale, future-dated or unparseable file all read false.

### Search bar

Three modes: `fulltext` → **search**, `vector` → **vector**, `cypher` → **cypher**. The label
is the promise.

A spinner sits inside the box while a query runs (the old chip was hidden behind the Viewer,
so a 1.5 s vector query read as nothing). `App.jsx` owns `searchBusy`; `CommandBar` refuses a
second submit, which also kills the duplicate a fast double-Enter sent.

**The `run embeds` pill appears only when `missing > 0`** — partial vectors still answer.

### Chat panel

Tool dropdown: `Search`, `Vector`, `Cypher template`, `KB`, then `-auto-`. **No raw-Cypher
pin** — a pin freezes a weak model onto the one tool it cannot use. Under `-auto-` the server
may still hand a capable model `run_cypher`.

**A pin must be in `_CHAT_TOOLS`.** Anything else falls back to `-auto-` and says so in the
reply; it used to 400 *before* any model call, leaving the panel locked until refresh.

**`SHOW:<key>`** is how chat opens a node — key shape decides the type, a key not in this
turn's results is still honoured, a bad one shows `wrong node key`.

**`collectHits` decides what reaches the Viewer and `app/routers/chat_viewer.py` mirrors it**
(JSX vs Python, deliberately). `tests/test_chat_trace.py` holds the pair together.

---

## 2. Config — where values live

| File | Holds |
|---|---|
| `config/theme.js` | `palette`, `physics`, `labels`, `tiers`, `visual`, `reveal`, `layout`, `filter`, `chat` |
| `config/nodeTypes.js` | `NODE_TYPES`, platform colours, `PLATFORM_ICONS`, `PERSON_ICONS`, entity icon sets, `nodeIcon()` |
| `GraphCanvas.jsx` | `buildStylesheet()`, the elements memo, `placeBagsOnRing()`, `declutter()` |
| `app/static/icons/` | one SVG per platform colour per kind; generated by `scripts/build_entity_icons.py` |

**Only the user's overrides persist** (`relate.graphStyle.overrides`), as a diff against the
defaults. A key nobody touched is not in storage, so it always follows `theme.js`. **No theme
version, no manual clearing — do not add one.**

**The rebuild is unavoidable:** `theme.js` is compiled into `app.js`. `npm run watch` on save,
or `npm run build`; `start.bat` rebuilds every launch.

**A modal edit and a hand edit are the same edit** — both write `theme.js`'s shape.

**A saved override shadows the file.** If a `theme.js` change does not appear, the user has
that key in `localStorage`; reset it in the relevant modal, or
`localStorage.removeItem("relate.graphStyle.overrides")`.

**`scripts/build_entity_icons.py` generates the entity SVGs** from `more_docs` sources. Change
the generator's colour tables, not the SVGs, or the next run silently reverts your edit.

---

## 3. The one rule behind most traps

**Cytoscape 3.35 removed many long-standing style properties when the renderer moved to
WebGL.** A removed property does **not** warn — it parses, does nothing, and the graph renders
without it. Every trap below is that pattern.

Verify against the shipped bundle, never docs or memory:

```bash
grep -c "shadow-blur" node_modules/cytoscape/dist/cytoscape.umd.js   # 0
```

---

## 4. Glows — `underlay-*`, never `shadow-*`

`shadow-*` does not exist in 3.35. Every glow written with it was a silent no-op.

| Property | Meaning |
|---|---|
| `underlay-shape` | `ellipse`, `round-rectangle`, … |
| `underlay-color` | fill, when `underlay-fill: solid` |
| `underlay-opacity` | 0–1; **0 disables the layer**; >1 is invalid |
| `underlay-padding` | px beyond the node body |
| `underlay-fill` | `solid` \| `linear-gradient` \| `radial-gradient` |
| `underlay-gradient-stop-colors` | one colour per stop — **`rgba()`, never 8-digit hex** |
| `underlay-gradient-stop-positions` | one percentage per stop |

**An underlay has no blur.** A soft glow is a radial gradient whose stops reach zero alpha at
the outer edge (§5).

**`bounds-expansion` is required** on any node whose underlay passes its body, or the halo is
clipped at the node's own box.

### Only merged nodes glow

Non-merged Correspondents, Places, Organizations and Products have **no** halo. The `node.icon`
and `node[type = …]` blocks once carried dead `shadow-*` lines; converting them to `underlay-*`
drew a large solid disc around every non-merged node — that was a regression, not a fix. The
lines are deleted, not restored.

**Selection is a white border + `z-index: 9999`, nothing else.** It is not a glow.

### A halo cannot hide an edge — settled, do not retry

Cytoscape paints **every edge before every node**, so a halo is always above the lines. An
opaque halo occludes, but it also covers the first `mergedGlowPadding` px of every *connected*
edge while doing nothing for edges passing behind.

The only escape is `z-index-compare: manual` with connected edges lifted — that works visually
and **breaks node dragging** (an edge above a node swallows the grab). Tried and reverted.

**There is no stylesheet value that hides a passing edge behind a node.**

---

## 5. Radial gradient geometry — the hard rim

The gradient radius is `max(paddedWidth, paddedHeight)` — the node **plus padding**, so `100%`
is the outer edge of the halo, not the node.

**Full opacity then a drop to zero makes a solid disc with a crisp circle.** Taper the whole
way instead:

```js
"underlay-gradient-stop-colors": [
  "rgba(217,122,43,0.5)", "rgba(217,122,43,0.28)",
  "rgba(217,122,43,0.09)", "rgba(217,122,43,0)",
],
"underlay-gradient-stop-positions": ["0%", "45%", "75%", "100%"],
```

`mergedStopsFor(hue)` derives this ramp from one hex.

---

## 6. Colour parsing — 8-digit hex blanks the app

`hex2tuple` accepts **3 and 6 digits only**. `#d97a2b00` parses to `null`, and `parseImpl` then
reads `.value` off null and throws — **while the stylesheet is being built**, so the whole app
goes black and the trace points at `cytoscape.min.js`, not our code.

**Use `rgba(217,122,43,0)`.** Same failure class as `background-image: data(x)` on an empty
string, or `underlay-opacity: 1.2` (out of range): one bad value takes the whole stylesheet down.

---

## 7. Node `opacity` fades the glyph

A background image draws at `background-image-opacity × node.effectiveOpacity()`. Setting
`opacity` on a node fades its SVG too — a near-black silhouette comes out washed grey.

**Fade the halo, not the node.** `underlay-opacity` + gradient stops. To ghost the body, use
`background-opacity`, which does not touch the image.

---

## 8. Stylesheet order is load-bearing

Equal specificity → **later block wins**. Both have already caused bugs:

| Rule | Must be | Why |
|---|---|---|
| `node[type = "Bag"]` | **last** | The base rule sets `background-color: data(color)`; a bag has no `color`, so `data(color)` falls back to grey — grey boxes around every platform. |
| `node.icon.person.merged` | **after** per-platform person rules | A merged node still carries a real `platform`, so it matches its platform's rule too. Placed first, the platform colour wins. |

**Scope data mappings.** `node[?size]` (has the field) not bare `node`: `size`/`fontSize` are
leaf-only, and a bare `node` selector warns on every bag on every restyle. `[key]` tests field
**existence**, not truthiness — `node[image]` matches `image: null`. Use a class.

---

## 9. Icons

**Icons are an override layer, never the base.** The base rule is a filled circle; a platform
with no icon file matches no icon rule and stays visible. Icons-as-base would make an unknown
platform draw as nothing.

**Static per-platform rules, never a data map** — `background-image: data(x)` throws on empty
string and defeats the image cache.

**A glyph cannot be tinted at runtime** — each colour is a separate file, generated. Merged
variants use `*–merged.svg`.

**Icon URLs carry no version stamp.** `/static/icons/*` is mounted with `Cache-Control:
no-cache`, so the browser revalidates and gets 304s. A hard refresh picks up new artwork; the
bundle keeps default caching.

---

## 10. The merged-node template

For any node belonging to more than one platform. Used by Correspondents, Places,
Organizations and Products.

| Layer | Value | Note |
|---|---|---|
| Glyph | `*-merged.svg` | neutral or kind-specific; a platform hue would be a lie |
| Class | `merged` | added in the elements memo beside the data field |
| Label | `#ffffff` | stark white — it must win over its own halo |
| Halo | radial `underlay`, per-kind colour | §5 for stops |
| Node `opacity` | **none** | §7 |
| Border | `0` | the glyph is the mark |

```js
const classes = [kind, glyph ? "icon" : null, node.merged ? "merged" : null]
  .filter(Boolean).join(" ");
```

**Colour is per kind**, declared as `mergedGlowColor` in `NODE_TYPES` and applied by a later
`node.merged[type = …]` block. A kind with no `mergedGlowColor` falls through to the base rule
and glows **orange** — the Correspondent bridge signal it must not borrow.

| Kind | `mergedGlowColor` | Significance |
|---|---|---|
| Correspondent | `#d97a2b` orange (theme default) | one person, several platforms — a verified fold |
| Place | `#c9a227` yellow | same canonical spelling on two platforms |
| Organization | `#8a97a8` grey | same, by name |
| Product | `#4c8dff` blue | same, by name — blue is the one hue no platform owns |

**`mergedGlowScale`** (optional, per kind) scales a halo's padding, bounds-expansion **and**
opacity together. Product is `1.3` — its halo read weak at the shared values. Built-in
per-kind knob; do not edit `theme.visual` to tune one kind.

Theme keys are `visual.mergedGlow*` and are not Correspondent-specific.

---

## 11. Bags

An invisible compound parent giving fcose a body to solve around. `synthetic`: not data, not
counted, not clickable.

| Trap | Rule |
|---|---|
| Hiding | **Never `display: none`** — hides children, breaks the compound. Use `background-opacity: 0`. |
| Click-through | `events: "no"` in the style; **`selectable` / `grabbable` are element options**, not style properties — they go on the element, not the stylesheet |
| Stacking | `z-compound-depth: "bottom"`; `z-index` alone does not put it behind children |
| Sizing | `padding` + `compound-sizing-wrt-labels: "exclude"`; set numeric `width`/`height` (0) so the compound never has an undefined size |
| Counting | `cy.nodes().length` includes bags — filter `.synthetic` |

**Two tiers.** Platform bags on a ring; the merged bag at the centre. Membership is `:Merged`
inverted — the test reads the **label**, not `platforms.length`.

**`placeBagsOnRing()` excludes the merged bag from the ring and moves it to the origin**,
offsetting the ring radius by the merged bag's radius so the tiers never overlap. The exclusion
and the centring are two separate steps; writing only the first left the merged bag outside the
ring.

**One rule, every kind.** No entity-specific bag. A Place on Telegram sits in the Telegram bag;
on four platforms it sits at the centre. Nothing special-cases a node kind.

---

## 12. Layout — what fcose actually honours

Read from the **vendored** source (`app/static/vendor/`), never docs. Several contradict the
sliders' own hints.

### The overlap pass — `declutter()`

fcose's overlap branch measures `layoutDimensions()`, which for a leaf is the **body box
only**. It sees a 28 px circle and has no idea the glyphs touch. No slider fixes that.

`declutter()` runs after the solver and before the fit, pushing apart overlapping pairs using
`boundingBox({ includeLabels: false })` — the box fcose refuses to measure. Knobs:
`theme.physics.declutter` (`enabled` / `iterations` 24 / `padding` 4 / `step` 0.6).

### Knobs that do nothing

| Knob | Reality |
|---|---|
| `nodeSeparation` | Scales **initial spectral BFS distances** only |
| `packComponents` | Gated on `cy.layoutUtilities`, **not vendored** — always a no-op |
| `nodeOverlap` | Does not exist in fcose (core `cose` only) |
| `tile` / `tiling*` | **Zero-degree nodes only** — never fires on threads |
| `uniformNodeDimensions` | Rect centres instead of clip points; no clustering effect |

### Gravity — the eligibility rule

`calculateNodesToApplyGravitationTo` keeps the nodes of any graph that is **internally
disconnected**. The rule is **per bag**, not global. Bags whose children form many islands do
qualify, so `gravityCompound` genuinely engages. It looked inert for months because it was
assumed to need a globally disconnected graph.

**`gravityCompound` must never be 0** — exactly 0 stalls fcose's compound tiling. Floor 0.05.

**It has exactly one anchor: the bag's bounding-box centre.** Every child is pulled toward the
same point, so a Thread is no nearer its own Correspondent and entities than the middle of the
bag is. There is **no per-cluster gravity in fcose**, and no option adds one.

### Why spokes sprawl

A node feels repulsion only within `2 × (level+1) × idealEdgeLength`. A spoke pushed outward by
its neighbour drifts with nothing pulling it back.

| Attempt | Result |
|---|---|
| `idealEdgeLength` 60 → 22 | no visible change |
| `smartEdgeLength: false` | no visible change |
| `gravityCompound` / `gravityRangeCompound` | **do work** (per-bag disconnection) |
| `nodeRepulsion` | effectively inert |

`nestingFactor` adds length to every **inter-graph** edge — `0` stops cross-bag lengthening.
`idealEdgeLength` accepts a **per-edge function**, but its average also sets
`MIN_REPULSION_DIST` — a coupled knob.

### Cohesion — attempted twice, reverted

A post-layout pass pulling each Thread's connectors in (and biasing bridged threads toward the
bag's inner edge) was built twice and **reverted both times**:

1. **Inline in `layoutstop`** → blanked the canvas. fcose still owns compound bookkeeping when
   the handler fires; a `position()` write there re-enters it.
2. **Deferred via `setTimeout`, bounded travel** → rendered, but changed nothing visible. The
   tuned `gravityCompound 0.2` + `idealEdgeLength 10` already do the work at the solver level.

The settled `theme.physics.cohesion` block is gone. **Do not reintroduce a post-layout
position pass without a browser test as part of the change.** The next honest option is
per-bag sub-layouts (solve each bag's children as its own fcose run, then place the bags) —
bigger, but it works *with* the solver.

### Traps

**Never put a bag in a `fixedNodeConstraint`.** `spectralLayout` builds `nodeIndexes` with
`if (!nodes[i].isParent())`, so a compound is never indexed; the handler reads `undefined`, the
Procrustes transform makes every coordinate `NaN` → blank canvas. The ring is a post-layout
translation instead.

**Post-layout position mutation is dangerous.** A `pullBridgesToRing()` pass measured correct
headless and **blanked the browser** (reproduced on a clean profile). The headless probe
validates geometry, not render-pipeline integration.

**The measurement probe** is `tools/ai_visual_graph_tool/` (probe.js + run.py + baseline.json).
All four vendored UMDs load into **one shared vm context** in script order
(`layout-base` → `cose-base` → `cytoscape-fcose`) with `window`/`global`/`self` pointing at it
and **no** `module`/`exports`/`define` — those steer the UMD to a CommonJS branch whose
`require` cannot resolve.

### An unfolded pair is data, not physics

Two spellings of one person that do not fold sit in different bags and the edge between them
stretches across the ring. That is a `relate_comms/link.py` fold rule — no slider fixes it.

---

## 13. Verifying a change

The browser is the only authority on rendering. Headless Cytoscape confirms a stylesheet
*parses* and selectors *resolve*, catching §6 and §8 before a reload:

```js
const cy = new Cytoscape({ headless: true, styleEnabled: true, elements: [...] });
cy.style().fromJson([...]).update();
cy.nodes()[0].pstyle("underlay-gradient-stop-colors").value;
```

It cannot say whether a glow looks right, and it cannot catch render-pipeline breakage.
**Anything that mutates positions or touches the render path needs a browser refresh as part of
the change itself.**

Checklist for a visual change: edit → `npm run build` → hard refresh → check the console. A
wall of `The style property … is invalid` means a dead property is back (§3).

**No test covers `app/ui/src/**`.** `npm run build` is the check, because the renderers run
against Cytoscape's runtime, which jsdom does not provide. The one exception is
`tests/test_chat_trace.py`, which pins the Python mirror of `collectHits`.
