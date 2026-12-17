/* Compare: two rundefs over every cell of one set, as a heat map. A set is a scenario, and A and B are two
   rundefs over it (rundefGroups): every result that shares a binary, a host shape, a harness and a
   load generator, split so it names one result per cell. Each cell is B against A in the tab's metric: the
   95% interval from web/model.js against a flat bar. The left table holds the cell fields, the right one a tile
   per cell under the column fields; each column level has a checkbox per value, and a column or row left with
   no reading is dropped. The counts read the tiles shown. Needs common.js, model.js.
   URL: #s=<set>&a=<rundef key>&b=<rundef key>&m=<tab>&cols=<field>,<field>&x.<field>=<value hidden>...
        a side may also be a result's fingerprint, which reads as the rundef that result is in (compareHref) */
"use strict";

// the tabs Compare reads: throughput and the two latencies
const COMPARE_TABS = TABS.filter(([t]) => t !== "mem");
// the bar, relative only: a change inside +-BAR_PCT is within
const BAR_PCT = 2;
const HIDE_PREFIX = "x.";
const SEP = "\u0001";
const MISSING = "\u2014";

let S = { s: null, a: null, b: null, m: "tps", cols: [], hide: {} };

function parseHash(hash) {
  const p = new URLSearchParams((hash || "").replace(/^#/, ""));
  const hide = {};
  for (const [k, v] of p) if (k.startsWith(HIDE_PREFIX)) (hide[k.slice(HIDE_PREFIX.length)] ||= []).push(v);
  const m = COMPARE_TABS.some(([t]) => t === p.get("m")) ? p.get("m") : "tps";
  return { s: p.get("s") || null, a: p.get("a") || null, b: p.get("b") || null, m,
    cols: (p.get("cols") || "").split(",").filter(Boolean), hide };
}
function toHash(st) {
  const p = new URLSearchParams();
  if (st.s) p.set("s", st.s);
  if (st.a) p.set("a", st.a);
  if (st.b) p.set("b", st.b);
  if (st.m && st.m !== "tps") p.set("m", st.m);
  if (st.cols && st.cols.length) p.set("cols", st.cols.join(","));
  for (const f of Object.keys(st.hide || {}).sort()) for (const v of st.hide[f]) p.append(`${HIDE_PREFIX}${f}`, v);
  return `#${p}`;
}

// ---------- rundefs over a set ----------
// Compare's two sides. A rundef over a set is every result that shares a binary, a host shape, a harness and
// a load generator, split by the server settings that tell two of its results of one cell apart (tiering on
// and off), so it names one result per cell where only a server setting tells them apart. Its key is the
// model's key of all that.
// the host shape two results must share: the server's instance type and the client's
const shapeText = (hk) => {
  const x = hostOf(hk) || {};
  return ["server", "client"].map((s) => (x[s] || {}).instance_type || "not recorded").join(" + ");
};
const baseKey = (r) => {
  const i = r.inputs || {};
  return [r.binary, shapeText(r.host), i.harness || "", String(i.load_generator || "").split(" ")[0]];
};
// every rundef over a set, by key, built once per index
function rundefGroups() {
  if (rundefGroups.of === DATA.results) return rundefGroups.out;
  const bases = new Map();
  for (const r of DATA.results) {
    const b = JSON.stringify(baseKey(r));
    if (!bases.has(b)) bases.set(b, new Map());
    const cells = bases.get(b);
    if (!cells.has(r.cell)) cells.set(r.cell, []);
    cells.get(r.cell).push(r);
  }
  const groups = new Map();
  for (const [b, cells] of bases) {
    const split = new Set();
    for (const rs of cells.values()) {
      if (rs.length < 2) continue;
      const paths = new Set(rs.flatMap((r) => Object.keys((r.inputs || {}).server_config || {})));
      for (const p of paths) if (new Set(rs.map((r) => canonical(((r.inputs || {}).server_config || {})[p] ?? null))).size > 1) split.add(p);
    }
    const keys = [...split].sort();
    for (const rs of cells.values()) for (const r of rs) {
      const settings = keys.map((p) => [p, ((r.inputs || {}).server_config || {})[p] ?? null]);
      const key = modelKey({ base: JSON.parse(b), settings });
      if (!groups.has(key)) groups.set(key, { key, base: JSON.parse(b), settings, cells: new Map() });
      const g = groups.get(key);
      if (!g.cells.has(r.cell)) g.cells.set(r.cell, []);
      g.cells.get(r.cell).push(r);
    }
  }
  for (const g of groups.values()) {
    g.binary = g.base[0];
    g.shape = g.base[1];
    g.last = Math.max(...[...g.cells.values()].flat().map((r) => when(r.last)));
  }
  const all = [...groups.values()];
  for (const g of all) g.label = rundefLabel(g, all);
  rundefGroups.of = DATA.results;
  rundefGroups.out = groups;
  return groups;
}
// A rundef in words: the branch (a lineage generation by its own last part) and the commit, then the harness
// or the host shape where the binary has rundefs on more than one, then the settings it was split by.
function rundefLabel(g, all) {
  const b = binaryOf(g.binary) || {};
  const ref = b.ref || "";
  let s = binaryLabel(g.binary);
  if (ref.startsWith("generation/") && s.startsWith(ref)) s = ref.split("/").pop() + s.slice(ref.length);
  const same = all.filter((x) => x.binary === g.binary);
  if (new Set(same.map((x) => x.base[2])).size > 1) s += ` \u00b7 harness ${String(g.base[2]).slice(0, 8) || "not recorded"}`;
  if (new Set(same.map((x) => x.shape)).size > 1) s += ` \u00b7 ${g.shape}`;
  // the settings it was split by: an on/off switch first, then each setting that tells it from the most of
  // its base's other rundefs it is not yet told from, until it is told from all of them
  const kin = all.filter((x) => x !== g && canonical(x.base) === canonical(g.base));
  const valueIn = (x, p) => canonical(x.settings.find(([q]) => q === p)?.[1] ?? null);
  const text = ([p, v]) => ` \u00b7 ${p} ${v == null ? "not set" : typeof v === "string" ? v : canonical(v)}`;
  const picked = g.settings.filter(([p]) => /enabled/.test(p)).slice(0, 1);
  let left = kin.filter((x) => picked.every(([p, v]) => valueIn(x, p) === canonical(v ?? null)));
  while (left.length) {
    const best = g.settings.filter((kv) => !picked.includes(kv))
      .map((kv) => [kv, left.filter((x) => valueIn(x, kv[0]) !== canonical(kv[1] ?? null)).length])
      .sort((x, y) => y[1] - x[1])[0];
    if (!best || !best[1]) break;
    picked.push(best[0]);
    left = left.filter((x) => valueIn(x, best[0][0]) === canonical(best[0][1] ?? null));
  }
  return s + picked.map(text).join("");
}
const groupOf = (key) => (key ? rundefGroups().get(key) || null : null);
// the rundef a result is in
function groupOfResult(fp) {
  const r = DATA.byFp.get(fp);
  if (!r) return null;
  for (const g of rundefGroups().values()) if ((g.cells.get(r.cell) || []).includes(r)) return g;
  return null;
}
const setCells = (s) => DATA.cells.filter((c) => c.scenario === s);
// the rundefs that ran a set, most cells first, with how many of its cells each holds
function setRundefs(s) {
  const keys = new Set(setCells(s).map((c) => c.key));
  return [...rundefGroups().values()].map((g) => ({ g, n: [...g.cells.keys()].filter((k) => keys.has(k)).length }))
    .filter((x) => x.n).sort((x, y) => y.n - x.n || x.g.label.localeCompare(y.g.label, "en", { numeric: true }));
}
const shared = (s, a, b) => setCells(s).filter((c) => a.cells.has(c.key) && b.cells.has(c.key)).length;
// A set's default pair. A: the base branch's (unstable) rundef with the most cells, the newest of those first,
// else the set's widest rundef. B: the newest rundef on A's host shape that shares the most cells with A.
function defaultPair(s) {
  const rs = setRundefs(s);
  if (!rs.length) return [null, null];
  const top = (xs) => xs.sort((x, y) => y.n - x.n || y.g.last - x.g.last)[0];
  const base = rs.filter((x) => ((binaryOf(x.g.binary) || {}).ref || "") === "unstable");
  const a = top(base.length ? base : rs.slice()).g;
  const bs = rs.filter((x) => x.g !== a && x.g.shape === a.shape).map((x) => ({ g: x.g, n: shared(s, a, x.g) }))
    .filter((x) => x.n);
  return [a.key, bs.length ? top(bs).g.key : a.key];
}

// ---------- one cell, B against A ----------
// the results one rundef holds in a cell
const resultsIn = (g, c) => (g ? g.cells.get(c.key) || [] : []);
// What one cell reads: null when a side has no result in it, else { c, j } with the comparison or { c, why }.
function cellPair(c, ga, gb) {
  const as = resultsIn(ga, c), bs = resultsIn(gb, c);
  if (!as.length || !bs.length) return null;
  if (as.length > 1) return { c, why: `A names ${as.length} results of this cell` };
  if (bs.length > 1) return { c, why: `B names ${bs.length} results of this cell` };
  if (ga.shape !== gb.shape) return { c, why: `not comparable: different host shape ${ga.shape} vs ${gb.shape}` };
  return { c, a: as[0], b: bs[0] };
}
// B against A in one metric: the model's interval (paired over blocks when both sides record them over 2 or
// more session units) against a flat bar of +-BAR_PCT, in the metric's own direction
function judgeReps(aReps, bReps, metric, op) {
  const sa = modelSessions(aReps, metric), sb = modelSessions(bReps, metric);
  if (!sa.size || !sb.size) return { status: "invalid", why: `no ${mlabel(metric)} on ${sa.size ? "B" : "A"}` };
  const blocks = sa.size >= CI_MIN_SESSIONS && sb.size >= CI_MIN_SESSIONS ? modelPairs(aReps, bReps, metric) : new Map();
  let iv;
  try {
    iv = blocks.size >= CI_MIN_SESSIONS ? modelPairedInterval(blocks, { op }) : modelInterval(sa, sb, { op });
  } catch (e) {
    return { status: "invalid", why: e.message };
  }
  return { status: modelClassify(iv.lo, iv.hi, -BAR_PCT, BAR_PCT, operatorOf(metric)), pct: iv.delta_pct,
    lo: iv.lo, hi: iv.hi, a: modelMedian(modelValues(aReps, metric)), b: modelMedian(modelValues(bReps, metric)), metric };
}
const judged = new Map();
function judgePair(v, tab, docs) {
  const metric = tabMetric(tab, [v.a, v.b]);
  const key = `${v.a.rundef}:${v.b.rundef}:${metric}`;
  if (!judged.has(key))
    judged.set(key, judgeReps(docs.get(v.a.rundef).reps, docs.get(v.b.rundef).reps, metric, operatingPoint(v.c.identity)));
  return judged.get(key);
}
// every cell of the set both sides hold, judged: { c, j } or { c, why }
function readings(st, docs) {
  const ga = groupOf(st.a), gb = groupOf(st.b);
  return setCells(st.s).map((c) => cellPair(c, ga, gb)).filter(Boolean).map((v) => {
    if (v.why) return v;
    const j = judgePair(v, st.m, docs);
    return j.status === "invalid" ? { c: v.c, why: j.why } : { c: v.c, j };
  });
}
// A set reads hundreds of result files, so they are fetched a few at a time and a failed fetch is tried again:
// one dropped request must not cost the whole view.
const FETCH_AT_ONCE = 16;
const FETCH_TRIES = 3;
const getResultAgain = (fp, n = FETCH_TRIES) => getResult(fp).catch((e) => (n > 1 ? getResultAgain(fp, n - 1) : Promise.reject(e)));
// the result files the cells need, by fingerprint
async function pairDocs(st) {
  const ga = groupOf(st.a), gb = groupOf(st.b);
  const fps = [...new Set(setCells(st.s).map((c) => cellPair(c, ga, gb)).filter((v) => v && !v.why)
    .flatMap((v) => [v.a.rundef, v.b.rundef]))];
  const out = new Map();
  let next = 0;
  const worker = async () => {
    while (next < fps.length) {
      const d = await getResultAgain(fps[next++]);
      out.set(d.rundef.fingerprint, d);
    }
  };
  await Promise.all(Array.from({ length: Math.min(FETCH_AT_ONCE, fps.length) }, worker));
  return out;
}
// a cell that is not read counts as the model's own word for why: not comparable, or invalid
const statusOf = (v) => (v.j ? v.j.status : /^not comparable/.test(v.why) ? "not comparable" : "invalid");

// ---------- the table: rows by cell fields, columns by the column levels ----------
const fieldText = (v) => (v == null ? MISSING : typeof v === "number" ? v.toLocaleString("en-US") : String(v));
const fv = (c, f) => fieldText((c.identity || {})[f]);
const numOf = (x) => Number(String(x).replace(/,/g, ""));
const valCmp = (a, b) => {
  const x = numOf(a), y = numOf(b);
  if (!isNaN(x) && !isNaN(y)) return x - y;
  return String(a).localeCompare(String(b), "en", { numeric: true });
};
// a field's values over every cell of the set, in order, as the checkboxes list them
const setValues = (s, f) => [...new Set(setCells(s).map((c) => fv(c, f)))].sort(valCmp);
// Hand-written names for a cell (workload: unif80-v128 holds the read %, access pattern and data size the cell
// fields hold too), not cell fields. One is never a column, and is a row field only where the cell fields leave
// two readings in one tile.
const LABEL_FIELDS = ["workload"];
// The heat map's layout over every reading `all` holds. levels[0] is the Columns field and each further level
// sits outside it. A varying field that one level's values fix (clients follows pipeline, keyspace follows data
// size) rides in that level's header, the outermost such level. Rows carry every other field. `hide` lists the
// unchecked values per field: those readings are dropped, then every column and row left with no reading.
function pivot(all, s, want, hide) {
  const fields = identityFields(s);
  const varies = (f) => new Set(all.map((v) => fv(v.c, f))).size > 1;
  const varying = fields.filter((f) => !LABEL_FIELDS.includes(f) && varies(f));
  const levels = [];
  for (const f of want || []) if (varying.includes(f) && !levels.includes(f)) levels.push(f);
  if (!levels.length && varying.length) levels.push(varying.includes("io_threads") ? "io_threads" : varying[varying.length - 1]);
  const tie = new Map();
  for (const f of varying) {
    if (levels.includes(f)) continue;
    for (let k = levels.length - 1; k >= 0; k--) {
      const m = new Map();
      const fixed = all.every((v) => {
        const g = levels.slice(k).map((x) => fv(v.c, x)).join(SEP), x = fv(v.c, f);
        return m.has(g) ? m.get(g) === x : (m.set(g, x), true);
      });
      if (fixed) { tie.set(f, { k, m }); break; }
    }
  }
  let rowFields = fields.filter((f) => !levels.includes(f) && !tie.has(f) && varying.includes(f));
  // two readings in one tile are two cells only a label tells apart: the label comes back as a row field
  const tile = (v, fs) => [...fs, ...levels].map((f) => fv(v.c, f)).join(SEP);
  const merges = (fs) => new Set(all.map((v) => tile(v, fs))).size < all.length;
  if (merges(rowFields)) rowFields = fields.filter((f) => rowFields.includes(f) || (LABEL_FIELDS.includes(f) && varies(f)));
  const vs = all.filter((v) => levels.every((f) => !(hide[f] || []).includes(fv(v.c, f))));
  const vals = levels.map((f) => [...new Set(vs.map((v) => fv(v.c, f)))].sort(valCmp));
  // a leaf column is kept only where some reading sits under it, at every level
  const has = new Set();
  for (const v of vs) { const t = levels.map((f) => fv(v.c, f)); for (let k = 0; k < t.length; k++) has.add(t.slice(k).join(SEP)); }
  let combos = [[]];
  for (let k = levels.length - 1; k >= 0; k--) {
    combos = combos.flatMap((pre) => vals[k].map((x) => [x, ...pre])).filter((t) => has.has(t.join(SEP)));
  }
  const rows = new Map();
  for (const v of vs) {
    const key = rowFields.map((f) => fv(v.c, f)).join(SEP);
    if (!rows.has(key)) rows.set(key, { vals: rowFields.map((f) => fv(v.c, f)), at: new Map() });
    rows.get(key).at.set(levels.map((f) => fv(v.c, f)).join(SEP), v);
  }
  const order = [...rows.values()].sort((x, y) => {
    for (let i = 0; i < x.vals.length; i++) { const d = valCmp(x.vals[i], y.vals[i]); if (d) return d; }
    return 0;
  });
  return { varying, levels, rowFields, combos, cols: combos.map((t) => t.join(SEP)), rows: order,
    tied: [...tie.keys()], tie, vs };
}
// the header text of an outer group: its own value, then the fields it fixes
const tiedText = (p, t, k) => [...p.tie]
  .filter(([, x]) => x.k === k).map(([f, x]) => [f, x.m.get(t.slice(k).join(SEP))])
  .filter(([, x]) => x != null && x !== MISSING).map(([f, x]) => `${fieldTitle(f)} ${x}`).join(" \u00b7 ");
const groupLabel = (p, t, k) => [`${fieldTitle(p.levels[k])} ${t[k]}`, tiedText(p, t, k)].filter(Boolean).join(" \u00b7 ");
// stretches of leaf columns that share their values from level k outward: one header cell each
function spans(p, k) {
  const out = [];
  p.combos.forEach((t, i) => {
    const key = t.slice(k).join(SEP);
    if (out.length && out[out.length - 1].key === key) out[out.length - 1].n++;
    else out.push({ key, t, i, n: 1 });
  });
  return out;
}

// ---------- drawing ----------
const pctText = (v) => `${v >= 0 ? "+" : "\u2212"}${Math.abs(v).toFixed(1)}%`;
const STATUS_TEXT = { faster: "Faster", slower: "Slower", within: "Within bar", unclear: "Unclear" };
const shadeT = (x) => Math.min(1, Math.max(0, Math.log(x / 0.5) / Math.log(100 / 0.5)));
const inkBand = (x) => (x <= 2 ? 1 : x <= 25 ? 2 : 3);
// A tile's shade: the change's size and direction on the ramp, the bar's band neutral, unclear off the ramp.
function tileShade(j) {
  if (!j) return { cls: "sc-void" };
  if (j.status === "unclear") return { cls: "sc-unclear" };
  if (j.status === "within") return { cls: "sc-mid" };
  const worse = higherBetter(j.metric) ? j.pct < 0 : j.pct > 0;
  const x = Math.abs(j.pct);
  return { cls: worse ? "sc-worse" : "sc-better",
    style: `--t: ${shadeT(x).toFixed(3)}; color: var(--sc-ink-${worse ? "dn" : "up"}-${inkBand(x)})` };
}
const tileTip = (v) => {
  if (!v.j) return v.why;
  const u = munit(v.j.metric);
  return `${STATUS_TEXT[v.j.status]} \u00b7 ${pctText(v.j.pct)} \u00b7 95% interval ${pctText(v.j.lo)} to ${pctText(v.j.hi)}`
    + ` \u00b7 A ${exact(v.j.a, u)} \u00b7 B ${exact(v.j.b, u)} \u00b7 bar \u00b1${BAR_PCT}%`;
};
// the focus goes back to the control that asked for the redraw
let refocus = null;
const go = (patch, focus) => { refocus = focus || null; S = { ...S, ...patch }; location.hash = toHash(S); return render(); };

function setPicker(st) {
  const sets = scenarios().filter((s) => setRundefs(s).length);
  return h("label", { class: "control", "data-ui": "Compare Set Picker" }, h("span", {}, "Benchmark set"),
    h("select", { id: "pick-set", onchange: (e) => go({ s: e.target.value, a: null, b: null, cols: [], hide: {} }, "#pick-set") },
      sets.map((s) => h("option", { value: s, selected: s === st.s }, `${s} (${setCells(s).length} cells)`))));
}
function rundefPicker(st, side) {
  const id = `pick-${side.toLowerCase()}`;
  return h("label", { class: "control", "data-ui": "Compare Rundef Picker", "data-ui-of": side }, h("span", {}, `${side} rundef`),
    h("select", { id, onchange: (e) => go({ [side.toLowerCase()]: e.target.value }, `#${id}`) },
      setRundefs(st.s).map(({ g, n }) => h("option", { value: g.key, selected: g.key === st[side.toLowerCase()] }, `${g.label} (${n} cells)`))));
}
function legend() {
  const tick = (x, dir) => h("b", { class: dir === "dn" ? "sc-worse" : "sc-better",
    style: `--t: ${shadeT(x).toFixed(3)}; color: var(--sc-ink-${dir}-${inkBand(x)})` }, `${x}%`);
  return h("div", { class: "legend hm-legend", "data-ui": "Compare Legend" },
    h("span", { class: "k" }, "worse", h("span", { class: "ramp" }, [100, 25, 5, 2].map((x) => tick(x, "dn")),
      h("b", { class: "sc-mid", style: "color: var(--sc-ink-page)" }, "0"), [2, 5, 25, 100].map((x) => tick(x, "up"))), "better"),
    h("span", { class: "k" }, h("span", { class: "sw sc-mid" }), `within ${BAR_PCT}% bar`),
    h("span", { class: "k" }, h("span", { class: "sw sc-unclear" }), "unclear"));
}
// the Columns dropdown, one dropdown per outer level (each with its remove button), then '+' while a field is
// left to add; under each level a checkbox per value of its field
function columnControls(p, st) {
  const set = (levels, focus) => go({ cols: levels }, focus);
  const sel = (k) => {
    const others = p.levels.filter((_, n) => n !== k);
    return h("select", { "data-ui": "Column Level Picker", "data-ui-of": String(k + 1), "data-level": k,
      "aria-label": k ? `Outer columns, level ${k + 1}` : "Columns",
      onchange: (e) => set(p.levels.map((f, n) => (n === k ? e.target.value : f)), `select[data-level="${k}"]`) },
    p.varying.filter((f) => !others.includes(f)).map((f) => h("option", { value: f, selected: f === p.levels[k] }, fieldTitle(f))));
  };
  const boxes = (k) => {
    const f = p.levels[k], off = st.hide[f] || [];
    const flip = (x, on) => go({ hide: { ...st.hide, [f]: on ? off.filter((y) => y !== x) : [...off, x] } },
      `.vals input[data-field="${CSS.escape(f)}"][data-value="${CSS.escape(x)}"]`);
    return h("div", { class: "vals", role: "group", "aria-label": `${fieldTitle(f)} columns shown`, "data-ui": "Column Values", "data-ui-of": f },
      setValues(st.s, f).map((x) => h("label", {},
        h("input", { type: "checkbox", "data-field": f, "data-value": x, checked: !off.includes(x),
          onchange: (e) => flip(x, e.target.checked) }), x)));
  };
  const free = p.varying.filter((f) => !p.levels.includes(f));
  return h("div", { class: "colsel", "data-ui": "Column Levels" },
    h("div", { class: "control" }, h("span", {}, "Columns"), sel(0), boxes(0)),
    p.levels.slice(1).map((_, n) => h("div", { class: "control" }, h("span", {}, n ? `Outer columns ${n + 1}` : "Outer columns"),
      h("span", { class: "olv" }, sel(n + 1),
        h("button", { type: "button", class: "xbtn", "data-ui": "Column Remove Button", "aria-label": `Remove the column level ${fieldTitle(p.levels[n + 1])}`,
          title: "Remove this column level", onclick: () => set(p.levels.filter((_, m) => m !== n + 1), 'select[data-level="0"]') }, "\u00d7")),
      boxes(n + 1))),
    free.length ? h("div", { class: "control" }, h("span", { "aria-hidden": "true" }, "\u00a0"),
      h("button", { type: "button", class: "addbtn", id: "add-level", "data-ui": "Column Add Button", "aria-label": "Add an outer column level",
        title: "Add an outer column level",
        onclick: () => set([...p.levels, free.includes("pipeline") ? "pipeline" : free[0]], "#add-level") }, "+")) : null);
}
// two tables side by side with aligned rows: the cell fields on the left, a tile per cell on the right
function heatMap(p) {
  const L = p.levels.length;
  const gs = new Set(L > 1 ? spans(p, 1).slice(1).map((s) => s.i) : []);
  const gcls = (i, base) => [base, gs.has(i) ? "gs" : null].filter(Boolean).join(" ") || null;
  const where = (t) => t.map((x, k) => `${fieldTitle(p.levels[k])} ${x}`).reverse().join(", ");
  const span = Math.max(1, p.rowFields.length);
  // the fields the Columns values fix, in a header row of their own under those values
  const leafTie = L && [...p.tie.values()].some((x) => x.k === 0);
  const fields = h("table", { class: "sp fields", "data-ui": "Compare Cell Fields" },
    h("thead", {}, h("tr", { class: "cg" }, h("th", { colspan: span, scope: "colgroup" }, "Cell")),
      Array.from({ length: L - 1 + (leafTie ? 1 : 0) }, () => h("tr", { class: "gap", "aria-hidden": "true" }, h("th", { colspan: span }))),
      h("tr", {}, p.rowFields.map((f) => h("th", { scope: "col" }, fieldTitle(f))))),
    h("tbody", {}, p.rows.map((r) => h("tr", {}, r.vals.map((x) => h("td", {}, x))))));
  const outer = [];
  for (let k = L - 1; k >= 1; k--)
    outer.push(h("tr", { class: "cg" }, spans(p, k).map((s) => h("th", { colspan: s.n, scope: "colgroup", class: gcls(s.i) }, groupLabel(p, s.t, k)))));
  const inner = h("tr", { class: "cg" }, (L > 1 ? spans(p, 1) : [{ i: 0, n: p.combos.length }]).map((s) =>
    h("th", { colspan: s.n, scope: "colgroup", class: gcls(s.i) }, L ? fieldTitle(p.levels[0]) : "Change")));
  const tiles = h("table", { class: "sp tiles", "data-ui": "Compare Heat Map" },
    h("thead", {}, outer, inner,
      h("tr", { class: leafTie ? "lv" : null }, p.combos.map((t, i) => h("th", { scope: "col", class: gcls(i), title: where(t) || null }, L ? t[0] : "B against A"))),
      leafTie ? h("tr", { class: "tie" }, p.combos.map((t, i) => h("th", { scope: "col", class: gcls(i) }, tiedText(p, t, 0)))) : null),
    h("tbody", {}, p.rows.map((r) => h("tr", {}, p.cols.map((col, i) => {
      const v = r.at.get(col);
      if (!v) return h("td", { class: gcls(i, "tile empty") }, "no data");
      const sc = tileShade(v.j);
      const rw = r.vals.map((x, n) => `${fieldTitle(p.rowFields[n])} ${x}`).join(", ");
      return h("td", { class: gcls(i, `tile ${sc.cls}`), style: sc.style || null, title: tileTip(v),
        "aria-label": `${[rw, where(p.combos[i])].filter(Boolean).join(", ")}: ${tileTip(v)}` }, v.j ? pctText(v.j.pct) : "not read");
    })))));
  return h("div", { class: "scroll" }, h("div", { class: "split" }, fields, tiles));
}

function draw(docs) {
  const out = document.getElementById("out");
  const all = readings(S, docs);
  const p = pivot(all, S.s, S.cols, S.hide);
  document.getElementById("meta").textContent = `${dataLine()} \u00b7 ${all.length} of ${setCells(S.s).length} cells read`;
  out.replaceChildren(...[
    noticeBlock(notes),
    tabBar(S.m, (t) => go({ m: t }), COMPARE_TABS),
    legend(),
    !all.length ? h("p", { class: "note", "data-ui": "Empty Note" }, "A and B share no cell in this set.")
      : h("section", { class: "block", "data-ui": "Compare Table" },
        classCountsLine(p.vs.map(statusOf), { one: "cell", many: "cells" }),
        p.levels.length ? columnControls(p, S) : null,
        p.vs.length ? heatMap(p) : h("p", { class: "note", "data-ui": "Empty Note" }, "Every column is unchecked.")),
  ].filter(Boolean));
  out.removeAttribute("aria-busy");
  if (refocus) { const e = document.querySelector(refocus); if (e) e.focus(); refocus = null; }
}

// a side as the address names it: a rundef's key, or a result's fingerprint, which reads as its rundef's
const sideKey = (x) => (x && !groupOf(x) && DATA.byFp.has(x) ? groupOfResult(x).key : x);
// what the page did with a link it could not open as given
let notes = [];
function render() {
  const out = document.getElementById("out");
  const sets = scenarios().filter((s) => setRundefs(s).length);
  notes = [];
  // no set in the link opens the default one; a set the data does not hold opens it afresh and says so
  if (!sets.includes(S.s)) {
    const fresh = S.s ? { a: null, b: null, cols: [], hide: {} } : {};
    if (S.s) notes.push(`The link's set ${S.s} has no rundef to compare.`);
    S = { ...S, ...fresh, s: sets.includes("perf matrix") ? "perf matrix" : sets[0] || null };
  }
  S = { ...S, a: sideKey(S.a), b: sideKey(S.b) };
  const own = new Set(S.s ? setRundefs(S.s).map((x) => x.g.key) : []);
  for (const side of ["a", "b"]) if (S[side] && !own.has(S[side])) notes.push(`The link's rundef ${S[side]} is not one of ${S.s}'s.`);
  if (S.s && (!own.has(S.a) || !own.has(S.b))) {
    const [a, b] = defaultPair(S.s);
    S = { ...S, a: own.has(S.a) ? S.a : a, b: own.has(S.b) ? S.b : b };
  }
  document.getElementById("pickers").replaceChildren(
    h("div", { class: "selectors" }, S.s ? setPicker(S) : null),
    h("div", { class: "selectors" }, S.s ? [rundefPicker(S, "A"), rundefPicker(S, "B")] : null));
  if (!S.s) {
    out.replaceChildren(h("p", { "data-ui": "Empty Note" }, "No set has a rundef to compare."));
    return Promise.resolve();
  }
  out.setAttribute("aria-busy", "true");
  return pairDocs(S).then((docs) => draw(docs), (e) => {
    out.replaceChildren(loadError(e, () => render()));
    out.removeAttribute("aria-busy");
  });
}

start(() => {
  S = parseHash(location.hash);
  const p = render();
  // a hash this page set itself is already drawn
  onHashChange(() => {
    if (location.hash === toHash(S)) return null;
    S = parseHash(location.hash);
    return render();
  });
  return p;
});
