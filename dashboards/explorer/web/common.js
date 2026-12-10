/* Valkey benchmark results: code shared by every template (helpers, labels, data, result parts).
   Plain JS, no library, no network beyond the page's own data files. Every number comes from vpb-result/2
   result files and data/index.json (SCHEMA.md); the model itself -- what a cell, a rundef, a result and a
   comparison are -- is web/model.js, which this file never duplicates. All data is rendered as text, never as
   HTML. */
"use strict";

// ---------- small helpers ----------
const median = (xs) => { const s = [...xs].sort((a, b) => a - b); const m = s.length >> 1; return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2; };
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
// throughput first, then latency, then memory; client ops/s only when the server-side rate is absent
const METRIC_ORDER = ["server_ops", "ops", "p50_ms", "p99_ms", "p999_ms", "bytes_per_key"];
const metricOrder = (a, b) => {
  const i = METRIC_ORDER.indexOf(a), j = METRIC_ORDER.indexOf(b);
  return (i < 0 ? 99 : i) - (j < 0 ? 99 : j) || a.localeCompare(b);
};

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
const mlabel = (m) => METRIC_LABEL[m] || (DATA.metrics[m] ? `${DATA.metrics[m].name} (${DATA.metrics[m].unit})` : m);
const munit = (m) => (DATA.metrics[m] ? DATA.metrics[m].unit : "");
// a metric's direction: metrics.json gives it the operator ">" or "<", B being better than A when B <op> A
const operatorOf = (m) => (DATA.metrics[m] ? DATA.metrics[m].operator : ">");
const higherBetter = (m) => operatorOf(m) === ">";
// a metric's default bar: [relative %, absolute part, the absolute part's unit] from bars.json; a metric with no
// bar of its own is judged on the relative part alone
const metricBar = (m) => DATA.bars[m] || [2, 0, munit(m)];
// absolute values for rows and ticks: latency in µs below 1 ms, everything else 3 significant digits
function fmtv(v, unit) {
  if (unit === "ms") return v < 1 ? `${+(v * 1000).toPrecision(3)} µs` : `${+v.toPrecision(3)} ms`;
  return compact(v, unit);
}
// what a change in a metric is called in each direction
function words(metric) {
  const u = munit(metric);
  if (u === "ops/s") return { worse: "slower", better: "faster" };
  if (u === "ms") return { worse: "higher latency", better: "lower latency" };
  return { worse: "more memory", better: "less memory" };
}

// ---------- metric tabs ----------
// A tab names a metric; the page shows that metric everywhere and keeps the tab in the URL (m=).
const TABS = [["tps", "TPS"], ["p50", "p50"], ["p99", "p99"], ["mem", "memory per key (B)"]];
const parseTab = (q) => (TABS.some(([t]) => t === q.get("m")) ? q.get("m") : "tps");
// the metric a tab shows in these results: TPS is the server-side rate when any of them has it
function tabMetric(tab, results) {
  if (tab === "p50") return "p50_ms";
  if (tab === "p99") return "p99_ms";
  if (tab === "mem") return "bytes_per_key";
  const rs = results || DATA.results;
  return rs.some((r) => (r.metrics || {}).server_ops) ? "server_ops" : "ops";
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
// The site holds one vpb-result/2 file per rundef under data/<fingerprint>/result.json and data/index.json
// listing every cell, binary, host and result (SCHEMA.md). A page loads the index, then only the results it
// opens. With --inline the index and every result are in the page.
const DATA = { metrics: {}, bars: {}, spec: null, index: null, cells: [], results: [], binaries: {}, hosts: {}, labels: null,
  byCell: new Map(), byFp: new Map(), files: new Map(), series: new Map() };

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
// link, the index and SCHEMA.md give
async function fetchData(path) {
  const r = await fetch(path + ".gz");
  if (!r.ok) throw new Error(`${path}: HTTP ${r.status}`);
  return JSON.parse(await gunzipText(await r.arrayBuffer()));
}
// a plain JSON file: the site's small top-level files, and a rundef's series file in the results repo
async function fetchJson(url, name) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${name || url}: HTTP ${r.status}`);
  return r.json();
}

// data/index.json (vpb-index/1) as the pages read it: the cell table, the binary and host blobs by key, and one
// entry per result with its rundef, its pooled metrics and how many reps it holds. A cell's results are taken
// from the result entries themselves, so the index need not list them twice.
function readIndex(ix) {
  if (ix.schema && ix.schema !== "vpb-index/1") throw new Error(`unknown index schema ${ix.schema}`);
  DATA.index = ix;
  DATA.binaries = ix.binary || {};
  DATA.hosts = ix.host || {};
  DATA.results = (ix.results || []).map((r) => ({ ...r, file: r.file || `${r.rundef}/result.json` }));
  DATA.cells = (ix.cells || []).map((c) => ({ ...c, label: c.label || cellLabel(c) }));
  DATA.byCell = new Map(DATA.cells.map((c) => [c.key, { ...c, results: [] }]));
  DATA.byFp = new Map();
  for (const r of DATA.results) {
    DATA.byFp.set(r.rundef, r);
    const c = DATA.byCell.get(r.cell);
    if (c) c.results.push(r);
  }
  for (const c of DATA.byCell.values()) c.results.sort(resultOrder);
  return DATA;
}

async function load() {
  const inlineIndex = document.getElementById("vpb-index");
  if (inlineIndex) {
    for (const s of document.querySelectorAll("script.vpb-result")) {
      const d = JSON.parse(s.textContent);
      DATA.files.set(d.rundef.fingerprint, Promise.resolve(d));
    }
    const defs = JSON.parse(document.getElementById("vpb-metrics").textContent).metrics;
    const barsTag = document.getElementById("vpb-bars");
    DATA.metrics = metricDefs(defs);
    DATA.bars = defaultBars(barsTag ? JSON.parse(barsTag.textContent).bars : null, defs);
    DATA.spec = JSON.parse(document.getElementById("vpb-model-fields").textContent);
    readIndex(JSON.parse(inlineIndex.textContent));
  } else {
    const [ix, metrics, spec] = await Promise.all([fetchData("data/index.json"), fetchJson("metrics.json"), fetchJson("model-fields.json")]);
    const bars = await fetch("bars.json").then((r) => (r.ok ? r.json() : null), () => null);
    DATA.metrics = metricDefs(metrics.metrics);
    DATA.bars = defaultBars(bars && bars.bars, metrics.metrics);
    DATA.spec = spec;
    readIndex(ix);
  }
  if (DATA.spec.schema !== "vpb-model-fields/1") throw new Error(`unknown model spec ${DATA.spec.schema}`);
}

// one result file, fetched once; a failed fetch is forgotten, so the next render tries again
function getResult(fp) {
  if (!DATA.files.has(fp)) {
    const e = DATA.byFp.get(fp);
    if (!e) return Promise.reject(new Error(`result ${fp} is not in the index`));
    const p = fetchData(`data/${e.file}`).then((d) => {
      if (d.schema !== "vpb-result/2") throw new Error(`${e.file}: unknown schema ${d.schema}`);
      return d;
    });
    p.catch(() => DATA.files.delete(fp));
    DATA.files.set(fp, p);
  }
  return DATA.files.get(fp);
}
// One result with its reps' per-second series: a result file names its series file (SCHEMA.md, series_file.py)
// and only the time charts need it, so it is fetched here and not by getResult. A result whose series are in
// the file itself, which is every result of an inlined page, needs no fetch.
function getSeries(fp) {
  if (!DATA.series.has(fp)) {
    const p = getResult(fp).then((d) => {
      const e = DATA.byFp.get(fp) || {};
      const name = d.series_file || e.series_file;
      if (!name || d.reps.some((r) => r.series && r.series !== true)) return d;
      // off the site and in the results repo (site.py --series-source raw): plain JSON, gzipped in transit
      const get = e.series_url ? fetchJson(e.series_url, name) : fetchData(`data/${fp}/${name}`);
      return get.then((s) => {
        if (s.schema !== "vpb-series/2") throw new Error(`${name}: unknown schema ${s.schema}`);
        for (const r of d.reps) if (r.series === true) r.series = (s.reps || {})[String(r.rep)] || null;
        return d;
      });
    });
    p.catch(() => DATA.series.delete(fp));
    DATA.series.set(fp, p);
  }
  return DATA.series.get(fp);
}
// what a page shows when its result files did not load: the error and a retry
function loadError(e, retry) {
  return h("div", { class: "error", role: "alert", "data-ui": "Load Error" }, h("p", {}, `A result file did not load: ${e.message}`),
    h("button", { type: "button", class: "copy", onclick: retry }, "Retry"));
}
// what a page shows in place of its view when the data it needs did not load
function dataError(e) {
  document.getElementById("out").replaceChildren(h("p", { "data-ui": "Load Error" }, `The data did not load: ${e.message}`));
}

// ---------- cells, binaries, hosts ----------
// times carry their own zone offsets, so compare them as instants
const when = (t) => Date.parse(t || "") || 0;
const scenarios = () => [...new Set(DATA.cells.map((c) => c.scenario))].sort();
// the fields a scenario declares, in the spec's order (model-fields.json cell_identity, read through model.js)
const identityFields = (scenario) => (DATA.spec ? fieldsFor(scenario, DATA.spec) : []);
// an identity field's written name, from the spec
const fieldTitle = (f) => {
  const d = (DATA.spec ? DATA.spec.identity_fields : []).find((x) => x.field === f);
  return d ? d.name : fieldName(f);
};
const fieldName = (f) => String(f).replace(/_/g, " ").replace(/\bcpu\b/g, "CPU").replace(/\bos\b/, "OS").replace(/\bnic\b/, "NIC");
// an identity value as words: a byte size, a percentage mix and a count read as themselves
function identityValue(f, v) {
  if (v == null) return "any";
  if (f === "data_size" || f === "key_size") return `${v} B`;
  if (f === "rw_mix") return `${v}% reads`;
  if (f === "keyspace" || f === "clients") return human(+v) === String(v) ? String(v) : human(+v);
  return String(v);
}
// A cell in words, for a list: its identity fields with values, " · " between them. Derived, never read back.
function cellLabel(c) {
  const ident = c.identity || {};
  const parts = identityFields(c.scenario).filter((f) => ident[f] != null)
    .map((f) => (f === "workload" ? String(ident[f]) : `${fieldTitle(f).toLowerCase()} ${identityValue(f, ident[f])}`));
  return parts.length ? parts.join(" · ") : c.scenario;
}
const cellOf = (key) => DATA.byCell.get(key) || null;
const binaryOf = (key) => DATA.binaries[key] || null;
const hostOf = (key) => DATA.hosts[key] || null;
// ---------- a binary in words ----------
// A label is the branch and the commit, short. Two binaries of one commit differ in the build config they
// declare, so a label that stopped there would read the same for both: each binary whose base another one
// shares also carries the identity fields the group disagrees on, the build config among them. A binary that
// declares no make arguments where another declares some reads as "default args", so the two are told apart
// by what each is rather than by the absence of a marker on one. store.py builds the same labels, and
// tests/test_explorer.py holds the two to one answer.
const binaryBase = (b) => `${b.ref || b.repo || "build"} · ${String(b.sha || "").slice(0, 9)}`;
function configText(field, value, group) {
  const name = field.replace(/_/g, " ");
  if (field === "args") {
    if (value == null) return "default args";
    return value.length ? value.map(String).join(" ") : "no args";
  }
  if (field === "settings") {
    if (value == null) return "default settings";
    const all = [...new Set(group.flatMap((g) => Object.keys(g[field] || {})))].sort();
    const keys = all.filter((s) => new Set(group.map((g) => canonical({ v: (g[field] || {})[s] ?? null }))).size > 1);
    return keys.map((s) => `${s} ${(value || {})[s]}`).join(", ");
  }
  return value == null ? `no ${name}` : `${name} ${value}`;
}
function buildBinaryLabels(binaries, spec, tiebreak = true) {
  const groups = new Map();
  for (const k of Object.keys(binaries).sort()) {
    const base = binaryBase(binaries[k] || {});
    if (!groups.has(base)) groups.set(base, []);
    groups.get(base).push(k);
  }
  const out = {};
  for (const [base, keys] of groups) {
    if (keys.length < 2) { out[keys[0]] = base; continue; }
    const group = keys.map((k) => binaries[k] || {});
    const fields = (spec.binary_identity || []).filter((f) => f !== "ref"
      && new Set(group.map((b) => canonical({ v: b[f] ?? null }))).size > 1);
    for (const k of keys) {
      const parts = fields.map((f) => configText(f, (binaries[k] || {})[f] ?? null, group)).filter(Boolean);
      out[k] = [base, ...parts].join(" · ");
    }
    // two values that differ but read alike leave the group's labels no way to tell them apart
    if (tiebreak) for (const k of keys) if (keys.filter((x) => out[x] === out[k]).length > 1) out[k] = `${out[k]} · ${k}`;
  }
  return out;
}
function binaryLabels() {
  const held = DATA.labels;
  if (!held || held.of !== DATA.binaries || held.spec !== DATA.spec) {
    DATA.labels = { of: DATA.binaries, spec: DATA.spec, map: buildBinaryLabels(DATA.binaries || {}, DATA.spec || {}) };
  }
  return DATA.labels.map;
}
const binaryLabel = (key) => binaryLabels()[key] || key;
// a host in words: the server's instance type, and the client's when it differs
function hostLabel(key) {
  const x = hostOf(key);
  if (!x) return key;
  const s = (x.server || {}).instance_type, c = (x.client || {}).instance_type;
  return !s ? key : s === c ? String(s) : `${s} + ${c}`;
}
// the host shape two results must share to be comparable, in words
const shapeLabel = (key) => hostLabel(key);
// a result in words: its binary, its host, and the non-identity settings that tell it from the other results
// of its cell (rundefDiffs names those); `extra` is that short form, already worked out by the caller
const resultLabel = (r, extra) => [binaryLabel(r.binary), hostLabel(r.host), extra].filter(Boolean).join(" · ");
// newest binary first, then by fingerprint, so a list of a cell's results is stable
function resultOrder(a, b) {
  const ba = binaryOf(a.binary) || {}, bb = binaryOf(b.binary) || {};
  return when(bb.time) - when(ba.time) || a.rundef.localeCompare(b.rundef);
}
// the pooled median of a result in one metric, from the index's own stored summary
const medianOf = (r, m) => ((r.metrics || {})[m] ? r.metrics[m].median : null);
const spreadPct = (r, m) => ((r.metrics || {})[m] ? r.metrics[m].spread_pct : null);

// ---------- what differs between the rundefs of one cell ----------
// A cell holds several rundefs, and the Cell view is a row per thing that differs between them. A row is
// { group, key, title, values: [<text per result>], differs }: group is "Binary", "Host" or "Setting", key the
// field's own path, values one entry per result in the order given. Only rows where the results differ are kept.
function rundefDiffs(results) {
  const rows = [];
  const add = (group, key, title, pick) => {
    const vs = results.map(pick);
    const texts = vs.map((v) => (v === undefined || v === null ? undefined : typeof v === "string" ? v
      : typeof v === "object" ? readableJson(v) : canonical(v)));
    if (new Set(texts.map((t) => (t === undefined ? "\u0000" : t))).size > 1) rows.push({ group, key, title, values: texts, differs: true });
  };
  const spec = DATA.spec || {};
  for (const f of spec.binary || []) add("Binary", `binary.${f}`, fieldName(f), (r) => (binaryOf(r.binary) || {})[f]);
  for (const side of spec.host || []) {
    for (const f of spec.host_facts || []) add("Host", `host.${side}.${f}`, `${side} ${fieldName(f)}`, (r) => ((hostOf(r.host) || {})[side] || {})[f]);
  }
  // the declared non-identity inputs, each leaf of them: the server settings outside cell identity, the setup,
  // the scenario config by key, the load generator, the network path and the harness commit
  const keys = new Set();
  for (const r of results) for (const f of spec.inputs || []) {
    const v = (r.inputs || {})[f];
    if (v && typeof v === "object") for (const [p] of leaves(v, f)) keys.add(p);
    else keys.add(f);
  }
  for (const p of keys) add("Setting", p, p.split(".").map(fieldName).join(" "), (r) => atLeaf(r.inputs || {}, p));
  return rows;
}
// the value a dotted path names inside an object, with [i] for a list index
const atLeaf = (src, path) => pathSegments(path).reduce((v, k) => (v == null || typeof v !== "object" ? undefined : v[k]), src);
// The short form of what tells a cell's results apart, one line per result: the differing settings only (the
// binary and the host are named on their own), or "" when nothing else differs.
function rundefShort(results) {
  const rows = rundefDiffs(results).filter((r) => r.group === "Setting");
  return results.map((_, i) => rows.map((r) => `${r.title} ${r.values[i] === undefined ? "not recorded" : r.values[i]}`).join(", "));
}

// ---------- selecting cells ----------
// Every view that works over many cells -- Cells and Compare -- narrows them the same way: a scenario, then
// one filter per identity field that scenario declares, in any combination. A filter holds one value and may
// match many cells. The filters are in the address as f.<field>=<value>, so a selection is a link.
const FILTER_PREFIX = "f.";
// the filters a query holds, {field: value}; a filter with no value is no filter
function parseFilters(p) {
  const f = {};
  for (const [k, v] of p) if (k.startsWith(FILTER_PREFIX) && v !== "") f[k.slice(FILTER_PREFIX.length)] = v;
  return f;
}
// the same filters back into a query, field by field in one order, so a link is stable
function writeFilters(p, f) {
  for (const k of Object.keys(f || {}).sort()) p.set(`${FILTER_PREFIX}${k}`, String(f[k]));
}
// The cells a scenario and a set of identity filters name, each with its results, in the index's own order. No
// scenario means every scenario, and a field a cell does not record is matched by no value.
function cellsMatching(scenario, filters) {
  return DATA.cells.filter((c) => {
    if (scenario && c.scenario !== scenario) return false;
    for (const [f, v] of Object.entries(filters || {})) if (String((c.identity || {})[f]) !== String(v)) return false;
    return true;
  }).map((c) => cellOf(c.key));
}
// the values an identity field takes among the cells of a scenario, with how many cells each holds
function fieldValues(scenario, field) {
  const n = new Map();
  for (const c of DATA.cells) {
    if (scenario && c.scenario !== scenario) continue;
    const v = (c.identity || {})[field];
    if (v == null) continue;
    n.set(v, (n.get(v) || 0) + 1);
  }
  return [...n].sort((a, b) => (typeof a[0] === "number" && typeof b[0] === "number" ? a[0] - b[0] : String(a[0]).localeCompare(String(b[0]), "en", { numeric: true })));
}
// One filter select: a label, the "any" choice and one option per value. An option is [value, hint, text]; a
// value that is a key reads as its own text. onpick takes the value, or null for "any".
function pickOne(label, of, value, options, onpick, ui = "Cells Filter") {
  const sel = h("select", { onchange: (e) => onpick(e.target.value || null) },
    h("option", { value: "" }, "any"),
    options.map(([v, hint, text]) => h("option", { value: String(v), selected: String(v) === String(value ?? "") },
      `${text === undefined ? v : text}${hint ? ` (${hint})` : ""}`)));
  return h("label", { class: "control", "data-ui": ui, "data-ui-of": of }, h("span", {}, label), sel);
}

// ---------- the sides of a rundef ----------
// A rundef is a cell, a binary, a host and the declared non-identity inputs, so what a comparison picks on
// each side is one of those: the binary (a commit and the build config), the host, or any leaf of an input the
// data records. An input is read leaf by leaf, so one key of a server config is a field of its own.
const SIDE_BINARY = "binary";
const SIDE_HOST = "host";
// every side field the results of these cells record, the binary and the host first
function sideFields(cells) {
  const paths = new Set();
  for (const c of cells) {
    for (const r of c.results) {
      for (const f of (DATA.spec || {}).inputs || []) {
        const v = (r.inputs || {})[f];
        if (v && typeof v === "object" && Object.keys(v).length) for (const [p] of leaves(v, f)) paths.add(p);
        else paths.add(f);
      }
    }
  }
  return [SIDE_BINARY, SIDE_HOST, ...[...paths].sort()];
}
// A side field a result records nothing in is picked by this value, so a rundef is named by what it does NOT
// set as much as by what it does -- tiering off is the rundef with no ext-storage setting. No recorded value
// reads like it, since every recorded one is a string of the data's own.
const SIDE_NONE = "!none";
// what one result holds in a side field, as the text a side filter matches; null when it records nothing there
function sideValue(r, field) {
  if (field === SIDE_BINARY) return r.binary;
  if (field === SIDE_HOST) return r.host;
  const v = atLeaf(r.inputs || {}, field);
  return v === undefined || v === null ? null : typeof v === "string" ? v : canonical(v);
}
// a side field's value in words: the binary and the host read as their labels, anything else as itself
const sideText = (field, value) => (value === SIDE_NONE ? "not recorded" : field === SIDE_BINARY ? binaryLabel(value)
  : field === SIDE_HOST ? hostLabel(value) : String(value));
// a side field's own name
const sideTitle = (field) => (field === SIDE_BINARY ? "Binary" : field === SIDE_HOST ? "Host"
  : field.split(".").map(fieldName).join(" "));
// whether one result is on the side a field's picked value names
const sideMatch = (r, field, value) => {
  const got = sideValue(r, field);
  return value === SIDE_NONE ? got == null : got != null && String(got) === String(value);
};
// The values a side field takes among the results of these cells, with how many results hold each, "not
// recorded" among them when some of them record nothing there.
function sideValues(cells, field) {
  const n = new Map();
  for (const c of cells) {
    for (const r of c.results) {
      const v = sideValue(r, field);
      n.set(v == null ? SIDE_NONE : v, (n.get(v == null ? SIDE_NONE : v) || 0) + 1);
    }
  }
  return [...n].sort((a, b) => sideText(field, a[0]).localeCompare(sideText(field, b[0]), "en", { numeric: true }));
}
// the results of one cell a side names: every field the side picks must match
const sideResults = (cell, side) =>
  cell.results.filter((r) => Object.entries(side || {}).every(([f, v]) => sideMatch(r, f, v)));
// the side fields two results of one cell do not agree on
const sidesApart = (ra, rb) => sideFields([{ results: [ra, rb] }])
  .filter((f) => String(sideValue(ra, f)) !== String(sideValue(rb, f)));
// The smallest side that names one result among its cell's results: the fields it differs from the other
// result in, then any further field that rules a still-matched rundef out. A rundef whose inputs are another's
// without its extras is told apart by the field it does not record, which is what SIDE_NONE is for.
function sideFor(cell, r, other) {
  const side = {};
  const put = (f) => { const v = sideValue(r, f); side[f] = v == null ? SIDE_NONE : String(v); };
  for (const f of sidesApart(r, other)) put(f);
  for (const f of sideFields([cell])) {
    const n = sideResults(cell, side).length;
    if (n <= 1) break;
    if (f in side) continue;
    put(f);
    if (sideResults(cell, side).length === n) delete side[f];
  }
  return side;
}

// ---------- links ----------
const q = (o) => new URLSearchParams(Object.entries(o).filter(([, v]) => v != null && v !== "")).toString();
const cellsHref = (p) => `index.html#${q(p || {})}`;
const cellHref = (key, m) => `cell.html#${q({ c: key, m })}`;
const resultHref = (fp, m) => `result.html#${q({ r: fp, m })}`;
// Compare over the one cell two results share: the scenario and the cell's identity as the filters, the fields
// the two rundefs differ in as the sides, and that cell opened.
function compareHref(a, b, m) {
  const ra = DATA.byFp.get(a), rb = DATA.byFp.get(b);
  const c = ra ? cellOf(ra.cell) : null;
  if (!ra || !rb || !c) return `compare.html#${q({ m })}`;
  const ident = {};
  for (const f of identityFields(c.scenario)) if ((c.identity || {})[f] != null) ident[f] = c.identity[f];
  const p = new URLSearchParams();
  p.set("s", c.scenario);
  writeFilters(p, ident);
  for (const [name, r, other] of [["a", ra, rb], ["b", rb, ra]]) {
    const picked = sideFor(c, r, other);
    for (const f of Object.keys(picked).sort()) p.set(`${name}.${f}`, picked[f]);
  }
  p.set("c", c.key);
  if (m) p.set("m", m);
  return `compare.html#${p}`;
}
const commitsHref = (key, m) => `commits.html#${q({ c: key, m })}`;
const overlayHref = (fps) => `overlay.html#${new URLSearchParams(fps.map((f) => ["r", f]))}`;
const noticeBlock = (notes) => (notes.length ? h("div", { class: "notice", role: "status", "data-ui": "Notice Block" }, notes.map((n) => h("p", {}, n))) : null);
// a link to a cell, named by its own label
const cellLink = (c, m) => h("a", { href: cellHref(c.key, m), target: "_self", "data-ui": "Cell Link", "data-ui-of": c.key }, c.label);
// a link to a result, named by what tells it from the others of its cell
const resultLink = (r, text, m) => h("a", { href: resultHref(r.rundef, m), target: "_self", "data-ui": "Result Link", "data-ui-of": r.rundef }, text);

// ---------- pickers ----------
// every word typed must appear in the option's label, hint or search text
function filterOptions(opts, text) {
  const words = (text || "").toLowerCase().split(/\s+/).filter(Boolean);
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
  const draw = (text2) => {
    const all = filterOptions(opts, text2);
    shown = all.slice(0, COMBO_MAX);
    active = Math.max(0, shown.findIndex((o) => o.value === cur));
    if (!shown.length) active = -1;
    list.replaceChildren(...shown.map((o, i) => h("li", { id: `${id}-o${i}`, role: "option", "aria-selected": o.value === cur ? "true" : "false",
      "data-ui": "Picker Option", "data-ui-of": String(o.value),
      onmousedown: (e) => { e.preventDefault(); pick(o); } }, h("span", { class: "combo-label" }, o.label), o.hint ? h("span", { class: "combo-hint" }, o.hint) : null)));
    status.textContent = !all.length ? "No match" : all.length > shown.length ? `${all.length - shown.length} more: type to narrow` : "";
    mark();
  };
  const open = (text2) => { list.hidden = false; status.hidden = false; input.setAttribute("aria-expanded", "true"); draw(text2); };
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
// A picker over the published results, by cell then by rundef: the cell's own label, then the rundefs of it.
// onpick takes a rundef fingerprint. Compare and Overlay pick a result this way; the Cells index filters instead.
function resultPicker(box, name, onpick) {
  const cellBox = combobox(name ? `${name} cell` : "Cell", (key) => {
    const c = cellOf(key);
    if (c && c.results.length) onpick(c.results[0].rundef);
  });
  const rundef = combobox(name ? `${name} rundef` : "Rundef", onpick);
  rundef.el.classList.add("combo-wide");
  box.prepend(cellBox.el, rundef.el);
  return { set(fp) {
    const r = DATA.byFp.get(fp);
    const c = r ? cellOf(r.cell) : null;
    cellBox.set(DATA.cells.filter((x) => (cellOf(x.key) || {}).results.length)
      .map((x) => ({ value: x.key, label: x.label, hint: `${cellOf(x.key).results.length} rundefs`, search: x.scenario })), c ? c.key : null);
    const rs = c ? c.results : [];
    const short = rundefShort(rs);
    rundef.set(rs.map((x, i) => ({ value: x.rundef, label: resultLabel(x, short[i]) || x.rundef.slice(0, 12),
      hint: `${x.reps} ${x.reps === 1 ? "rep" : "reps"}`, search: x.rundef })), fp || null);
  } };
}

// ---------- how a set of comparisons read ----------
// Every class a comparison can read as, in the order a summary lists them, then the two readings that are not
// a class. MODEL_CLASSES is web/model.js's own list, which these must stay in step with.
const CLASS_ORDER = ["faster", "slower", "within", "unclear"];
const CLASS_OTHER = ["invalid", "not comparable"];
const CLASS_LABEL = { faster: "faster", slower: "slower", within: "within bar", unclear: "unclear",
  invalid: "invalid", "not comparable": "not comparable" };
// how many comparisons read as each class, over the statuses of some comparisons. Every class is present,
// zeros included, so a summary of two sets reads the same way; the two non-classes only when some comparison
// is one.
function classCounts(statuses) {
  const out = {};
  for (const c of CLASS_ORDER) out[c] = 0;
  for (const s of statuses) out[s] = (out[s] || 0) + 1;
  for (const c of CLASS_OTHER) if (!out[c]) delete out[c];
  return out;
}
// those counts in words: "12 faster · 3 slower · 40 within bar · 7 unclear of 62 cells". `what` names what
// was counted (cells, metrics); it says nothing about whether the set is good or bad.
function classCountsText(statuses, what) {
  const counts = classCounts(statuses);
  const parts = Object.keys(counts).map((c) => `${counts[c]} ${CLASS_LABEL[c]}`);
  const n = statuses.length;
  return `${parts.join(" \u00b7 ")} of ${n} ${n === 1 ? what.one : what.many}`;
}
// that line as the element a view draws
const classCountsLine = (statuses, what, attrs) =>
  h("p", { class: "counts", "data-ui": "Class Counts", ...(attrs || {}) }, classCountsText(statuses, what));

// ---------- reps and their spread ----------
const CV_TEXT = "CV: coefficient of variation = std dev / mean \u00d7 100";
// median, min, max, mean, standard deviation (population) and CV of some values
function stats(vs) {
  if (!vs.length) return null;
  const mean = vs.reduce((a, b) => a + b, 0) / vs.length;
  const sd = Math.sqrt(vs.reduce((a, b) => a + (b - mean) ** 2, 0) / vs.length);
  return { median: median(vs), min: Math.min(...vs), max: Math.max(...vs), mean, sd, cv: vs.length > 1 && mean ? sd / mean : null };
}
// Every metric a result measured, in the page's order. modelResult pools the reps, so the median and the spread
// here are the pool's and nothing splits them.
function resultMetrics(doc) {
  const pooled = modelResult(doc.reps || []);
  return Object.keys(pooled.metrics).sort(metricOrder).map((m) => ({ metric: m, ...pooled.metrics[m],
    values: modelValues(doc.reps || [], m) }));
}
// one metric of a result as the strip below reads it: its median, its reps' values and their spread
function metricView(doc, m) {
  const vs = modelValues(doc.reps || [], m);
  const st = stats(vs);
  const stored = (doc.metrics || {})[m] || null;
  return { metric: m, value: st ? st.median : stored ? stored.median : null, n: vs.length,
    spread: st || (stored ? { min: stored.min, max: stored.max, cv: stored.cv, mean: stored.median, sd: 0 } : null),
    reps: (doc.reps || []).filter((r) => r[m] != null || r.ok === false).map((r) => ({ v: r[m] ?? null, t: r.t, ok: r.ok !== false, why: r.why, rep: r.rep, data_set: r.data_set })),
    missing: st ? null : doc.missing || "not measured" };
}
function niceTicks(lo, hi, n) {
  const span = hi - lo, mag = 10 ** Math.floor(Math.log10(span / n));
  const step = [1, 2, 2.5, 5, 10].map((s) => s * mag).find((s) => span / s <= n) || mag * 10;
  const out = [];
  for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) out.push(+t.toPrecision(12));
  return out;
}
// Every rep of a result drawn behind its median: a dot per rep, the median as a line, ±1 std dev as a band.
// This is the spread the result's own reading sits on, which is what a result view shows instead of one number.
function strip(r) {
  if (!r) return h("p", { class: "note", "data-ui": "Empty Note" }, "No measurements to plot.");
  const vals = r.reps.filter((x) => x.v != null);
  if (!vals.length) return null;
  const unit = munit(r.metric);
  let lo = Math.min(...vals.map((x) => x.v)), hi = Math.max(...vals.map((x) => x.v));
  const pad = (hi - lo) * 0.08 || Math.abs(hi) * 0.02 || 1;
  lo -= pad; hi += pad;
  const W = 760, L = 20, R = 20, H = 74, y = 24;
  const x = (v) => L + (v - lo) / (hi - lo) * (W - L - R);
  const kids = vals.map((v, j) => svg("circle", { class: v.ok ? "dot" : "dot bad", cx: x(v.v), cy: y + ((j % 3) - 1) * 5, r: 3.4 },
    svg("title", {}, `rep ${v.rep}: ${exact(v.v, unit)}${v.data_set ? " · " + v.data_set : ""}${v.ok ? "" : " · invalid: " + v.why}`)));
  if (r.value != null) kids.push(svg("line", { class: "med", x1: x(r.value), x2: x(r.value), y1: y - 14, y2: y + 14 }, svg("title", {}, `median ${exact(r.value, unit)}`)));
  const sp = r.spread;
  const b0 = sp && Math.max(lo, sp.mean - sp.sd), b1 = sp && Math.min(hi, sp.mean + sp.sd);
  if (sp && sp.sd) kids.push(svg("rect", { class: "sdband", x: x(b0), y: y - 3, width: Math.max(1, x(b1) - x(b0)), height: 6 },
    svg("title", {}, `\u00b11 std dev: ${exact(sp.mean - sp.sd, unit)} to ${exact(sp.mean + sp.sd, unit)}`)));
  kids.push(svg("line", { class: "axis", x1: L, x2: W - R, y1: y + 20, y2: y + 20 }));
  for (const t of niceTicks(lo, hi, 6)) {
    kids.push(svg("line", { class: "axis", x1: x(t), x2: x(t), y1: y + 20, y2: y + 24 }));
    kids.push(svg("text", { class: "tick", x: x(t), y: y + 36, "text-anchor": "middle" }, compact(t, unit)));
  }
  kids.push(svg("text", { class: "tick", x: W - R, y: H - 2, "text-anchor": "end" }, mlabel(r.metric)));
  return h("figure", { style: "margin: 16px 0 0", "data-ui": "Rep Strip" },
    svg("svg", { class: "strip", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `${mlabel(r.metric)} of each rep` }, kids),
    h("figcaption", { class: "note", "data-ui": "Rep Strip Caption" }, `● rep  ○ invalid rep  | median  ▬ \u00b11 std dev · ${r.n} ${r.n === 1 ? "rep" : "reps"} pooled`));
}
// Every rep of a result with each metric's value, its time and the data set it was published in. The time is the
// only record of the order the reps were made in, and the data set is a field on the rep, never a grouping.
function repsTable(reps, ms) {
  if (!reps.length) return h("p", { class: "note", "data-ui": "Empty Note" }, "No reps.");
  const sets = [...new Set(reps.map((r) => r.data_set).filter(Boolean))];
  const rows = reps.map((r) => h("tr", {}, h("th", { scope: "row" }, r.rep), h("td", {}, r.t || ""),
    sets.length ? h("td", {}, r.data_set || "") : null,
    ms.map((m) => h("td", { class: "num" }, r[m] == null ? "" : compact(r[m], munit(m)))),
    h("td", {}, r.ok === false ? `invalid: ${r.why}` : "")));
  return h("details", { open: reps.length <= 12, style: "margin-top: 16px", "data-ui": "Reps Table" }, h("summary", {}, `Reps (${reps.length})`),
    h("div", { class: "scroll" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Rep"), h("th", { scope: "col" }, "Started"),
        sets.length ? h("th", { scope: "col" }, "Data set") : null,
        ms.map((m) => h("th", { scope: "col", class: "num" }, mlabel(m))), h("th", { scope: "col" }, "Note"))),
      h("tbody", {}, rows))));
}

// how to rerun a result: its harness, its binary and its config, and the one command
function reproBlock(doc) {
  const status = h("span", { class: "status", role: "status" });
  const b = binaryOf(doc.rundef.binary) || {};
  const inputs = doc.rundef.inputs || {};
  const cmd = doc.reproduce || "";
  const pre = h("pre", { "data-ui": "Rerun Command" }, cmd || "No rerun command was recorded with this result.");
  const copy = h("button", { type: "button", class: "copy", "data-ui": "Copy Command Button", onclick: async () => {
    try { await navigator.clipboard.writeText(cmd); status.textContent = " copied"; }
    catch { const sel = getSelection(), rg = document.createRange(); rg.selectNodeContents(pre); sel.removeAllRanges(); sel.addRange(rg); status.textContent = " selected: press Ctrl+C or \u2318C"; }
  } }, "Copy the command");
  return h("div", { class: "repro", "data-ui": "Rerun Block" },
    h("dl", { class: "kv" },
      h("dt", {}, "Harness"), h("dd", {}, inputs.harness || "not recorded"),
      h("dt", {}, "Binary"), h("dd", {}, b.repo ? h("a", { href: `https://github.com/${b.repo}` }, b.repo) : "not recorded", ` at ${b.sha || "not recorded"}${b.ref ? ` (${b.ref})` : ""}`),
      h("dt", {}, "Config"), h("dd", {}, inputs.config || "not recorded")),
    h("div", { class: "note" }, "Command"), pre, cmd && copy, status);
}

// ---------- values, key by key ----------
function canonical(v) {
  if (Array.isArray(v)) return `[${v.map(canonical).join(",")}]`;
  if (v && typeof v === "object") return `{${Object.keys(v).sort().map((k) => `${JSON.stringify(k)}:${canonical(v[k])}`).join(",")}}`;
  return JSON.stringify(v);
}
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
// what a path holds under a parent, as keys and indices: "[0].wait_info.field" -> [0, "wait_info", "field"]
function pathSegments(rest) {
  const out = [];
  for (const m of String(rest).matchAll(/\[(\d+)\]|\.?([^.[\]]+)/g)) out.push(m[1] === undefined ? m[2] : Number(m[1]));
  return out;
}
// rows of an A/B table: every key either side has, in the order they first appear; a key one side lacks is undefined
function diffRows(a, b) {
  const ma = new Map(a || []), mb = new Map(b || []);
  return [...new Set([...ma.keys(), ...mb.keys()])].map((k) => ({ key: k, a: ma.get(k), b: mb.get(k), same: ma.get(k) === mb.get(k) }));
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
      : h("p", { class: "note", "data-ui": "Differences Only Toggle" }, `${names[0]} and ${names[1]} match on all ${rows.length} keys.`),
    h("div", { class: "scroll" }, table));
}
// a <details> whose body is built the first time it opens
function lazyDetails(summary, body, attrs) {
  const d = h("details", attrs || {}, h("summary", {}, summary));
  d.addEventListener("toggle", () => { if (d.open && d.childElementCount === 1) d.append(body()); });
  return d;
}
function fieldValue(v) {
  if (v === undefined || v === null) return h("span", { class: "nr" }, "not recorded");
  if (!Array.isArray(v)) return h("span", { class: "mono" }, typeof v === "string" ? v : typeof v === "object" ? readableJson(v) : canonical(v));
  if (v.length <= 6) return h("span", { class: "mono" }, v.map((x) => (typeof x === "string" ? x : canonical(x))).join(", "));
  return h("details", {}, h("summary", {}, `${v.length} values`), h("div", { class: "mono" }, v.map((x) => (typeof x === "string" ? x : canonical(x))).join(", ")));
}
function copyButton(text, label) {
  const status = h("span", { class: "status", role: "status" });
  return [h("button", { type: "button", class: "copy", "data-ui": "Copy Key Button", onclick: async () => {
    try { await navigator.clipboard.writeText(text); status.textContent = " copied"; } catch { status.textContent = ` ${text}`; }
  } }, label), status];
}
function fieldsTable(rows, group) {
  return h("table", { class: "fptable", "data-ui": "Declared Fields Table", "data-ui-of": group },
    h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Field"), h("th", { scope: "col" }, "Value"))),
    h("tbody", {}, rows.map((f) => h("tr", {}, h("th", { scope: "row" }, f.title || fieldName(f.field)), h("td", {}, fieldValue(f.value))))));
}
// one line: what the key names, the key itself (short, full on hover), copy, and the button that opens the drawer
function keyLine(name, key, groups) {
  return h("div", { class: "fp", "data-ui": "Key Line", "data-ui-of": name },
    h("span", { class: "fp-name" }, name),
    h("code", { class: "fp-hash", title: key, "data-ui": "Key Hash" }, String(key).slice(0, 12)),
    copyButton(key, "Copy"),
    h("button", { type: "button", class: "copy", "data-ui": "Declared Fields Button",
      onclick: () => openDrawer(name, key, groups()) }, "Fields"));
}
// The binary, the host and the rundef's inputs as drawer groups: [{ group, rows: [{field, title, value}] }].
function blobGroups(doc) {
  const spec = DATA.spec || {};
  const b = binaryOf(doc.rundef.binary) || {}, x = hostOf(doc.rundef.host) || {};
  const rows = (fields, src, pre) => fields.map((f) => ({ field: f, title: pre ? `${pre} ${fieldName(f)}` : fieldName(f), value: src[f] }));
  return [
    { group: "Binary", rows: rows(spec.binary || [], b) },
    ...(spec.host || []).map((side) => ({ group: `Host, ${side}`, rows: rows(spec.host_facts || [], x[side] || {}, "") })),
    { group: "Inputs", rows: (spec.inputs || []).map((f) => ({ field: f, title: fieldName(f), value: (doc.rundef.inputs || {})[f] })) },
  ];
}
let drawerOpener = null;
function openDrawer(title, key, groups) {
  const d = document.getElementById("drawer");
  drawerOpener = document.activeElement;
  d.replaceChildren(...[
    h("div", { class: "drawer-head" }, h("h2", { id: "drawer-title", "data-ui": "Drawer Title" }, title),
      h("button", { type: "button", class: "copy", "data-ui": "Drawer Close Button", onclick: closeDrawer, "aria-label": "Close" }, "Close")),
    h("p", {}, h("code", { class: "fp-full", "data-ui": "Drawer Full Key" }, key)),
    groups.map((g) => {
      const rows = g.rows.filter((f) => f.value !== undefined && f.value !== null);
      return rows.length ? [h("h3", { "data-ui": "Drawer Group Heading", "data-ui-of": g.group }, g.group), fieldsTable(rows, g.group)] : null;
    }),
    (() => {
      const missing = groups.flatMap((g) => g.rows).filter((f) => f.value === undefined || f.value === null);
      return missing.length ? [h("h3", { "data-ui": "Drawer Group Heading", "data-ui-of": "Not recorded" }, "Not recorded"),
        h("p", { class: "note", "data-ui": "Declared Not Recorded" }, missing.map((f) => f.title).join(", "))] : null;
    })(),
  ].flat(Infinity).filter(Boolean));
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

// ---------- boot ----------
// load the index, then hand over to the page's template
function start(init) {
  load().then(() => {
    if (DATA.results.length) return init();
    document.getElementById("meta").textContent = "0 results";
    document.getElementById("out").replaceChildren(h("p", { "data-ui": "Empty Note" }, "No results are published yet."));
  }).catch(dataError);
}
// what every page's data line says: how much of the published data it loaded
const dataLine = () => `${DATA.cells.length} ${DATA.cells.length === 1 ? "cell" : "cells"} · ${DATA.results.length} `
  + `${DATA.results.length === 1 ? "result" : "results"} · ${scenarios().length} ${scenarios().length === 1 ? "scenario" : "scenarios"}`;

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
