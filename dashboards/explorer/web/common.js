/* Valkey benchmark results: code shared by every template (helpers, labels, data, cell parts).
   Plain JS, no library, no network beyond the page's own data files. Every number comes from vpb-result
   run files (SCHEMA.md). All data is rendered as text, never as HTML. */
"use strict";

// ---------- small helpers ----------
const median = (xs) => { const s = [...xs].sort((a, b) => a - b); const m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };
const ok = (r) => r.ok !== false && r.v != null;
const fnv = (s) => { let h = 0x811c9dc5; for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 0x01000193); } return (h >>> 0).toString(16).padStart(8, "0"); };
const human = (n) => n >= 1e6 && n % 1e6 === 0 ? `${n / 1e6}M` : n >= 1e3 && n % 1e3 === 0 ? `${n / 1e3}k` : String(n);

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat(Infinity)) if (k != null && k !== false) el.append(k instanceof Node ? k : document.createTextNode(String(k)));
  return el;
}
function svg(tag, attrs, ...kids) {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs || {})) if (v != null) el.setAttribute(k, v);
  for (const k of kids.flat(Infinity)) if (k != null && k !== false) el.append(k instanceof Node ? k : document.createTextNode(String(k)));
  return el;
}

// ---------- labels ----------
// a colour per line of a chart
const LINE_COLORS = ["oklch(45% 0.11 255)", "oklch(62% 0.14 52)", "oklch(52% 0.11 155)", "oklch(48% 0.14 330)",
  "oklch(58% 0.09 210)", "oklch(55% 0.12 100)", "oklch(40% 0.03 260)", "oklch(62% 0.13 15)"];
const MIX_ORDER = ["none", "one", "10pct", "half", "all", "exp_one", "exp_10pct", "exp_half", "exp_all_but_1"];
const MIX_LABEL = { one: "1 member", "10pct": "10%", half: "50%", all: "100%",
  exp_one: "1 member", exp_10pct: "10%", exp_half: "50%", exp_all_but_1: "all but 1" };
// Sections come only from a scenario's own definition: the set-commands scenario's ttl_mixes split into no
// TTLs, TTL mixes and expired mixes ("expired": true). A scenario that defines none has one untitled section.
const SCENARIO_SECTIONS = {
  "set commands": [
    { id: "plain", title: "No TTLs", head: null, test: (m) => m === "none" },
    { id: "ttl", title: "With TTLs", head: "Members with a TTL", test: (m) => m !== "none" && !m.startsWith("exp_") },
    { id: "expired", title: "Expired but still stored", head: "Members expired, still stored", test: (m) => m.startsWith("exp_") },
  ],
};
const sectionsOf = (s) => SCENARIO_SECTIONS[s] || [{ id: "all", title: null, head: null, test: () => true }];
// The dimension a scenario's own definition declares as variable: a series takes one value of it (a slice).
// The set-commands scenario varies the TTL mix (its ttl_mixes); a scenario that declares none has no slices.
const SCENARIO_SLICE = {
  "set commands": { dim: "mix", name: "TTL mix", order: MIX_ORDER,
    label: (m) => (m === "none" ? "none" : m.startsWith("exp_") ? `expired ${MIX_LABEL[m]}` : `TTL ${MIX_LABEL[m]}`) },
};
const sliceOf = (s) => SCENARIO_SLICE[s] || null;
const shapeKey = (r) => [r.shape.type, r.shape.encoding || "", r.shape.size ?? "", r.shape.size_unit].join(":");
function shapeLabel(k) {
  const [type, enc, size, unit] = k.split(":");
  const sz = size === "" ? "size not recorded" : unit === "members" ? `${human(+size)} members` : `${size} B`;
  return [type, enc, sz].filter(Boolean).join(" · ");
}
const shapeOrder = (a, b) => {
  const [ta, ea, sa] = a.split(":"), [tb, eb, sb] = b.split(":");
  return ta.localeCompare(tb) || ea.localeCompare(eb) || (+sa || 0) - (+sb || 0);
};
const mixOrder = (a, b) => { const i = MIX_ORDER.indexOf(a), j = MIX_ORDER.indexOf(b); return (i < 0 ? 99 : i) - (j < 0 ? 99 : j) || a.localeCompare(b); };
// throughput first, then latency, then memory; client ops/s only when the server-side rate is absent
const METRIC_ORDER = ["server_ops", "ops", "p50_ms", "p99_ms", "p999_ms", "bytes_per_key"];
// fields that can vary inside one run besides command, shape and mix; they extend the row label. A cell's
// io-threads is its own (cells[].setup) only in a run whose cells differ in it, which is where the row has to
// say it; the hardware is run-level, in the run's fingerprint
const ROW_DIMS = [
  ["io_threads", "io-threads", (c) => (c.setup || {}).io_threads],
  ["pipeline", "pipeline", (c) => c.pipeline],
  ["clients", "clients", (c) => c.clients],
];

function compact(v, unit) {
  if (v == null) return "missing";
  if (unit === "ms") return v < 1 ? v.toFixed(3) : v < 10 ? v.toFixed(2) : v < 100 ? v.toFixed(1) : Math.round(v).toLocaleString("en-US");
  const a = Math.abs(v);
  if (a >= 1e6) return `${+(v / 1e6).toPrecision(3)}M`;
  if (a >= 1e3) return `${+(v / 1e3).toPrecision(3)}k`;
  return String(+v.toPrecision(3));
}
// the stored value in full: latency to the microsecond, anything else to the unit (or 6 digits below 1000)
function exactNum(v, unit) {
  if (v == null) return "missing";
  if (unit === "ms") return v.toFixed(3);
  return Number.isInteger(v) || Math.abs(v) >= 1000 ? Math.round(v).toLocaleString("en-US") : String(+v.toPrecision(6));
}
// units whose values are whole counts; anything else (%, s, ratio) keeps 3 significant digits
const WHOLE_UNITS = new Set(["ops/s", "B"]);
function exact(v, unit) {
  if (v == null) return "missing";
  if (unit === "ms") return `${v < 1 ? v.toFixed(3) : v.toFixed(2)} ms`;
  const n = WHOLE_UNITS.has(unit) ? Math.round(v) : +v.toPrecision(3);
  return `${n.toLocaleString("en-US", { maximumFractionDigits: 20 })} ${unit}`;
}

// metric labels on the page: the name and unit only
const METRIC_LABEL = { ops: "Throughput (ops/s)", server_ops: "Throughput (ops/s)", avg_ms: "Average latency (ms)",
  p50_ms: "p50 latency (ms)", p95_ms: "p95 latency (ms)", p99_ms: "p99 latency (ms)", p999_ms: "p99.9 latency (ms)",
  bytes_per_key: "Memory per key (B)" };
const mlabel = (m) => METRIC_LABEL[m] || `${DATA.metrics[m].name} (${DATA.metrics[m].unit})`;
// a metric's direction: metrics.json gives it the operator ">" or "<", B being better than A when B <op> A
const higherBetter = (m) => DATA.metrics[m].operator === ">";
// a metric's default bar: [relative %, absolute part, the absolute part's unit] from bars.json; a metric with no
// bar of its own is judged on the relative part alone
const metricBar = (m) => DATA.bars[m] || [2, 0, DATA.metrics[m].unit];
// absolute values for rows and ticks: latency in µs below 1 ms, everything else 3 significant digits
function fmtv(v, unit) {
  if (unit === "ms") return v < 1 ? `${+(v * 1000).toPrecision(3)} µs` : `${+v.toPrecision(3)} ms`;
  return compact(v, unit);
}

// ---------- metric tabs (both pages) ----------
// A tab names a metric; the page shows that metric everywhere and keeps the tab in the URL (m=).
const TABS = [["tps", "TPS"], ["p50", "p50"], ["p99", "p99"], ["mem", "memory per key (B)"]];
const parseTab = (q) => (TABS.some(([t]) => t === q.get("m")) ? q.get("m") : "tps");
// the metric a tab shows in these run files: TPS is the server-side rate when any of them has it
function tabMetric(tab, docs) {
  if (tab === "p50") return "p50_ms";
  if (tab === "p99") return "p99_ms";
  if (tab === "mem") return "bytes_per_key";
  return docs.some((d) => d.cells.some((c) => c.metrics.server_ops)) ? "server_ops" : "ops";
}
// One Tab stop (the chosen tab); arrows, Home and End move along the tabs and choose. The page re-renders on a
// choice, so the new bar takes the focus back when the old one had it.
function tabBar(cur, pick) {
  const go = (t) => { tabBar.refocus = true; pick(t); };
  const keys = (e) => {
    const i = TABS.findIndex(([t]) => t === cur);
    const n = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: TABS.length - 1 }[e.key];
    if (n === undefined) return;
    e.preventDefault();
    go(TABS[(n + TABS.length) % TABS.length][0]);
  };
  const bar = h("div", { class: "tabs", role: "tablist", "aria-label": "Metric", "data-ui": "Metric Tabs", onkeydown: keys }, TABS.map(([t, label]) =>
    h("button", { type: "button", role: "tab", class: "tab", "aria-selected": t === cur ? "true" : "false",
      "data-ui": "Metric Tab", "data-ui-of": t, tabindex: t === cur ? "0" : "-1", onclick: () => go(t) }, label)));
  if (tabBar.refocus) {
    tabBar.refocus = false;
    requestAnimationFrame(() => { const b = bar.querySelector('[aria-selected="true"]'); if (b && bar.isConnected) b.focus(); });
  }
  return bar;
}

// ---------- data ----------
// The site holds one vpb-result file per run (SCHEMA.md) and data/manifest.json listing them; a page loads only
// the runs it shows. With --inline every run is in the page.
const DATA = { metrics: {}, bars: {}, runs: [], files: new Map(), series: new Map(), redirects: {} };

// Metric definitions as the pages read them: every metric with an operator. A site published from a version 1
// metrics.json says "better" higher or lower instead, and carries each metric's bar in the definition.
function metricDefs(metrics) {
  const out = {};
  for (const [m, d] of Object.entries(metrics)) {
    const { better, bar, ...kept } = d;
    out[m] = { ...kept, operator: d.operator || (better === "higher" ? ">" : "<") };
  }
  return out;
}
// Compare's default bars: bars.json, or the bars a version 1 metrics.json carries itself.
function defaultBars(bars, metrics) {
  if (bars) return bars;
  return Object.fromEntries(Object.entries(metrics).filter(([, d]) => d.bar).map(([m, d]) => [m, d.bar]));
}

// The site writes the files under data/ gzipped (site.py), so each one is fetched as <name>.gz and inflated
// here: with the browser's own DecompressionStream, or with inflate.js on a browser that has none (Chrome
// before 80, Firefox before 113, Safari before 16.4). A host that serves a .gz with Content-Encoding: gzip has
// the browser inflate it on the way in, and the bytes arrive as the JSON itself: the gzip magic says which.
async function gunzipText(buf) {
  const b = new Uint8Array(buf);
  if (!(b[0] === 0x1f && b[1] === 0x8b)) return new TextDecoder().decode(b);
  if (typeof DecompressionStream === "function")
    return new Response(new Blob([b]).stream().pipeThrough(new DecompressionStream("gzip"))).text();
  return new TextDecoder().decode(inflateGzip(b));
}
// one of the site's own data files, named by its plain .json path; errors name that path, which is the one a
// link, the manifest and SCHEMA.md give
async function fetchData(path) {
  const r = await fetch(path + ".gz");
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
  return JSON.parse(await gunzipText(await r.arrayBuffer()));
}
// a plain JSON file: the site's small top-level files, and a run's series file in the results repo
async function fetchJson(url, name) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${name || url}: HTTP ${r.status}`);
  return r.json();
}

function manifestEntry(doc) {
  const run = doc.run, fp = run.fingerprint;
  return { id: run.id, file: `${run.id}.json`, series_file: run.series_file || null, series_url: null, data_set: run.data_set,
    session_id: run.session_id || null, families: [...new Set(doc.cells.map((c) => c.family))].sort(),
    mixes: [...new Set(doc.cells.map((c) => c.mix))].sort(), build: run.build, started: run.started, cells: doc.cells.length,
    cell_ids: doc.cells.reduce((o, c) => { ((o[c.family] ||= {})[c.mix] ||= []).push(c.id); return o; }, {}),
    fingerprint: { hash: fp.hash, io_threads: fp.io_threads, cores: fp.cores, server: fp.server.instance_type,
      client: fp.client.instance_type, network_path: fp.network_path } };
}

async function load() {
  const inline = [...document.querySelectorAll("script.vpb-run")];
  let spec;
  if (inline.length) {
    for (const s of inline) {
      const d = withReps(JSON.parse(s.textContent));
      DATA.files.set(d.run.id, Promise.resolve(d));
      DATA.runs.push(manifestEntry(d));
    }
    const defs = JSON.parse(document.getElementById("vpb-metrics").textContent).metrics;
    const barsTag = document.getElementById("vpb-bars");
    DATA.metrics = metricDefs(defs);
    DATA.bars = defaultBars(barsTag ? JSON.parse(barsTag.textContent).bars : null, defs);
    spec = JSON.parse(document.getElementById("vpb-fingerprint-fields").textContent);
    const moved = document.getElementById("vpb-redirects");
    DATA.redirects = moved ? JSON.parse(moved.textContent) : {};
  } else {
    const [manifest, metrics] = await Promise.all([fetchData("data/manifest.json"), fetchJson("metrics.json")]);
    // a site published before the bars moved out of metrics.json has no bars.json
    const bars = await fetch("bars.json").then((r) => (r.ok ? r.json() : null), () => null);
    DATA.runs = manifest.runs;
    DATA.redirects = manifest.redirects || {};
    DATA.metrics = metricDefs(metrics.metrics);
    DATA.bars = defaultBars(bars && bars.bars, metrics.metrics);
    spec = await fetchJson("fingerprint-fields.json");
  }
  if (spec.schema !== "vpb-fingerprint-fields/4") throw new Error(`unknown fingerprint spec ${spec.schema}`);
  FP.fields = spec.fields;
}

// A run file's cells name their reps "reps"; a file written before the rename names them "runs": read both.
function withReps(d) {
  for (const c of d.cells || []) if (!c.reps && c.runs) { c.reps = c.runs; delete c.runs; }
  return d;
}
// one run file, fetched once; a failed fetch is forgotten, so the next render tries again
function getRun(id) {
  if (!DATA.files.has(id)) {
    const e = entry(id);
    if (!e) return Promise.reject(new Error(`run ${id} is not in the manifest`));
    const p = fetchData(`data/${e.file}`).then((d) => {
      if (d.schema !== "vpb-result") throw new Error(`${e.file}: unknown schema ${d.schema}`);
      return withReps(d);
    });
    p.catch(() => DATA.files.delete(id));
    DATA.files.set(id, p);
  }
  return DATA.files.get(id);
}
// One run with its reps' per-second series: a run file names its series file (SCHEMA.md, series_file.py) and
// only the time charts need it, so it is fetched here and not by getRun. A run whose series are in the file
// itself, which is every run of an inlined page and every file written before the split, needs no fetch.
function getSeries(id) {
  if (!DATA.series.has(id)) {
    const p = getRun(id).then((d) => {
      const e = entry(id) || {};
      const name = (d.run && d.run.series_file) || e.series_file;
      if (!name || d.cells.some((c) => c.reps.some((r) => r.series && r.series !== true))) return d;
      // off the site and in the results repo (site.py --series-source raw): plain JSON, gzipped in transit
      const get = e.series_url ? fetchJson(e.series_url, name) : fetchData(`data/${name}`);
      return get.then((s) => {
        if (s.schema !== "vpb-series") throw new Error(`${name}: unknown schema ${s.schema}`);
        for (const c of d.cells) for (const r of c.reps) if (r.series === true) r.series = ((s.cells || {})[c.id] || {})[String(r.rep)] || null;
        return d;
      });
    });
    p.catch(() => DATA.series.delete(id));
    DATA.series.set(id, p);
  }
  return DATA.series.get(id);
}
// what a page shows when its run files did not load: the error and a retry
function loadError(e, retry) {
  return h("div", { class: "error", role: "alert", "data-ui": "Load Error" }, h("p", {}, `A run file did not load: ${e.message}`),
    h("button", { type: "button", class: "copy", onclick: retry }, "Retry"));
}

// newest first; times carry their own zone offsets, so compare them as instants
const when = (t) => Date.parse(t || "") || 0;
const newest = (a, b) => when(b.started) - when(a.started) || when(b.build.time) - when(a.build.time) || a.id.localeCompare(b.id);
const families = () => [...new Set(DATA.runs.flatMap((r) => r.families))].sort((a, b) => (a === "set commands" ? -1 : b === "set commands" ? 1 : a.localeCompare(b)));
const runsOf = (f) => DATA.runs.filter((r) => !f || r.families.includes(f)).sort(newest);
// runs by id and by commit, rebuilt when the run list grows
const IDX = { n: -1, id: new Map(), sha: new Map() };
function index() {
  if (IDX.n !== DATA.runs.length) {
    IDX.n = DATA.runs.length;
    IDX.id = new Map(DATA.runs.map((r) => [r.id, r]));
    IDX.sha = new Map();
    for (const r of DATA.runs) IDX.sha.set(r.build.sha, [...(IDX.sha.get(r.build.sha) || []), r]);
  }
  return IDX;
}
const entry = (id) => index().id.get(id);
// a run without its branch: commit, start, plus the setup facts (or its data set) that tell it apart from runs of
// the same commit
function runShort(e) {
  const base = `${e.build.sha.slice(0, 9)}${e.started ? ` · ${e.started.slice(0, 10)}` : ""}`;
  const twins = index().sha.get(e.build.sha).filter((r) => r.id !== e.id && r.families.join() === e.families.join());
  if (!twins.length) return base;
  const keys = [["io_threads", "io-threads"], ["cores", "cores"], ["server", "server"], ["client", "client"], ["network_path", ""]]
    .filter(([k]) => twins.some((t) => t.fingerprint[k] !== e.fingerprint[k]));
  const setSplit = twins.some((t) => t.data_set !== e.data_set);
  const tell = (r) => [...keys.map(([k, n]) => `${n} ${r.fingerprint[k] ?? "not recorded"}`.trim()), ...(setSplit ? [r.data_set] : [])].join(", ");
  const mine = tell(e);
  // a twin told the same way (two runs of one data set) adds the fingerprint
  return `${base} · ${!mine ? e.fingerprint.hash.slice(0, 8) : twins.some((t) => tell(t) === mine) ? `${mine} · ${e.fingerprint.hash.slice(0, 8)}` : mine}`;
}
// a run's label: branch, commit, start and what tells it apart from its commit's other runs
const runLabel = (e) => `${e.build.ref} · ${runShort(e)}`;

// ---------- links ----------
// A run id is <date>-<data set and branch words>-<commit, 9 hex>-<fingerprint, 8 hex>. A link to an id that is no
// longer published opens the run of the same date, commit and fingerprint whose words hold the link's words in
// order, the one with the fewest other words first, then by id; the page says which run it opened.
const RUN_ID = /^(\d{4}-\d\d-\d\d)-(.+)-([0-9a-f]{9})-([0-9a-f]{8})$/;
const inOrder = (xs, ys) => { let i = 0; for (const y of ys) if (i < xs.length && xs[i] === y) i++; return i === xs.length; };
function resolveRun(id) {
  if (!id) return { id: null };
  if (entry(id)) return { id };
  // a run joined into another (one run per session): the redirect map names where it went, and its cell
  const moved = DATA.redirects[id];
  if (moved && entry(moved.run)) return { id: moved.run, cell: moved.cell,
    note: `The link's run ${id} is now part of run ${moved.run}${moved.cell ? `, as its cell ${moved.cell}` : ""}.` };
  const m = RUN_ID.exec(id);
  const cands = !m ? [] : DATA.runs.map((r) => [r, RUN_ID.exec(r.id)])
    .filter(([, n]) => n && n[1] === m[1] && n[3] === m[3] && n[4] === m[4]).map(([r, n]) => [r, n[2].split("-")]);
  const close = cands.filter(([, w]) => inOrder(m[2].split("-"), w));
  const pick = (close.length ? close : cands).sort(([a, x], [b, y]) => x.length - y.length || a.id.localeCompare(b.id))[0];
  if (!pick) return { id: null, note: `The link's run ${id} is not in the published data.` };
  return { id: pick[0].id, note: `The link's run ${id} is published as ${pick[0].id}, the run of the same commit and fingerprint.` };
}
// A build key with a shortened commit (7 hex or more) names the one published commit it starts. A key whose
// repository holds no such commit falls back to the commit alone, so a link made when a fork commit was
// published under another repository still opens that build.
function resolveBuild(key) {
  const m = /^([\w.-]+\/[\w.-]+)@([0-9a-f]{7,40})$/.exec(key || "");
  if (!m) return null;
  const keysOf = (f) => [...new Set(DATA.runs.filter(f).map((r) => `${r.build.repo}@${r.build.sha}`))];
  const named = keysOf((r) => r.build.repo === m[1] && r.build.sha.startsWith(m[2]));
  if (named.length) return named.length === 1 ? named[0] : null;
  const anyRepo = keysOf((r) => r.build.sha.startsWith(m[2]));
  return anyRepo.length === 1 ? anyRepo[0] : null;
}
const noticeBlock = (notes) => (notes.length ? h("div", { class: "notice", role: "status", "data-ui": "Notice Block" }, notes.map((n) => h("p", {}, n))) : null);

// ---------- run pickers ----------
// A run picker is four type-to-filter lists: repository, then the scenarios with runs in it, then the branches of
// it with runs of that scenario, then those runs. items: [{ repo, scenario, branch, value, label, hint, search }],
// newest first. Each level lists only what the levels above it leave.
const LEVELS = [["repo", "repos"], ["scenario", "scenarios"], ["branch", "branches"]];
function cascade(items, value) {
  const at = items.find((i) => i.value === value) || items[0];
  const out = { value: at ? at.value : null, runs: [] };
  let xs = items;
  for (const [k, ks] of LEVELS) {
    const n = new Map();
    for (const x of xs) n.set(x[k], (n.get(x[k]) || 0) + 1);
    out[k] = at ? at[k] : null;
    out[ks] = [...n].map(([v, c]) => ({ value: v, label: v, hint: `${c} ${c === 1 ? "choice" : "choices"}` }));
    xs = xs.filter((x) => at && x[k] === at[k]);
  }
  out.runs = xs;
  return out;
}
// The item a pick at one level lands on: the newest that matches the levels above it and the picked value, keeping
// each level below at its current value while that still has runs, else taking the newest there.
function landOn(items, cur, level, value) {
  const i = LEVELS.findIndex(([k]) => k === level);
  let xs = items.filter((x) => LEVELS.slice(0, i).every(([k]) => x[k] === cur[k]) && x[level] === value);
  for (const [k] of LEVELS.slice(i + 1)) { const keep = xs.filter((x) => x[k] === cur[k]); if (keep.length) xs = keep; }
  return xs[0];
}
// every word typed must appear in the option's label, hint or search text
function filterOptions(opts, q) {
  const words = (q || "").toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return opts;
  return opts.filter((o) => { const t = `${o.label} ${o.hint || ""} ${o.search || ""}`.toLowerCase(); return words.every((w) => t.includes(w)); });
}
// A combobox (the WAI-ARIA pattern, list autocomplete): typing narrows the list, Down and Up move, Enter picks,
// Escape closes and restores the choice. The list shows the first COMBO_MAX matches and says how many more.
const COMBO_MAX = 100;
let comboSeq = 0;
function combobox(label, onpick) {
  const id = `combo${++comboSeq}`;
  const input = h("input", { type: "text", id: `${id}-in`, class: "combo-in", role: "combobox", "aria-autocomplete": "list",
    "aria-expanded": "false", "aria-controls": `${id}-list`, autocomplete: "off", spellcheck: "false", "data-ui": "Picker Input" });
  const list = h("ul", { id: `${id}-list`, role: "listbox", class: "combo-list", "aria-label": label, hidden: true, "data-ui": "Picker List" });
  const status = h("div", { class: "combo-status", "aria-live": "polite", "data-ui": "Picker Status" });
  const toggle = h("button", { type: "button", class: "combo-btn", tabindex: "-1", "aria-label": `Show ${label} choices`, "data-ui": "Picker Toggle" }, "\u25be");
  const el = h("div", { class: "control combo", "data-ui": "Picker Level", "data-ui-of": label }, h("label", { for: input.id }, label), h("div", { class: "combo-box" }, input, toggle), list, status);
  let opts = [], cur = null, shown = [], active = -1;
  const text = () => { const o = opts.find((x) => x.value === cur); return o ? o.label : ""; };
  const mark = () => {
    [...list.children].forEach((li, i) => li.classList.toggle("active", i === active));
    if (active >= 0 && list.children[active]) {
      input.setAttribute("aria-activedescendant", list.children[active].id);
      list.children[active].scrollIntoView({ block: "nearest" });
    } else input.removeAttribute("aria-activedescendant");
  };
  const draw = (q) => {
    const all = filterOptions(opts, q);
    shown = all.slice(0, COMBO_MAX);
    active = Math.max(0, shown.findIndex((o) => o.value === cur));
    if (!shown.length) active = -1;
    list.replaceChildren(...shown.map((o, i) => h("li", { id: `${id}-o${i}`, role: "option", "aria-selected": o.value === cur ? "true" : "false",
      "data-ui": "Picker Option", "data-ui-of": String(o.value),
      onmousedown: (e) => { e.preventDefault(); pick(o); } }, h("span", { class: "combo-label" }, o.label), o.hint ? h("span", { class: "combo-hint" }, o.hint) : null)));
    status.textContent = !all.length ? "No match" : all.length > shown.length ? `${all.length - shown.length} more: type to narrow` : "";
    mark();
  };
  const open = (q) => { list.hidden = false; status.hidden = false; input.setAttribute("aria-expanded", "true"); draw(q); };
  const close = () => {
    list.hidden = true; status.hidden = true; input.setAttribute("aria-expanded", "false"); input.removeAttribute("aria-activedescendant");
    input.value = text();
  };
  const pick = (o) => { const changed = o.value !== cur; cur = o.value; close(); if (changed) onpick(o.value); };
  const move = (d) => { if (!shown.length) return; active = Math.min(shown.length - 1, Math.max(0, active + d)); mark(); };
  input.addEventListener("input", () => open(input.value));
  input.addEventListener("click", () => { if (list.hidden) { input.select(); open(""); } });
  input.addEventListener("blur", close);
  input.addEventListener("keydown", (e) => {
    const isOpen = !list.hidden;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!isOpen) open(e.altKey || input.value === text() ? "" : input.value);
      else if (e.altKey && e.key === "ArrowUp") close();
      else move(e.key === "ArrowDown" ? 1 : -1);
    } else if (e.key === "PageDown" || e.key === "PageUp") { if (isOpen) { e.preventDefault(); move(e.key === "PageDown" ? 10 : -10); } }
    else if (e.key === "Enter") { if (isOpen && shown[active]) { e.preventDefault(); pick(shown[active]); } }
    else if (e.key === "Escape") { if (isOpen) { e.preventDefault(); e.stopPropagation(); close(); } else if (input.value !== text()) input.value = text(); }
  });
  toggle.addEventListener("mousedown", (e) => { e.preventDefault(); if (list.hidden) { input.focus(); open(""); } else close(); });
  close();
  return { el, input, set(options, value) {
    opts = options; cur = value;
    if (document.activeElement !== input) input.value = text();
    input.title = text();
    if (!list.hidden) draw(input.value === text() ? "" : input.value);
  } };
}
// one side's four combo boxes in a container, wired to a pick of an item value
// last: what the bottom level picks, which is what the page's items are -- a run on Single run, a build on
// Compare, where a side is a build and no run is a choice of its own.
function runPicker(box, name, onpick, last = "run") {
  let items = [], cur = {};
  const lab = (x) => (name ? `${name} ${x}` : x[0].toUpperCase() + x.slice(1));
  const level = (k, label) => combobox(lab(label), (v) => onpick(landOn(items, cur, k, v).value));
  const repo = level("repo", "repository"), scenario = level("scenario", "scenario"), branch = level("branch", "branch");
  scenario.el.classList.add("combo-scenario");
  const run = combobox(lab(last), onpick);
  run.el.classList.add("combo-run");
  box.prepend(repo.el, scenario.el, branch.el, run.el);
  return { set(all, value) {
    items = all;
    cur = cascade(items, value);
    repo.set(cur.repos, cur.repo);
    scenario.set(cur.scenarios, cur.scenario);
    branch.set(cur.branches, cur.branch);
    run.set(cur.runs, cur.value);
  } };
}

// ---------- sessions ----------
// A session is the reps one sitting of the harness made back to back on one host pair. Their pair ids share
// everything before the rep's own number: u213r1 is session u213, run.g3.5 is run.g3, and a rerun keeps its
// attempt (run.g3.5.a2 is run.g3.a2). Reps without a pair id are one unnamed session. Single run and History
// show one session's reps of a cell and name it (cellView); Compare reads a build's whole result and pools
// every rep of the cell (pooledView), where a session is no part of what it reads.
const SESSION = /^(.*?)(?:r\d+|\.\d+)(\.a\d+)?$/;
function sessionOf(pair) {
  if (pair == null) return null;
  const m = SESSION.exec(pair);
  return m ? m[1] + (m[2] || "") : pair;
}
// a cell's sessions, in the order of each one's first rep
function cellSessions(cell) {
  const first = new Map();
  for (const r of cell.reps) {
    const s = sessionOf(r.pair), t = when(r.t);
    if (!first.has(s) || t < first.get(s)) first.set(s, t);
  }
  return [...first].sort((a, b) => a[1] - b[1] || String(a[0]).localeCompare(String(b[0]))).map(([s]) => s);
}
// median, min, max, mean, standard deviation (population, as cells.py) and CV (std dev / mean) of some values
function stats(vs) {
  if (!vs.length) return null;
  const mean = vs.reduce((a, b) => a + b, 0) / vs.length;
  const sd = Math.sqrt(vs.reduce((a, b) => a + (b - mean) ** 2, 0) / vs.length);
  return { median: median(vs), min: Math.min(...vs), max: Math.max(...vs), mean, sd, cv: vs.length > 1 && mean ? sd / mean : null };
}
const CV_TEXT = "CV: coefficient of variation = std dev / mean \u00d7 100";

// Every rep the given readings hold of one cell, per metric, with the session and the run file each rep came
// from, beside the run files' own stored summary of the metric. A reading is { cell, run (its run file's id) }:
// one on Single run and History, and on Compare every run file of a build that holds the cell, since a result
// is all of them.
function metricReps(readings) {
  const list = [].concat(readings);
  const names = new Set(list.flatMap(({ cell: c }) => [...Object.keys(c.metrics || {}),
    ...(c.reps || []).flatMap((r) => Object.keys(r).filter((k) => !REP_KEYS.has(k)))]));
  const out = new Map();
  for (const m of names) {
    const all = [];
    for (const { cell: c, run } of list) {
      for (const r of c.reps || []) {
        if (m in r) all.push({ v: r[m], p: r.pair, s: sessionOf(r.pair), t: r.t, ok: r.ok, why: r.why, rep: r.rep, f: run ?? null });
      }
    }
    out.set(m, { all, stored: list.map(({ cell: c }) => (c.metrics || {})[m]).find(Boolean) || null,
      missing: list.map(({ cell: c }) => c.missing).find(Boolean) || null });
  }
  return out;
}
// the summary of the reps of one view that count: their median, range, mean, std dev and CV
const repStats = (xs) => stats(xs.filter((x) => ok(x)).map((x) => x.v));
const spreadOf = (st) => ({ min: st.min, max: st.max, cv: st.cv, mean: st.mean, sd: st.sd });

// The view of one cell: per metric the reps of one session (want, else the cell's first) and their summary, the
// shape the panels and comparisons read, plus every session's summary and, when there are several, the pooled one.
// A metric with no reps keeps the run file's stored summary.
function cellView(cell, want) {
  const sessions = cellSessions(cell);
  const session = sessions.includes(want) ? want : sessions.length ? sessions[0] : null;
  const by = {};
  for (const [m, { all, stored, missing }] of metricReps({ cell })) {
    if (!all.length) {
      by[m] = { metric: m, value: stored ? stored.median : null, n: 0,
        spread: stored ? { min: stored.min, max: stored.max, cv: stored.cv } : null, reps: [],
        session: null, sessions: [], pooled: null, missing: stored ? null : missing || "not measured" };
      continue;
    }
    const reps = all.filter((x) => x.s === session), st = repStats(reps);
    const per = sessions.map((id) => { const xs = all.filter((x) => x.s === id); return { id, n: xs.filter((x) => ok(x)).length, stats: repStats(xs) }; })
      .filter((x) => x.n);
    const pooled = per.length > 1 ? { n: all.filter((x) => ok(x)).length, sessions: per.length, stats: repStats(all) } : null;
    by[m] = { metric: m, value: st ? st.median : null, n: reps.filter((x) => ok(x)).length,
      spread: st ? spreadOf(st) : null, reps, session, sessions: per, pooled,
      missing: st ? null : missing || "no valid rep in this session" };
  }
  return by;
}
// The view of a BUILD's cell: per metric EVERY rep the build made of that cell, pooled across the readings
// (run files) that hold it, and their summary. The median and the spread are the pool's, so nothing splits a
// result by run file, session or date, and `files` says how many run files the reps came from. A metric no
// reading holds a rep of keeps the stored summary, which is no rep and reads as none.
function pooledView(readings) {
  const list = [].concat(readings);
  const by = {};
  for (const [m, { all, stored, missing }] of metricReps(list)) {
    const st = repStats(all);
    by[m] = { metric: m, value: st ? st.median : stored ? stored.median : null,
      n: all.filter((x) => ok(x)).length,
      spread: st ? spreadOf(st) : stored ? { min: stored.min, max: stored.max, cv: stored.cv } : null,
      reps: all, files: new Set(all.map((x) => x.f)).size || list.length,
      missing: st || stored ? null : missing || "not measured" };
  }
  return by;
}
// the session text of a cell's view: which session it shows, when it ran in several
const sessionText = (r) => (r && r.pooled ? `session ${r.session} (1 of ${r.pooled.sessions}; pooled across all: ${r.pooled.n} reps)` : "");
// what a rep carries that is not a metric value (cells.py REP_KEYS)
const REP_KEYS = new Set(["rep", "pair", "t", "ok", "why", "series", "series_match"]);

// ---------- panels ----------
// Set commands in the scenario's own order, with their written names.
const CMD_NAMES = {
  sadd_existing: "SADD, existing member", sadd_new: "SADD, new member", srem_sadd: "SREM + SADD pair",
  sismember: "SISMEMBER", sismember_expired: "SISMEMBER, expired member", smismember: "SMISMEMBER, 4 members",
  scard: "SCARD", smembers: "SMEMBERS", srandmember: "SRANDMEMBER", spop: "SPOP", smove: "SMOVE, both ways",
  sinter: "SINTER", sintercard: "SINTERCARD", sinterstore: "SINTERSTORE", sunion: "SUNION", sunionstore: "SUNIONSTORE",
  sdiff: "SDIFF", sdiffstore: "SDIFFSTORE", sscan: "SSCAN COUNT 10", saddex_new: "SADDEX, new member",
  saddex_existing: "SADDEX, existing member", sexpire: "SEXPIRE", spexpire: "SPEXPIRE", sexpireat: "SEXPIREAT",
  spexpireat: "SPEXPIREAT", spersist_sexpire: "SPERSIST + SEXPIRE pair", sttl: "STTL", spttl: "SPTTL",
  sexpiretime: "SEXPIRETIME", spexpiretime: "SPEXPIRETIME",
};
const CMD_ORDER = Object.keys(CMD_NAMES);
const rowCommand = (row) => row.split(" · ")[0];
const panelName = (row) => {
  const [cmd, ...rest] = row.split(" · ");
  return [CMD_NAMES[cmd] || cmd.toUpperCase(), ...rest].join(" · ");
};
function panelOrder(a, b) {
  const i = CMD_ORDER.indexOf(rowCommand(a)), j = CMD_ORDER.indexOf(rowCommand(b));
  return (i < 0 ? 999 : i) - (j < 0 ? 999 : j) || a.localeCompare(b, "en", { numeric: true });
}
// Set shapes in the report's order; other scenarios fall back to type, encoding, size.
const SHAPE_ORDER = ["set:listpack:16:members", "set:listpack:128:members", "set:intset:512:members", "set:hashtable:100000:members"];
const SHAPE_SHORT = { "set:listpack:16:members": "listpack 16", "set:listpack:128:members": "listpack 128",
  "set:intset:512:members": "intset 512", "set:hashtable:100000:members": "hashtable 100k" };
const shapeShort = (k) => SHAPE_SHORT[k] || shapeLabel(k);
function panelShapeOrder(a, b) {
  const i = SHAPE_ORDER.indexOf(a), j = SHAPE_ORDER.indexOf(b);
  if (i >= 0 || j >= 0) return (i < 0 ? 99 : i) - (j < 0 ? 99 : j);
  return shapeOrder(a, b);
}
const mixShort = (m) => (m === "all" ? "all" : MIX_LABEL[m] || m);

// ratio steps for ticks on the symmetric log scale; each tick is labelled with its absolute value
const RATIOS = [1.05, 1.1, 1.25, 1.5, 2, 3, 5, 10, 30, 100, 300, 1000, 3000, 1e4, 3e4, 1e5];

function words(metric) {
  const u = DATA.metrics[metric].unit;
  if (u === "ops/s") return { worse: "slower", better: "faster" };
  if (u === "ms") return { worse: "higher latency", better: "lower latency" };
  return { worse: "more memory", better: "less memory" };
}

function strip(r) {
  if (!r) return h("p", { class: "note", "data-ui": "Empty Note" }, "No measurements to plot.");
  const vals = r.reps.filter((x) => x.v != null);
  if (!vals.length) return null;
  const md = DATA.metrics[r.metric];
  let lo = Math.min(...vals.map((x) => x.v)), hi = Math.max(...vals.map((x) => x.v));
  const pad = (hi - lo) * 0.08 || Math.abs(hi) * 0.02 || 1;
  lo -= pad; hi += pad;
  const W = 760, L = 20, R = 20, H = 74, y = 24;
  const x = (v) => L + (v - lo) / (hi - lo) * (W - L - R);
  const kids = vals.map((v, j) => svg("circle", { class: ok(v) ? "dot" : "dot bad", cx: x(v.v), cy: y + ((j % 3) - 1) * 5, r: 3.4 },
    svg("title", {}, `${exact(v.v, md.unit)}${v.p ? " · pair " + v.p : ""}${ok(v) ? "" : " · invalid: " + v.why}`)));
  if (r.value != null) kids.push(svg("line", { class: "med", x1: x(r.value), x2: x(r.value), y1: y - 14, y2: y + 14 }, svg("title", {}, `median ${exact(r.value, md.unit)}`)));
  const sp = r.spread;
  const b0 = sp && Math.max(lo, sp.mean - sp.sd), b1 = sp && Math.min(hi, sp.mean + sp.sd);
  if (sp && sp.sd) kids.push(svg("rect", { class: "sdband", x: x(b0), y: y - 3, width: Math.max(1, x(b1) - x(b0)), height: 6 },
    svg("title", {}, `\u00b11 std dev: ${exact(sp.mean - sp.sd, md.unit)} to ${exact(sp.mean + sp.sd, md.unit)}`)));
  kids.push(svg("line", { class: "axis", x1: L, x2: W - R, y1: y + 20, y2: y + 20 }));
  for (const t of niceTicks(lo, hi, 6)) {
    kids.push(svg("line", { class: "axis", x1: x(t), x2: x(t), y1: y + 20, y2: y + 24 }));
    kids.push(svg("text", { class: "tick", x: x(t), y: y + 36, "text-anchor": "middle" }, compact(t, md.unit)));
  }
  kids.push(svg("text", { class: "tick", x: W - R, y: H - 2, "text-anchor": "end" }, mlabel(r.metric)));
  return h("figure", { style: "margin: 16px 0 0", "data-ui": "Rep Strip" },
    svg("svg", { class: "strip", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `${mlabel(r.metric)} of each rep` }, kids),
    h("figcaption", { class: "note", "data-ui": "Rep Strip Caption" }, `● rep  ○ invalid rep  | median  ▬ \u00b11 std dev${sessionText(r) ? ` · ${sessionText(r)}` : ""}`));
}
function niceTicks(lo, hi, n) {
  const span = hi - lo, mag = 10 ** Math.floor(Math.log10(span / n));
  const step = [1, 2, 2.5, 5, 10].map((s) => s * mag).find((s) => span / s <= n) || mag * 10;
  const out = [];
  for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) out.push(+t.toPrecision(12));
  return out;
}

// Every rep of a cell with each metric's value. `reps` are a cell's own reps, or, where a result is pooled from
// several run files, all of their reps with the run file each came from under `f`: then the table names that
// file in a column of its own, so a reader sees which files the median is over.
function repsTable(reps, ms) {
  if (!reps.length) return h("p", { class: "note", "data-ui": "Empty Note" }, "No reps.");
  const files = [...new Set(reps.map((r) => r.f).filter(Boolean))];
  const rows = reps.map((r) => h("tr", {}, h("th", { scope: "row" }, r.rep), h("td", {}, r.pair || ""),
    h("td", {}, sessionOf(r.pair) ?? ""), files.length > 1 ? h("td", { class: "mono" }, r.f || "") : null,
    ms.map((m) => h("td", { class: "num" }, r[m] == null ? "" : compact(r[m], DATA.metrics[m].unit))),
    h("td", {}, r.ok ? "" : `invalid: ${r.why}`)));
  return h("details", { open: reps.length <= 12, style: "margin-top: 16px", "data-ui": "Reps Table" }, h("summary", {}, `Reps (${reps.length})`),
    h("div", { class: "scroll" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Rep"), h("th", { scope: "col" }, "Pair"), h("th", { scope: "col" }, "Session"),
        files.length > 1 ? h("th", { scope: "col" }, "Run file") : null,
        ms.map((m) => h("th", { scope: "col", class: "num" }, mlabel(m))), h("th", { scope: "col" }, "Note"))),
      h("tbody", {}, rows))));
}

// how to rerun a run: its harness, build and config, and the one command
// how to rerun a cell's run, with the cell's config
function reproBlock(run, cell) {
  const status = h("span", { class: "status", role: "status" });
  const hs = run.harness, b = run.build, cf = cellConfig(run, cell);
  const cmd = run.reproduce || "";
  const pre = h("pre", { "data-ui": "Rerun Command" }, cmd || "No rerun command was recorded with this run.");
  const copy = h("button", { type: "button", class: "copy", "data-ui": "Copy Command Button", onclick: async () => {
    try { await navigator.clipboard.writeText(cmd); status.textContent = " copied"; }
    catch { const sel = getSelection(), rg = document.createRange(); rg.selectNodeContents(pre); sel.removeAllRanges(); sel.addRange(rg); status.textContent = " selected: press Ctrl+C or \u2318C"; }
  } }, "Copy the command");
  return h("div", { class: "repro", "data-ui": "Rerun Block" },
    h("dl", { class: "kv" },
      h("dt", {}, "Harness"), h("dd", {}, h("a", { href: `https://github.com/${hs.repo}` }, hs.repo), ` at ${hs.sha || "not recorded"}`),
      h("dt", {}, "Build"), h("dd", {}, h("a", { href: `https://github.com/${b.repo}` }, b.repo), ` at ${b.sha} (${b.ref})`),
      h("dt", {}, "Config"), h("dd", {}, cf.path || "inline, below")),
    h("div", { class: "note" }, "Command"), pre, cmd && copy, status,
    cf.inline ? h("details", {}, h("summary", { class: "note" }, "Config"), h("pre", {}, JSON.stringify(cf.inline, null, 2))) : null);
}

// ---------- benchmark fingerprint ----------
// Field spec: fingerprint-fields.json (vpb-fingerprint-fields/4, fingerprint v6): every field and its path in the
// run. The run file carries the hash (sha256 over the canonical JSON of {field: value}); a null field is not
// recorded.
const FP = { fields: [] };
const getPath = (r, path) => path.split(".").reduce((o, k) => (o == null ? undefined : o[k]), r);
function canonical(v) {
  if (Array.isArray(v)) return `[${v.map(canonical).join(",")}]`;
  if (v && typeof v === "object") return `{${Object.keys(v).sort().map((k) => `${JSON.stringify(k)}:${canonical(v[k])}`).join(",")}}`;
  return JSON.stringify(v);
}
function fingerprint(run) {
  const fields = FP.fields.map((f) => ({ ...f, value: getPath(run, f.path) ?? undefined }));
  return { fields, hash: run.fingerprint.hash, values: Object.fromEntries(fields.map((f) => [f.field, f.value])) };
}
const fieldName = (f) => f.replace(/_/g, " ").replace(/\bcpu\b/g, "CPU").replace(/\bos\b/, "OS").replace(/\bnic\b/, "NIC");
function fieldValue(v) {
  if (v === undefined) return h("span", { class: "nr" }, "not recorded");
  if (!Array.isArray(v)) return h("span", { class: "mono" }, typeof v === "string" ? v : typeof v === "object" ? readableJson(v) : canonical(v));
  if (v.length <= 6) return h("span", { class: "mono" }, v.map((x) => (typeof x === "string" ? x : canonical(x))).join(", "));
  return h("details", {}, h("summary", {}, `${v.length} values`), h("div", { class: "mono" }, v.map((x) => (typeof x === "string" ? x : canonical(x))).join(", ")));
}
function copyButton(text, label) {
  const status = h("span", { class: "status", role: "status" });
  return [h("button", { type: "button", class: "copy", "data-ui": "Copy Fingerprint Button", onclick: async () => {
    try { await navigator.clipboard.writeText(text); status.textContent = " copied"; } catch { status.textContent = ` ${text}`; }
  } }, label), status];
}
// one line: name, short hash (full on hover), copy, and the button that opens the fields drawer
function fingerprintLine(fp, name) {
  return h("div", { class: "fp", "data-ui": "Fingerprint Line", "data-ui-of": name || "Benchmark Fingerprint" },
    h("span", { class: "fp-name" }, name || "Benchmark Fingerprint"),
    h("code", { class: "fp-hash", title: fp.hash, "data-ui": "Fingerprint Hash" }, fp.hash.slice(0, 12)),
    copyButton(fp.hash, "Copy"),
    h("button", { type: "button", class: "copy", "data-ui": "Fingerprint Fields Button",
      onclick: () => openDrawer(fp, name || "Benchmark Fingerprint") }, "Fields"));
}
function fieldsTable(rows, group) {
  return h("table", { class: "fptable", "data-ui": "Fingerprint Fields Table", "data-ui-of": group },
    h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Field"), h("th", { scope: "col" }, "Value"))),
    h("tbody", {}, rows.map((f) => h("tr", {}, h("th", { scope: "row" }, fieldName(f.field)), h("td", {}, fieldValue(f.value))))));
}
let drawerOpener = null;
function openDrawer(fp, title) {
  const d = document.getElementById("drawer");
  drawerOpener = document.activeElement;
  const groups = [...new Set(fp.fields.map((f) => f.group))];
  const missing = fp.fields.filter((f) => f.value === undefined);
  // replaceChildren takes nodes, not arrays of them: flatten the groups first
  d.replaceChildren(...[
    h("div", { class: "drawer-head" }, h("h2", { id: "drawer-title", "data-ui": "Drawer Title" }, title),
      h("button", { type: "button", class: "copy", "data-ui": "Drawer Close Button", onclick: closeDrawer, "aria-label": "Close" }, "Close")),
    h("p", {}, h("code", { class: "fp-full", "data-ui": "Drawer Full Hash" }, fp.hash)),
    groups.map((g) => {
      const rows = fp.fields.filter((f) => f.group === g && f.value !== undefined);
      return rows.length ? [h("h3", { "data-ui": "Drawer Group Heading", "data-ui-of": g }, g[0].toUpperCase() + g.slice(1)), fieldsTable(rows, g)] : null;
    }),
    missing.length ? [h("h3", { "data-ui": "Drawer Group Heading", "data-ui-of": "Not recorded" }, "Not recorded"),
      h("p", { class: "note", "data-ui": "Fingerprint Not Recorded" }, missing.map((f) => fieldName(f.field)).join(", "))] : null,
    h("h3", { "data-ui": "Drawer Group Heading", "data-ui-of": "Hashed JSON" }, "Hashed JSON"),
    h("pre", { class: "mono raw fp-json", "data-ui": "Fingerprint Hashed JSON" }, canonical(Object.fromEntries(fp.fields.map((f) => [f.field, f.value ?? null]))))].flat(Infinity).filter(Boolean));
  d.setAttribute("aria-modal", "true");
  d.setAttribute("aria-labelledby", "drawer-title");
  d.hidden = false;
  d.querySelector("button").focus();
}
// closing gives the focus back to the button that opened the drawer
function closeDrawer() {
  const d = document.getElementById("drawer");
  if (!d || d.hidden) return;
  d.hidden = true;
  if (drawerOpener && drawerOpener.isConnected) drawerOpener.focus();
  drawerOpener = null;
}
// while the drawer is open, Escape closes it and Tab stays inside it
addEventListener("keydown", (e) => {
  const d = document.getElementById("drawer");
  if (!d || d.hidden) return;
  if (e.key === "Escape") { closeDrawer(); return; }
  if (e.key !== "Tab") return;
  const f = [...d.querySelectorAll("button, a[href], summary")];
  if (!f.length) return;
  const i = f.indexOf(document.activeElement);
  if (i < 0 || (e.shiftKey && i === 0) || (!e.shiftKey && i === f.length - 1)) { e.preventDefault(); f[e.shiftKey ? f.length - 1 : 0].focus(); }
});
// ---------- A against B, key by key ----------
// a value's leaves as [path, text, value]: objects by key, arrays of objects by index, any other array as one list
function leaves(v, path = "", out = []) {
  const deep = v && typeof v === "object" && Object.keys(v).length && !(Array.isArray(v) && v.every((x) => x === null || typeof x !== "object"));
  if (!deep) out.push([path, v === undefined || v === null ? undefined : typeof v === "string" ? v
    : Array.isArray(v) ? v.map((x) => (typeof x === "string" ? x : canonical(x))).join(", ") : canonical(v), v]);
  else if (Array.isArray(v)) v.forEach((x, i) => leaves(x, `${path}[${i}]`, out));
  else for (const k of Object.keys(v)) leaves(v[k], path ? `${path}.${k}` : k, out);
  return out;
}
// JSON a reader can follow in a table cell: indented, with every object's keys in sorted order
const sortKeys = (v) => (Array.isArray(v) ? v.map(sortKeys)
  : v && typeof v === "object" ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, sortKeys(v[k])])) : v);
const readableJson = (v) => JSON.stringify(sortKeys(v), null, 2);
// a path's own parents, shortest first: "a.b[0].c" -> ["a", "a.b", "a.b[0]"]
function pathParents(p) {
  const out = [];
  for (let i = 1; i < p.length; i++) if (p[i] === "." || p[i] === "[") out.push(p.slice(0, i));
  return out;
}
// what a path holds under a parent, as keys and indices: "[0].wait_info.field" -> [0, "wait_info", "field"]
function pathSegments(rest) {
  const out = [];
  for (const m of rest.matchAll(/\[(\d+)\]|\.?([^.[\]]+)/g)) out.push(m[1] === undefined ? m[2] : Number(m[1]));
  return out;
}
// the value a set of [segments, value] pairs holds, rebuilt as the objects and arrays their paths name
function rebuild(items) {
  const holder = {};
  for (const [segs, v] of items) {
    if (!segs.length) return v;
    let cur = holder, key = "root";
    for (const s of segs) {
      if (cur[key] === undefined) cur[key] = typeof s === "number" ? [] : {};
      cur = cur[key];
      key = s;
    }
    cur[key] = v;
  }
  return holder.root;
}
// rows of an A/B table: every key either side has, in the order they first appear; a key one side lacks is undefined
function diffRows(a, b) {
  const ma = new Map(a || []), mb = new Map(b || []);
  return [...new Set([...ma.keys(), ...mb.keys()])].map((k) => ({ key: k, a: ma.get(k), b: mb.get(k), same: ma.get(k) === mb.get(k) }));
}
// Rows of a config table: diffRows, with what one side does not record at all collapsed into one row holding it
// as JSON, so no row is ever a descendant of a collapsed row:
//   - an object or list only one side has: one row at the highest path the other side records nothing under (a
//     tiering config's after_populate steps against a config without them), and no rows for its leaves;
//   - the server settings one side passes under custom-server-configs and the other does not record, inside a
//     custom-server-configs both sides have: one row keyed by custom-server-configs itself, holding the keys only
//     that side has. A setting both sides record keeps its own row and is marked when it differs.
// A collapsed row is one key, so the counts and the "Differences only" toggle see it as one.
const CUSTOM_CONFIGS = /^((?:.*\.)?custom-server-configs)\.(.+)$/;
function configDiffRows(a, b) {
  const paths = (xs) => new Map((xs || []).map(([p, , v]) => [p, v]));
  const pa = paths(a), pb = paths(b);
  // every path a side records, and every path it records something under
  const under = (xs) => new Set((xs || []).flatMap(([p]) => [p, ...pathParents(p)]));
  const ua = under(a), ub = under(b);
  const groups = new Map(), seen = new Set();
  const group = (key, kind, side, rest, value) => {
    let g = groups.get(key);
    if (!g) groups.set(key, (g = { key, kind, only: { a: [], b: [] } }));
    g.only[side].push([pathSegments(rest), value]);
    return g;
  };
  const rows = diffRows(a, b).map((r) => {
    if (pa.has(r.key) && pb.has(r.key)) return r;
    const side = pa.has(r.key) ? "a" : "b";
    const q = pathParents(r.key).find((p) => !(side === "a" ? ub : ua).has(p));
    const value = (side === "a" ? pa : pb).get(r.key);
    if (q) return group(q, "subtree", side, r.key.slice(q.length), value);
    const m = CUSTOM_CONFIGS.exec(r.key);
    return m ? group(m[1], "keys", side, r.key.slice(m[1].length), value) : r;
  });
  const val = (xs) => (xs.length ? readableJson(rebuild(xs)) : undefined);
  // A setting a collapsed set already holds says the same thing twice as a row of its own: the ext-storage-*
  // keys a tiering run passes under custom-server-configs are the server settings its cell then reports, which
  // the other side does not record either. Such a row goes, and the set is where the key is read; the set states
  // the value the config asked for. A key the other side does record keeps its row: the two sides' values are a
  // comparison the set cannot make.
  const inSet = { a: new Set(), b: new Set() };
  for (const g of groups.values()) if (g.kind === "keys") for (const side of ["a", "b"]) for (const [segs] of g.only[side]) inSet[side].add(segs[segs.length - 1]);
  const dup = (r) => {
    const side = pa.has(r.key) === pb.has(r.key) ? null : pa.has(r.key) ? "a" : "b";
    const segs = pathSegments(r.key);
    return !!side && inSet[side].has(segs[segs.length - 1]);
  };
  // the collapsed row takes the place of the group's first key; a group neither side records at all says nothing
  return rows.filter((r) => (!r.only ? !dup(r) : seen.has(r) ? false : (seen.add(r), r.only.a.length || r.only.b.length)))
    .map((r) => (r.only ? { key: r.key, a: val(r.only.a), b: val(r.only.b), same: false, collapsed: r.kind } : r));
}
// "Config: 13 of 77 keys differ", or "Config: Identical": the wording every view states a config summary in,
// and nothing else. What two builds differ in besides their config is the build header's to say.
function configSummary(rows) {
  const nd = rows.filter((r) => !r.same).length;
  return `Config: ${nd ? `${nd} of ${rows.length} keys differ` : "Identical"}`;
}
// the args a build was made with, one by one ("BUILD_TLS=no", "BUILD_EXT_STORAGE=yes")
function buildArgsList(fp) {
  const v = fp && fp.values.build_args;
  return v === undefined || v === null ? []
    : Array.isArray(v) ? v.map((x) => (typeof x === "string" ? x : canonical(x)))
      : [typeof v === "object" ? readableJson(v) : String(v)];
}
// those args as a line ("BUILD_TLS=no BUILD_EXT_STORAGE=yes"), or "not recorded" when the build records none
const buildArgsText = (fp) => buildArgsList(fp).join(" ") || "not recorded";
// Each arg of a build as [arg, differs]: an arg differs when the other build does not pass it at all, or passes
// it with another value. The arg's own name (what it has before the =) is what the two are matched on, so
// BUILD_TLS=no against BUILD_TLS=yes differs and BUILD_TLS=no against BUILD_TLS=no does not. With no other build
// to compare (a setup only one side ran), nothing differs.
function buildArgMarks(fp, other) {
  const name = (a) => a.split("=")[0];
  const theirs = other ? new Map(buildArgsList(other).map((a) => [name(a), a])) : null;
  return buildArgsList(fp).map((a) => [a, !!theirs && theirs.get(name(a)) !== a]);
}
// A build's args as words, " / " between them, each one the other build does not pass the same way marked. The
// separator comes before the mark, so the mark reads with the arg it marks and not with the arg before it.
function buildArgsNodes(fp, other) {
  const args = buildArgMarks(fp, other);
  return args.length ? args.map(([a, differs], i) => [i ? " / " : null, differs ? diffMark() : null, h("span", { class: "mono" }, a)])
    : h("span", { class: "nr" }, "not recorded");
}
// the mark a differing value carries, for a reader and for a screen reader
const diffMark = () => [h("span", { class: "mark", "aria-hidden": "true" }, "\u2260\u00a0"), h("span", { class: "sr" }, "differs: ")];
// A table of key | A | B with the differing rows marked, and a toggle that hides the rest (on when any differ)
function diffTable(rows, names = ["A", "B"]) {
  const nd = rows.filter((r) => !r.same).length;
  const val = (v) => (v === undefined ? h("span", { class: "nr" }, "not recorded") : h("span", { class: "mono" }, v));
  const table = h("table", { class: `difftable${nd ? " only-diff" : ""}` },
    h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Key"), names.map((n) => h("th", { scope: "col" }, n)))),
    h("tbody", {}, rows.map((r) => h("tr", { class: r.same ? "same" : "diff" },
      h("th", { scope: "row" }, r.same ? null : diffMark(), r.key),
      h("td", {}, val(r.a)), h("td", {}, val(r.b))))));
  const only = h("input", { type: "checkbox", checked: nd > 0 });
  only.addEventListener("change", () => table.classList.toggle("only-diff", only.checked));
  return h("div", { class: "diff", "data-ui": "Config Diff Table" },
    nd ? h("label", { class: "diff-only", "data-ui": "Differences Only Toggle" }, only, ` Differences only (${nd} of ${rows.length} keys differ)`)
      : h("p", { class: "note", "data-ui": "Differences Only Toggle" }, `A and B match on all ${rows.length} keys.`),
    h("div", { class: "scroll" }, table));
}
// a <details> whose body is built the first time it opens
function lazyDetails(summary, body, attrs) {
  const d = h("details", attrs || {}, h("summary", {}, summary));
  d.addEventListener("toggle", () => { if (d.open && d.childElementCount === 1) d.append(body()); });
  return d;
}
// every fingerprint field as table rows, object fields spread into their keys
const fingerprintLeaves = (fp) => fp.fields.flatMap((f) => leaves(f.value, f.field));

// fields that differ between two fingerprints, ignoring the ones that name the build
function fingerprintDiff(a, b, ignore) {
  return FP.fields.map((f) => f.field).filter((k) => !ignore.includes(k) && canonical(a.values[k] ?? null) !== canonical(b.values[k] ?? null));
}

// ---------- a cell's server settings ----------
// The server config a cell ran under: the settings every cell of the run shares (fingerprint.server_config) with
// the cell's own (server_config) over them. The config table is where a reader compares them.
const serverConfig = (run, cell) => ({ ...((run.fingerprint && run.fingerprint.server_config) || {}), ...((cell && cell.server_config) || {}) });
// The setup a cell ran on, the same way: io-threads, pinning and cores from the run, with the cell's own
// (setup) over them. One matrix session sweeps io-threads, so its cells differ in all three.
const SETUP_KEYS = ["io_threads", "pinning", "cores"];
const cellSetup = (run, cell) => {
  const fp = run.fingerprint || {}, own = (cell && cell.setup) || {};
  return Object.fromEntries(SETUP_KEYS.map((k) => [k, own[k] !== undefined ? own[k] : fp[k]]));
};
// a cell's scenario config, {path, inline}, from its run's configs
const cellConfig = (run, cell) => (run.configs || {})[cell.config] || { path: null, inline: null };

// A run's setup: its fingerprint without the build fields. Runs of two builds on one setup compare cell by cell.
const buildFields = () => FP.fields.filter((f) => f.group === "build").map((f) => f.field);
function setupKey(run) {
  const v = fingerprint(run).values, skip = buildFields();
  return canonical(Object.fromEntries(FP.fields.map((f) => f.field).filter((k) => !skip.includes(k)).map((k) => [k, v[k] ?? null])));
}
const fieldLabel = (k, v) => `${k === "io_threads" ? "io-threads" : fieldName(k)} ${v == null ? "not recorded" : typeof v === "object" ? canonical(v) : v}`;
// the setup fields that tell apart runs of one commit (CI at io-threads 1 and 9, a matrix run's io-threads in
// one run file each): a cell's series or row carries their values, so those runs are never averaged and cells
// that only such a field tells apart are labelled by it
function splitFields(docs, family) {
  const has = (d) => d.cells.some((c) => !family || c.family === family);
  const keep = docs.filter(has);
  const vals = keep.map((d) => fingerprint(d.run).values);
  const skip = buildFields(), out = new Set();
  keep.forEach((d, i) => keep.forEach((e, j) => {
    if (j <= i || d.run.build.sha !== e.run.build.sha) return;
    for (const k of Object.keys(vals[i])) if (!skip.includes(k) && canonical(vals[i][k] ?? null) !== canonical(vals[j][k] ?? null)) out.add(k);
  }));
  return FP.fields.map((f) => f.field).filter((k) => out.has(k));
}
const setupLabel = (run, split) => { const v = fingerprint(run).values; return split.map((k) => fieldLabel(k, v[k])).join(", "); };
// The short form of setupLabel for a page: a plain field as "name value"; an object field (an inline config) as the
// one key that varies across these runs, is set on all of them and has the shortest values ("config big-values");
// "setup <fingerprint>" when no key does. A field the same on all of these runs adds nothing.
function setupShort(runs, split) {
  const out = new Map(runs.map((r) => [r.id, []]));
  const vals = runs.map((r) => fingerprint(r).values);
  // one field that tells these runs apart on its own is the whole label (a matrix run's io-threads, where the
  // cores and the pinning follow from it); a plain field reads better than a config key
  const vary = (ks) => new Set(vals.map((v) => ks.map((k) => canonical(v[k] ?? null)).join("\u0001"))).size;
  const varying = split.filter((k) => vary([k]) > 1);
  const object = (k) => (vals.some((v) => v[k] && typeof v[k] === "object") ? 1 : 0);
  const one = [...varying].sort((a, b) => object(a) - object(b)).find((k) => vary([k]) === vary(varying));
  for (const k of one ? [one] : split) {
    if (new Set(vals.map((v) => canonical(v[k] ?? null))).size < 2) continue; // the same on all of these runs
    const plain = vals.every((v) => v[k] == null || typeof v[k] !== "object");
    if (plain) { runs.forEach((r, i) => out.get(r.id).push(fieldLabel(k, vals[i][k]))); continue; }
    const ls = vals.map((v) => new Map(leaves(v[k])));
    const keys = [...new Set(ls.flatMap((m) => [...m.keys()]))]
      .filter((p) => ls.every((m) => m.get(p) !== undefined) && new Set(ls.map((m) => m.get(p))).size > 1)
      .map((p) => [p, Math.max(...ls.map((m) => m.get(p).length))]).filter(([, n]) => n <= 32)
      .sort((x, y) => x[1] - y[1] || x[0].length - y[0].length || x[0].localeCompare(y[0]));
    runs.forEach((r, i) => out.get(r.id).push(keys.length ? `${keys[0][0].split(".").pop()} ${ls[i].get(keys[0][0])}` : `setup ${r.fingerprint.hash.slice(0, 8)}`));
  }
  return new Map([...out].map(([id, xs]) => [id, xs.join(", ")]));
}

// what a page shows in place of its view when the data it needs did not load
function dataError(e) {
  document.getElementById("out").replaceChildren(h("p", { "data-ui": "Load Error" }, `The data did not load: ${e.message}`));
}

// load the run list, then hand over to the page's template
function start(init) {
  load().then(() => {
    if (DATA.runs.length) return init();
    document.getElementById("meta").textContent = "0 runs";
    document.getElementById("out").replaceChildren(h("p", { "data-ui": "Empty Note" }, "No runs are published yet."));
  }).catch(dataError);
}

// A hash the page did not set itself (Back, Forward, a hash a reader edited): the page reads it and renders, and
// a render that fails shows the same Load Error a failed first load shows, so the old view is never left
// standing on data it could not load.
function onHashChange(reopen) {
  window.addEventListener("hashchange", () => {
    try {
      const r = reopen();
      if (r) Promise.resolve(r).catch(dataError);
    } catch (e) {
      dataError(e);
    }
  });
}
