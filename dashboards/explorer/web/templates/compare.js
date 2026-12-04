/* Template: Compare. Series B against series A, cell by cell (TEMPLATES.md).
   A series is a build (every run file of one commit in one scenario) or one run file, and, when the scenario
   declares a variable dimension (sliceOf), one value of it: the slice. Each cell of A pairs with B's cell of the
   same scenario and cell id (the slice left out) from the run on the same setup, the fingerprint apart from the
   build; cells only one series has are listed once. */
"use strict";

let S = null;
let lastHash = "";
let notes = []; // what the link named that the published data no longer has, shown above the comparison

// ---------- series ----------
const buildKey = (b) => `${b.repo}@${b.sha}`;
const BUILD_KEY = /^[\w.-]+\/[\w.-]+@[0-9a-f]{40}$/;
// a side is { r: a build key or a run id, f: its scenario, d: the data set it is scoped to, sl: its slice }
const sideRuns = (side) => (entry(side.r) ? [entry(side.r)]
  : DATA.runs.filter((r) => buildKey(r.build) === side.r && r.families.includes(side.f) && (!side.d || r.data_set === side.d)));
const slicesOf = (side) => {
  const sl = sliceOf(side.f);
  if (!sl) return [];
  return [...new Set(sideRuns(side).flatMap((r) => r.mixes))].sort((a, b) => sl.order.indexOf(a) - sl.order.indexOf(b));
};
// every build of each scenario, newest first: [scenario, build key, its newest run]
function buildsAll() {
  const out = [];
  for (const f of families()) {
    const seen = new Set();
    for (const r of runsOf(f)) {
      const k = buildKey(r.build);
      if (!seen.has(k)) { seen.add(k); out.push([f, k, r]); }
    }
  }
  return out;
}
// B is the newest build of the first scenario off unstable; A another build on one of B's setups (the manifest's
// setup facts), unstable first, else any other build
function defaults() {
  const bs = buildsAll().filter(([f]) => f === families()[0]);
  if (!bs.length) return null;
  const b = bs.find(([, , r]) => r.build.ref !== "unstable") || bs[0];
  const setup = (r) => JSON.stringify([r.fingerprint.io_threads, r.fingerprint.cores, r.fingerprint.server, r.fingerprint.client, r.fingerprint.network_path]);
  const ofB = new Set(DATA.runs.filter((r) => buildKey(r.build) === b[1]).map(setup));
  const near = bs.filter(([, k]) => k !== b[1] && DATA.runs.some((r) => buildKey(r.build) === k && ofB.has(setup(r))));
  const a = near.find(([, , r]) => r.build.ref === "unstable") || near[0] ||
    bs.find(([, k, r]) => r.build.ref === "unstable" && k !== b[1]) || bs.find(([, k]) => k !== b[1]) || b;
  return { a: { r: a[1], f: a[0] }, b: { r: b[1], f: b[0] } };
}
// Every link the page has made still opens: a side is a build key (a shortened commit names the one it starts), a
// run id (one no longer published opens its republished run, resolveRun), or, in the first format, a scenario (s),
// a branch (ab, bb) and a short commit (ac, bc). A build side takes the data set it is scoped to in ad or bd;
// without one it holds every run of that build. What does not resolve shows the default and says so.
function parseHash(hash) {
  const q = new URLSearchParams(hash.replace(/^#/, ""));
  const d = defaults();
  notes = [];
  const legacy = (k) => {
    const ref = q.get(`${k}b`), sha = q.get(`${k}c`) || "", f = q.get("s");
    const of = (e) => e.build.sha.startsWith(sha) && (!f || e.families.includes(f));
    // the commit decides when the branch the link names is not the one the build is published under
    const r = sha && (DATA.runs.find((e) => e.build.ref === ref && of(e)) || DATA.runs.find(of));
    return r ? { r: buildKey(r.build), f: f && r.families.includes(f) ? f : r.families[0] } : null;
  };
  const side = (k, def, slDefault) => {
    const want = q.get(k), f = q.get(`${k}f`), K = k.toUpperCase();
    let x = null;
    if (want) {
      let key = BUILD_KEY.test(want) ? want : resolveBuild(want);
      let of = key ? DATA.runs.filter((e) => buildKey(e.build) === key) : [];
      if (!of.length && BUILD_KEY.test(want)) {
        // the commit is published under another repository (a fork commit, named by its own repository now)
        key = resolveBuild(want);
        of = key ? DATA.runs.filter((e) => buildKey(e.build) === key) : [];
        if (of.length) notes.push(`${K}: the link's ${want} is published as ${key}.`);
      }
      if (of.length) x = { r: key, f: of.some((e) => e.families.includes(f)) ? f : of[0].families[0] };
      else {
        const run = resolveRun(want); // one run file
        if (run.id) x = { r: run.id, f: entry(run.id).families[0] };
        if (run.note) notes.push(`${K}: ${run.note}`);
        if (!run.id) notes.push(`${K} shows the default: the link's ${want} is not in the published data.`);
      }
    } else if (q.has(`${k}b`)) {
      x = legacy(k);
      if (!x) notes.push(`${K} shows the default: the link's ${q.get(`${k}b`)} ${q.get(`${k}c`) || ""} is not in the published data.`);
    }
    x = x || def;
    // a build side scoped to one data set: only that data set's runs of the build. A run id carries its own data
    // set, so it takes none; a name no run of the build was published under is said and left out
    const ds = q.get(`${k}d`);
    if (ds && !entry(x.r)) {
      if (DATA.runs.some((e) => buildKey(e.build) === x.r && e.families.includes(x.f) && e.data_set === ds)) x = { ...x, d: ds };
      else notes.push(`${K} shows every run of its build: the link's data set ${ds} has no run of it.`);
    }
    const sls = slicesOf(x), lk = q.get(`${k}l`);
    const sl = !sls.length ? null : sls.includes(lk) ? lk : sls.includes(slDefault) ? slDefault : sls[0];
    return { ...x, sl };
  };
  const a = side("a", d.a, "none");
  // B's slice defaults to A's; a link that names no B takes one that shares cells with A
  const b = q.has("b") || q.has("bb") ? side("b", d.b, a.sl) : repick(a, side("b", d.b, a.sl));
  const cell = /^[0-9a-f]{8}$/.test(q.get("cell") || "") ? q.get("cell") : "";
  const num = (k) => { const v = Number(q.get(k)); return q.has(k) && Number.isFinite(v) && v >= 0 ? v : null; };
  // the open cell's over-time state, in the keys Cells over time uses: the series not shown (off) and the sides
  // whose line is off (hide, each <run id>/<cell id>)
  const off = new Set((q.get("off") || "").split(",").filter(Boolean));
  const hide = new Set(q.getAll("hide").filter((k) => k.includes("/")));
  return { a, b, m: parseTab(q), bar: [num("rel"), num("abs")], cell, off, hide };
}
function toHash(st) {
  const q = new URLSearchParams();
  for (const k of ["a", "b"].filter((x) => st[x])) {
    q.set(k, st[k].r);
    if (!entry(st[k].r)) q.set(`${k}f`, st[k].f); // a run file names its scenario itself
    if (st[k].d) q.set(`${k}d`, st[k].d);
    if (st[k].sl) q.set(`${k}l`, st[k].sl);
  }
  q.set("m", st.m || "tps");
  if (st.bar && st.bar[0] != null) { q.set("rel", st.bar[0]); q.set("abs", st.bar[1]); }
  if (st.cell) q.set("cell", st.cell);
  // the open cell's over-time state only: with no cell open there is no view to carry
  if (st.cell && st.off.size) q.set("off", [...st.off].join(","));
  if (st.cell) for (const k of st.hide) q.append("hide", k);
  return "#" + q.toString();
}
// replace: change the URL without a new history entry (the bar, typed a digit at a time)
function commit(replace) {
  const hsh = toHash(S);
  if (hsh !== location.hash) { lastHash = hsh; if (replace) history.replaceState(null, "", hsh); else location.hash = hsh; }
  render();
}

// ---------- which B runs share cells with A ----------
// The cells a series has as the judge matches them, scenario and cell id with the slice left out, read from the
// manifest's cell ids, so no run file loads. shortcut: a slice is a mix (the only dimension SCENARIO_SLICE declares),
// read the cell's own field when a scenario slices by another
const KEYS = new Map();
function sideKeys(side) {
  const k = JSON.stringify(side);
  if (!KEYS.has(k)) {
    const out = new Set();
    for (const r of sideRuns(side)) for (const [mix, ids] of Object.entries((r.cell_ids || {})[side.f] || {}))
      if (!sliceOf(side.f) || mix === side.sl) for (const id of ids) out.add(`${side.f}\u0001${unslice(id, side.sl)}`);
    KEYS.set(k, out);
  }
  return KEYS.get(k);
}
const overlap = (a, b) => { const kb = sideKeys(b); let n = 0; for (const x of sideKeys(a)) if (kb.has(x)) n++; return n; };
// a picked series with its slice: the one asked for where it has it, else none, else its first
const sided = (x, want) => { const sls = slicesOf(x); return { ...x, sl: !sls.length ? null : sls.includes(want) ? want : sls.includes("none") ? "none" : sls[0] }; };
// B's picker: only what shares a cell with A, A itself left out, each labelled with how many of A's cells it has;
// the current B stays listed even when it shares none (a link opens what it names)
const valueOf = (x) => JSON.stringify({ r: x.r, f: x.f });
// every choice but A's own run files (a one-file build is its run file)
const filesOf = (x) => sideRuns(x).map((r) => r.id).sort().join();
const others = (a) => compareItems().filter((i) => filesOf(JSON.parse(i.value)) !== filesOf(a));
function bItems() {
  const m = sideKeys(S.a).size;
  const tag = (i, n) => ({ ...i, label: `${i.label} · ${n} of ${m} ${m === 1 ? "cell" : "cells"} in common` });
  const out = [];
  for (const i of others(S.a)) {
    const n = overlap(S.a, sided(JSON.parse(i.value), S.b ? S.b.sl : S.a.sl));
    if (n || (S.b && i.value === valueOf(S.b))) out.push(tag(i, n));
  }
  if (S.b && !out.some((i) => i.value === valueOf(S.b)) && entry(S.b.r)) out.unshift(tag(runItem(entry(S.b.r), S.b.f), overlap(S.a, S.b)));
  return out;
}
// The B that goes with A: the current one while it shares cells with A, else the newest other series that does on
// the current B's repository and branch, else the newest that does anywhere, else none.
function repick(a, cur) {
  if (cur && overlap(a, cur)) return cur;
  const at = cur && compareItems().find((i) => i.value === valueOf(cur));
  const ok = others(a).filter((i) => overlap(a, sided(JSON.parse(i.value), cur ? cur.sl : a.sl)));
  const pick = (at && ok.find((i) => i.repo === at.repo && i.branch === at.branch)) || ok[0];
  return pick ? sided(JSON.parse(pick.value), cur ? cur.sl : a.sl) : null;
}
// a pick on one side; a new A takes a new B when the current one shares no cells with it
function pickSide(k, v) {
  S[k] = sided(JSON.parse(v), S[k] ? S[k].sl : null);
  if (k === "a") S.b = repick(S.a, S.b);
  S.cell = "";
}

// ---------- cells and the comparison ----------
// a cell id with the slice value blanked wherever it is a segment (the set scenarios' ids carry the mix)
const unslice = (id, sl) => (sl ? id.split(".").map((x) => (x === sl ? "*" : x)).join(".") : id);
const seriesCells = (doc, side) => {
  const sl = sliceOf(side.f);
  return doc.cells.filter((c) => c.family === side.f && (!sl || c[sl.dim] === side.sl));
};

// The setups both series ran on: each of A's runs with B's run on the same setup (the fingerprint apart from the
// build fields), then each run left with the other side's closest one (the fewest other fields apart), so two
// releases whose default settings differ still pair by client, and any two run files compare. The Fingerprint
// section names the fields each pair differs in.
function setupsOf(docs) {
  const skip = buildFields();
  const vals = { a: docs.a.map((d) => fingerprint(d.run).values), b: docs.b.map((d) => fingerprint(d.run).values) };
  const apart = (i, j) => FP.fields.filter((f) => !skip.includes(f.field) &&
    canonical(vals.a[i][f.field] ?? null) !== canonical(vals.b[j][f.field] ?? null)).length;
  const cand = docs.a.flatMap((_, i) => docs.b.map((_, j) => [apart(i, j), i, j])).sort((x, y) => x[0] - y[0] || x[1] - y[1] || x[2] - y[2]);
  const ofA = new Map(), usedB = new Set();
  for (const [, i, j] of cand) if (!ofA.has(i) && !usedB.has(j)) { ofA.set(i, j); usedB.add(j); }
  // a run left over pairs with the other side's closest run that holds a cell it matches (matchIds), so a
  // variant of a config (zipf80-tiering) on one side meets the base config's run on the other, which already paired
  const usedA = new Set(ofA.keys());
  const closest = (n, pick) => cand.filter((x) => pick(x) === n).find(([, i, j]) => matchable(docs.a[i], docs.b[j]));
  const reA = docs.a.map((_, i) => i).filter((i) => !usedA.has(i)).map((i) => [i, closest(i, (x) => x[1])]).filter(([, x]) => x);
  const reB = docs.b.map((_, j) => j).filter((j) => !usedB.has(j)).map((j) => [j, closest(j, (x) => x[2])]).filter(([, x]) => x);
  for (const [i] of reA) usedA.add(i);
  for (const [j] of reB) usedB.add(j);
  return [...docs.a.map((d, i) => ({ a: d, b: ofA.has(i) ? docs.b[ofA.get(i)] : null })).filter((p) => p.b || !reA.some(([i]) => docs.a[i] === p.a)),
    ...reA.map(([i, x]) => ({ a: docs.a[i], b: docs.b[x[2]] })), ...reB.map(([j, x]) => ({ a: docs.a[x[1]], b: docs.b[j] })),
    ...docs.b.filter((_, j) => !usedB.has(j)).map((d) => ({ a: null, b: d }))];
}
// A cell's id on the other side: its own when the other run has that cell, else its base when the other run has
// that (a variant of a config, such as zipf80-tiering against zipf80), else its own
function matchIds(da, db) {
  const ids = (d, k) => new Set(seriesCells(d, S[k]).map((c) => c.id));
  const ia = ids(da, "a"), ib = ids(db, "b");
  const of = (c, other) => (other.has(c.id) ? c.id : c.base && other.has(c.base) ? c.base : c.id);
  return { a: (c) => of(c, ib), b: (c) => of(c, ia) };
}
const matchable = (da, db) => {
  const m = matchIds(da, db), ia = new Set(seriesCells(da, S.a).map(m.a));
  return seriesCells(db, S.b).some((c) => ia.has(m.b(c)));
};

// how many pairs two cells' reps make in one session: B reps with an A rep in the session (ABA ids), else reps of
// B whose pair id A also has
function sessionPairs(ca, cb, s) {
  const of = (c) => c.reps.filter((r) => r.ok && sessionOf(r.pair) === s);
  const a = of(ca), b = of(cb);
  if (!a.length) return 0;
  if ([...a, ...b].every((r) => r.pair && ABA_PAIR.test(r.pair))) return b.length;
  const ids = new Set(a.map((r) => r.pair));
  return b.filter((r) => ids.has(r.pair)).length;
}

function cellsOf(docs, setups = setupsOf(docs)) {
  // runs of one build that hold the same cell on two setups (CI at io-threads 1 and 9) keep their rows apart
  const split = [...new Set([...splitFields(docs.a, S.a.f), ...splitFields(docs.b, S.b.f)])];
  const cs = setups.flatMap((p, g) => {
    const own = p.a ? p.a.run : p.b.run;
    // a cell matched by its base carries its own id as the variant; the base cell meets its own id on the other
    // side and, apart, each variant of it there (a run holds a config and its variants: zipf80, zipf80-tiering)
    const m = p.a && p.b ? matchIds(p.a, p.b) : { a: (c) => c.id, b: (c) => c.id };
    const out = [];
    for (const k of ["a", "b"].filter((x) => p[x])) {
      const o = k === "a" ? "b" : "a", others = p[o] ? seriesCells(p[o], S[o]) : [];
      const at = (c, mid, variant) => out.push({ c, side: k, g, doc: p[k], own, mid, variant, setup: setupLabel(own, split) });
      for (const c of seriesCells(p[k], S[k])) {
        const mid = m[k](c);
        if (mid !== c.id) { at(c, mid, c.id); continue; }
        const vs = others.filter((v) => v.id !== c.id && m[o](v) === c.id);
        // on its own row too unless the other side has only variants of it
        if (!vs.length || others.some((v) => v.id === c.id)) at(c, mid, null);
        for (const v of vs) at(c, mid, v.id);
      }
    }
    return out;
  });
  const varying = ROW_DIMS.filter(([, , get]) => new Set(cs.map((x) => get(x.c))).size > 1);
  const base = (x) => [x.variant || x.c.command, ...varying.map(([, name, get]) => `${name} ${get(x.c)}`)].join(" · ");
  const cells = new Map();
  for (const x of cs) {
    // a cell id is one cell per setup (the full setup text, so cell links keep opening); one run file a side keeps
    // its old key, so its cell links still open. Cells of one id compare only when their configs match; a variant
    // is meant to differ from its base
    const id = `${x.c.family}\u0001${unslice(x.mid, S[x.side].sl)}`, tail = x.setup ? `\u0001${x.setup}` : "";
    // before a run held every config's cells, the key named no config: that key still opens the cell (cellAt)
    const was = `${id}${x.variant ? `\u0001${x.variant}` : ""}${tail}`;
    const key = x.variant ? was : `${id}\u0002${x.c.config}${tail}`;
    const k = `${key}\u0001${x.g}`;
    let y = cells.get(k);
    if (!y) { y = { key, hash: fnv(key), was: fnv(was), row: base(x), own: x.own, shape: shapeKey(x.c), a: null, b: null, ca: null, cb: null, da: null, db: null }; cells.set(k, y); }
    // shortcut: two runs of one side on one setup holding the same cell keep the first; merge their reps if
    // such runs are ever published apart (a run is every cell of a scenario one build ran in one session)
    if (y[x.side]) continue;
    y[x.side] = cellView(x.c);
    y[`c${x.side}`] = x.c;
    y[`d${x.side}`] = x.doc;
  }
  // a cell measured in several sessions shows the session it shares with the other side's cell, the reps the judge
  // pairs (the first such session); with none shared each side shows its own first
  for (const y of cells.values()) {
    if (!y.ca || !y.cb) continue;
    const sb = cellSessions(y.cb), shared = cellSessions(y.ca).filter((s) => sb.includes(s));
    const pairsIn = (s) => sessionPairs(y.ca, y.cb, s);
    const best = shared.reduce((x, s) => (x === null || pairsIn(s) >= pairsIn(x) ? s : x), null);
    if (best !== null) { y.a = cellView(y.ca, best); y.b = cellView(y.cb, best); }
  }
  // The row a page shows is the command and what varies; only cells that would share a row and shape add what
  // tells them apart: the short setup label among those cells' setups, then the data set, then the run, then the
  // cell id, as far as it takes.
  const tells = [(ys) => { const m = setupShort([...new Set(ys.map((y) => y.own))], split); return (y) => m.get(y.own.id); },
    configShort, () => (y) => (y.da || y.db).run.data_set, () => (y) => (y.da || y.db).run.id, () => (y) => (y.ca || y.cb).id];
  for (const of of tells) {
    const at = new Map();
    for (const y of cells.values()) { const k = `${y.row}\u0001${y.shape}`; at.set(k, [...(at.get(k) || []), y]); }
    for (const ys of at.values()) {
      if (ys.length < 2) continue;
      const tell = of(ys);
      if (new Set(ys.map(tell)).size > 1) for (const y of ys) if (tell(y)) y.row = `${y.row} · ${tell(y)}`;
    }
  }
  return cells;
}

// Cells on one row told apart by their scenario configs: the key whose value differs among them in the fewest
// characters (32 at most), as "<key> <value>"; none when no such key.
function configShort(ys) {
  const ls = ys.map((y) => new Map(leaves(cellConfig((y.da || y.db).run, y.ca || y.cb).inline || {})));
  const keys = [...new Set(ls.flatMap((m) => [...m.keys()]))]
    .filter((p) => ls.every((m) => m.get(p) !== undefined) && new Set(ls.map((m) => m.get(p))).size > 1)
    .map((p) => [p, Math.max(...ls.map((m) => m.get(p).length))]).filter(([, n]) => n <= 32)
    .sort((x, y) => x[1] - y[1] || x[0].length - y[0].length || x[0].localeCompare(y[0]));
  const at = new Map(ys.map((y, i) => [y, keys.length ? `${keys[0][0].split(".").pop()} ${ls[i].get(keys[0][0])}` : null]));
  return (y) => at.get(y);
}

// B against A for one metric, against that metric's bar (metrics.json: a relative % and an absolute part, in ns
// per call for throughput, else in the metric's own unit) and in its direction (better: higher or lower): paired
// reps when they share pair ids, else the medians with non-overlapping ranges. A side without the metric is
// "no data".
// ---------- ABA ----------
// A session of two builds run interleaved on one host, one cell at a time (VPB's --order aba): each B rep between
// A reps, its reps' pair ids <group>.<k> with an attempt suffix .a<n> on a rerun (benchmark.py order_pairs). Such a
// cell is judged by the lineage manager's ABA rule, lineage_manager.verdict.aba_cell, ported here as abaCell and
// tested against that function's own results (tests/fixtures/explorer/aba-cell-cases.json).
const ABA_PAIR = /\.\d+(?:\.a\d+)?$/;
const ABA_NOISY_PCT = 5, ABA_ABS_REL = 0.01;
const round = (x, d) => Math.round(x * 10 ** d) / 10 ** d;
// the A-to-A spread: the largest |A(i+1) / A(i) - 1| between consecutive A reps in time order (0 with fewer than 2)
const abaSpread = (vs) => vs.slice(1).reduce((mx, b, i) => (vs[i] ? Math.max(mx, Math.abs(b / vs[i] - 1)) : mx), 0);
// reps: [[role "A" or "B", value or null], ...] in time order. Each B rep against the mean of its nearest A rep on
// each side (one at the ends); change = median of those deltas, diff = median of the differences. Bar = max(pct,
// the A-to-A spread); the change must also pass the absolute part: gapKind "ops", min(gap, 1% of the median A
// run); else gap as given. Noisy: the A-to-A spread above 5%, and nothing else; the B-to-B spread is reported as
// b_spread_pct for the reader and never classes a cell. bothA: a B rep counts only between two A reps.
function abaCell(reps, { pct = 2, gap = 5000, gapKind = "ops", bothA = false } = {}) {
  const ai = reps.map(([r, v], i) => (r === "A" && v ? i : -1)).filter((i) => i >= 0);
  let bi = reps.map(([r, v], i) => (r !== "A" && v ? i : -1)).filter((i) => i >= 0);
  if (bothA) bi = bi.filter((i) => ai.some((j) => j < i) && ai.some((j) => j > i));
  if (!ai.length || !bi.length) return { class: "missing", pairs: ai.length ? bi.length : 0 };
  const av = ai.map((i) => reps[i][1]);
  const sp = abaSpread(av), bsp = abaSpread(bi.map((i) => reps[i][1]));
  const deltas = [], diffs = [], refs = [];
  for (const i of bi) {
    const before = ai.filter((j) => j < i).pop(), after = ai.find((j) => j > i);
    const nb = [before, after].filter((j) => j !== undefined).map((j) => reps[j][1]);
    const ref = nb.reduce((a, b) => a + b, 0) / nb.length, v = reps[i][1];
    deltas.push(v / ref - 1); diffs.push(v - ref); refs.push(ref);
  }
  const ch = median(deltas), diff = median(diffs);
  const bar = round(Math.max(pct / 100, sp), 12);
  const g = gapKind === "ops" ? Math.min(gap, ABA_ABS_REL * median(av)) : gap;
  const out = { change_pct: round(ch * 100, 4), change: ch, diff, bar_pct: round(bar * 100, 4), bar, gap: g,
    spread_pct: round(sp * 100, 4), b_spread_pct: round(bsp * 100, 4), pairs: deltas.length, deltas, refs,
    values: bi.map((i) => reps[i][1]) };
  if (round(sp * 100, 9) > ABA_NOISY_PCT) return { ...out, class: "noisy" };
  const over = Math.abs(diff) > g, c = round(ch, 12); // exactly on the bar is inside it
  return { ...out, class: over && c > bar ? "faster" : over && c < -bar ? "slower" : "tie" };
}
// A and B of one cell are an ABA session: every rep of both in one session, with ABA pair ids and its start time,
// and no A rep starting when a B rep does (one build at a time)
function abaSession(ra, rb) {
  const xs = [...ra.reps, ...rb.reps];
  if (!ra.reps.length || !rb.reps.length || ra.session == null || ra.session !== rb.session) return false;
  if (!xs.every((x) => x.p && ABA_PAIR.test(x.p) && when(x.t))) return false;
  const ta = new Set(ra.reps.map((x) => when(x.t)));
  return !rb.reps.some((x) => ta.has(when(x.t)));
}
// B against A on an ABA session by abaCell, in the metric's direction: throughput with the lineage bar (the bar's
// % and min(5,000 ops/s, 1% of A)), any other metric with the bar's % and its absolute part in the metric's unit.
// Every B rep against its neighbouring A reps, as the lineage gate compares a session; bothA (one group of B, so
// every cell ran A B A) drops a B rep without an A rep on both sides.
function judgeAba(ra, rb, m, bothA) {
  const [relBar, absBar] = S.bar, perCall = DATA.metrics[m].unit === "ops/s";
  const reps = [...ra.reps.map((x) => ["A", x, x.t]), ...rb.reps.map((x) => ["B", x, x.t])].sort((p, q) => when(p[2]) - when(q[2]))
    .map(([r, x]) => [r, ok(x) && x.v ? x.v : null]);
  const c = abaCell(reps, perCall ? { pct: relBar, bothA } : { pct: relBar, gap: absBar, gapKind: "unit", bothA });
  const how = `ABA, ${c.pairs || 0} B ${c.pairs === 1 ? "rep" : "reps"} against their neighbouring A reps` +
    (c.spread_pct != null ? `, A-to-A spread ${c.spread_pct.toFixed(1)}%` : "");
  if (c.class === "missing") return { status: "invalid", pairs: [], ratios: [], how, why: "ABA: no B rep with an A rep beside it", aba: c };
  const up = c.class === "faster", down = c.class === "slower";
  const worse = higherBetter(m) ? down : up;
  const ref = median(c.refs), b = c.values;
  const bandRel = Math.max(c.bar, c.gap / ref);
  return { status: c.class === "noisy" ? "noisy" : up || down ? (worse ? "worse" : "better") : "within",
    pct: c.change * 100, dabs: perCall ? median(b.map((v, i) => 1e9 / v - 1e9 / c.refs[i])) : c.diff,
    pairs: b.map((v, i) => ({ p: `B ${i + 1}`, a: c.refs[i], b: v })), ratios: c.deltas.map((d) => 1 + d),
    band: [Math.max(0.01, 1 - bandRel), 1 + bandRel], how, a: ra.value, b: rb.value, na: ra.n, nb: rb.n, aba: c,
    why: c.class === "noisy" ? `noisy: A-to-A spread ${c.spread_pct}% (above 5%); B-to-B spread ${c.b_spread_pct}%` : null };
}

function judge(ra, rb, m, bothA = false) {
  if (ra && rb && ra.value != null && rb.value != null && abaSession(ra, rb)) return judgeAba(ra, rb, m, bothA);
  if (!ra || !rb || ra.value == null || rb.value == null) {
    const side = !ra || ra.value == null ? "A" : "B";
    const r = side === "A" ? ra : rb;
    return { status: "invalid", why: `no data on ${side}${r && r.missing ? `: ${r.missing}` : ""}` };
  }
  const [relBar, absBar] = S.bar;
  const perCall = DATA.metrics[m].unit === "ops/s";
  const delta = perCall ? (a, b) => 1e9 / b - 1e9 / a : (a, b) => b - a;
  const am = new Map(ra.reps.filter(ok).filter((x) => x.p).map((x) => [x.p, x.v]));
  const pairs = rb.reps.filter(ok).filter((x) => x.p && am.has(x.p)).map((x) => ({ p: x.p, a: am.get(x.p), b: x.v }));
  // a comparison needs MIN_REPS pairs, or without pairs MIN_REPS valid reps a side; with fewer the change is shown
  // but the cell is "invalid", never "within bar"
  let pct, dabs, ref, agree, how, ratios, enough;
  if (pairs.length) {
    ratios = pairs.map((x) => x.b / x.a);
    const ps = pairs.map((x) => 100 * (x.b / x.a - 1));
    pct = median(ps);
    dabs = median(pairs.map((x) => delta(x.a, x.b)));
    ref = median(pairs.map((x) => x.a));
    enough = pairs.length >= MIN_REPS;
    agree = enough && (ps.every((x) => x > 0) || ps.every((x) => x < 0));
    how = `${pairs.length} pairs`;
  } else {
    const va = ra.reps.filter(ok).map((x) => x.v), vb = rb.reps.filter(ok).map((x) => x.v);
    ratios = vb.map((v) => v / ra.value);
    pct = 100 * (rb.value / ra.value - 1);
    dabs = delta(ra.value, rb.value);
    ref = ra.value;
    enough = va.length >= MIN_REPS && vb.length >= MIN_REPS;
    agree = enough && (Math.max(...vb) < Math.min(...va) || Math.min(...vb) > Math.max(...va));
    how = `${va.length} and ${vb.length} unpaired reps`;
  }
  const flag = agree && Math.abs(pct) > relBar && Math.abs(dabs) > absBar;
  const worse = higherBetter(m) ? pct < 0 : pct > 0;
  let band;
  if (perCall) {
    const t = 1e9 / ref;
    band = [Math.max(0.01, Math.min(1 - relBar / 100, t / (t + absBar))), Math.max(1 + relBar / 100, t > absBar ? t / (t - absBar) : 99)];
  } else {
    band = [Math.max(0.01, Math.min(1 - relBar / 100, 1 - absBar / ref)), Math.max(1 + relBar / 100, 1 + absBar / ref)];
  }
  return { status: !enough ? "invalid" : flag ? (worse ? "worse" : "better") : "within", pct, dabs, pairs, ratios, band, how, a: ra.value, b: rb.value, na: ra.n, nb: rb.n,
    why: enough ? null : `too few reps to judge: ${how}, a comparison needs ${MIN_REPS} pairs or ${MIN_REPS} reps a side` };
}
const MIN_REPS = 5;
// a judged cell, or an invalid one with too few reps to judge: both have a change to draw
const compared = (j) => ["within", "worse", "better", "invalid", "noisy"].includes(j.status) && j.pct != null;

// ---------- the delta colour scale ----------
// A mark is coloured by the SIZE of its change and the direction it went, and by nothing else: the bar is the
// reader's own judgement and does not enter the colour. The ramp is logarithmic in |change| from the neutral at
// 0.5% to full colour at 100%, so a fixed multiple of the change is a fixed step of colour over the whole range
// a benchmark reads. Every measured cell takes the shade of its own change, whatever Compare counted it as, so
// a cell within the bar at +1.5% is a light faster shade: the colour says the size and the direction, the
// counts say the outcome. The stops are the stylesheet's, one set per theme, so this carries only the
// intensity, as --t (app.css). Which direction is faster is the metric's: its operator says whether a rise or
// a fall is the better one.
const SCALE_CAP_PCT = 100; // |change| where the colour is full
const SCALE_FLOOR_PCT = 0.5; // |change| at or under which the colour is the neutral
const SCALE_UNKNOWN = 0.5; // read faster or slower, but the change did not reach the page: mid-ramp
const shadeT = (m) => Math.min(1, Math.max(0, Math.log(m / SCALE_FLOOR_PCT) / Math.log(SCALE_CAP_PCT / SCALE_FLOOR_PCT)));
function deltaShade(pct, worse) {
  if (pct == null || isNaN(pct)) return null; // no change to scale by
  return { dir: worse ? "worse" : "better", t: shadeT(Math.abs(pct)) };
}
// the scale class of one cell's mark, and its --t. A noisy cell and one with nothing to judge are off the ramp;
// every other cell is shaded by its own change, on the side the metric's operator puts that change.
const SC_OFF_RAMP = { noisy: "sc-noisy", invalid: "sc-void" };
function markShade(j, m) {
  if (SC_OFF_RAMP[j.status]) return { cls: SC_OFF_RAMP[j.status] };
  // the side the change went: the metric's operator over its sign, and for a cell with no change on the page
  // the side Compare read it on
  const mm = m || j.metric;
  const worse = j.pct != null && mm ? (higherBetter(mm) ? j.pct < 0 : j.pct > 0) : j.status === "worse";
  const s = deltaShade(j.pct, worse);
  if (!s && j.status === "within") return { cls: "sc-mid" }; // nothing measured to colour
  return { cls: `sc-${worse ? "worse" : "better"}`, style: `--t: ${(s ? s.t : SCALE_UNKNOWN).toFixed(3)}` };
}
// The metric a cell is judged on: the tab's, except that TPS takes both sides' client rate where the two do not
// both have the server-side one (a cell the server rate was not sampled for), so such a cell is still judged.
const cellMetric = (c, m) => (m === "server_ops" && !(c.a.server_ops && c.b.server_ops) && c.a.ops && c.b.ops ? "ops" : m);
// Both runs recorded an ABA order of one group of B (run.order, SCHEMA.md): every cell ran A B A, so only a B
// rep between two A reps counts. With more groups, or no recorded order, every neighbouring-A pair counts.
const abaRounds = (d) => (d && d.run.order && d.run.order.scheme === "aba" ? d.run.order.rounds : null);
const bothASides = (c) => abaRounds(c.da) === 1 && abaRounds(c.db) === 1;
const comparison = (c, m) => { const mm = cellMetric(c, m); return { ...judge(c.a[mm], c.b[mm], mm, bothASides(c)), metric: mm }; };

// ---------- formatting ----------
const pctText = (v) => `${v >= 0 ? "+" : "\u2212"}${Math.abs(v).toFixed(1)}%`;
const sign = (v) => (v >= 0 ? "+" : "\u2212");
function nsText(v) {
  const a = Math.abs(v);
  const s = a >= 1e6 ? `${(a / 1e6).toFixed(2)} ms` : a >= 1e3 ? `${(a / 1e3).toFixed(1)} µs` : `${a.toFixed(0)} ns`;
  return `${sign(v)}${s}`;
}
// the absolute change in the unit of the metric's bar: ns per call for throughput, else the metric's own unit
function absText(m, v) {
  const u = DATA.metrics[m].unit, a = Math.abs(v);
  if (u === "ops/s") return `${nsText(v)} per call`;
  if (u === "ms") return `${sign(v)}${a < 1 ? `${+(a * 1000).toPrecision(3)} µs` : `${+a.toPrecision(3)} ms`}`;
  return `${sign(v)}${+a.toPrecision(3)} ${u}`;
}
// a cell with no measurement of the metric, or too few reps to judge, is "invalid" (its own why says which)
const STATUS_TEXT = { worse: "Worse", within: "Within bar", better: "Better", invalid: "Invalid", noisy: "Noisy" };

// ---------- panels (the #4959 report's per-command panels) ----------
const TICKS = [-75, -50, -25, -10, -5, -2, 0, 2, 5, 10, 25, 50, 100, 200, 300];
// the stripes a noisy diamond is filled with: a pattern of this panel's own, since a fill cannot be a gradient
let panelN = 0;
const noisyPattern = (id) => svg("defs", {}, svg("pattern", { id, width: 4, height: 4, patternUnits: "userSpaceOnUse", patternTransform: "rotate(135)" },
  svg("rect", { width: 4, height: 4, style: "fill: var(--sc-mid)" }), svg("rect", { width: 2, height: 4, style: "fill: var(--sc-noisy)" })));
function cmpPanel(rows, title, m, below) {
  const W = 440, LW = 150, RW = 120, RH = 22, TOP = 6, PX0 = LW, PX1 = W - RW;
  const stripes = `sc-stripes-${++panelN}`;
  let lim = Math.log2(1.06);
  for (const r of rows) {
    if (!compared(r.j)) continue;
    lim = Math.max(lim, ...r.j.ratios.filter((v) => v > 0).map((v) => Math.abs(Math.log2(v))), Math.abs(Math.log2(1 + r.j.pct / 100)),
      Math.abs(Math.log2(r.j.band[0])), Math.log2(r.j.band[1]));
  }
  lim = Math.min(lim * 1.12, 2.0);
  const X = (ratio) => PX0 + (PX1 - PX0) * (0.5 + Math.max(-lim, Math.min(lim, Math.log2(ratio))) / (2 * lim));
  const y1 = TOP + RH * rows.length, H = y1 + 16;
  const kids = [];
  const keep = [0];
  for (const side of [TICKS.filter((t) => t > 0), TICKS.filter((t) => t < 0).reverse()]) {
    let last = X(1);
    for (const t of side) {
      if (Math.abs(Math.log2(1 + t / 100)) > lim * 0.97) break;
      if (Math.abs(X(1 + t / 100) - last) >= 30) { keep.push(t); last = X(1 + t / 100); }
    }
  }
  for (const t of keep) {
    const x = X(1 + t / 100);
    kids.push(svg("line", { class: t === 0 ? "zero" : "grid", x1: x, x2: x, y1: TOP, y2: y1 }));
    kids.push(svg("text", { class: "tick", x, y: y1 + 12, "text-anchor": "middle" }, t === 0 ? "0" : `${t > 0 ? "+" : "\u2212"}${Math.abs(t)}%`));
  }
  rows.forEach((r, i) => {
    const y = TOP + RH * i + RH / 2, j = r.j;
    if (r.gstart && i) kids.push(svg("line", { class: "sep", x1: 0, x2: W, y1: TOP + RH * i, y2: TOP + RH * i }));
    const g = svg("g", { class: "row" });
    g.append(svg("text", { class: "lab", x: LW - 6, y: y + 4, "text-anchor": "end" }, r.label));
    let tip = `${title} · ${r.label}\n`;
    if (!compared(j)) {
      g.append(svg("text", { class: "gap", x: PX0 + 4, y: y + 4 }, STATUS_TEXT[j.status]));
      tip += j.why || STATUS_TEXT[j.status];
    } else {
      g.append(svg("rect", { class: "cband", x: X(j.band[0]), y: y - 6, width: X(j.band[1]) - X(j.band[0]), height: 12 }));
      // B against A rep by rep (each pair, else each B rep against A's median): a min-max whisker, a +/-1 std
      // dev band, and the reps as dots on hover
      const rs = stats(j.ratios), pos = (v) => X(Math.max(v, 1e-9));
      if (rs && rs.sd) g.append(svg("rect", { class: "sdband", x: pos(rs.mean - rs.sd), y: y - 2.5, width: Math.max(1, pos(rs.mean + rs.sd) - pos(rs.mean - rs.sd)), height: 5 }));
      if (rs && rs.max > rs.min) g.append(svg("path", { class: "whisker", d: `M${pos(rs.min)},${y}H${pos(rs.max)}M${pos(rs.min)},${y - 3}v6M${pos(rs.max)},${y - 3}v6` }));
      g.append(svg("g", { class: "reps" }, j.ratios.map((v) => svg("circle", { class: "pair", cx: pos(v), cy: y, r: 2.2 }))));
      const x = X(1 + j.pct / 100);
      const sc = markShade(j, m);
      g.append(svg("path", { class: `med ${sc.cls}`, style: sc.style, fill: sc.cls === "sc-noisy" ? `url(#${stripes})` : null,
        d: `M${x},${y - 5}l5,5l-5,5l-5,-5z` }));
      g.append(svg("text", { class: `val ${sc.cls}`, x: PX1 + 12, y: y + 4 }, `${pctText(j.pct)} ${absText(m, j.dabs).replace(" per call", "")}`));
      tip += `A ${exact(j.a, DATA.metrics[m].unit)} (n ${j.na}) · B ${exact(j.b, DATA.metrics[m].unit)} (n ${j.nb})\n` +
        `${pctText(j.pct)}, ${absText(m, j.dabs)}, ${j.how}\n${STATUS_TEXT[j.status]}` +
        ((rs) => (rs ? `\nB against A: ${pctText(100 * (rs.min - 1))} to ${pctText(100 * (rs.max - 1))}` +
          (rs.sd ? `, \u00b11 std dev ${pctText(100 * (rs.mean - rs.sd - 1))} to ${pctText(100 * (rs.mean + rs.sd - 1))}` : "") : ""))(stats(j.ratios)) +
        (sessionText(r.cell.a[j.metric || m]) ? `\nA: ${sessionText(r.cell.a[j.metric || m])}` : "") +
        (sessionText(r.cell.b[j.metric || m]) ? `\nB: ${sessionText(r.cell.b[j.metric || m])}` : "") +
        (j.metric && j.metric !== m ? "\nclient ops/s: the server-side rate is not on both sides" : "");
    }
    const hit = svg("rect", { class: "hit", x: 0, y: TOP + RH * i, width: W, height: RH, tabindex: 0, role: "button",
      "data-cell": r.cell.hash, "aria-label": tip.replace(/\n/g, "; ") }, svg("title", {}, tip));
    hit.addEventListener("click", () => openCell(r.cell));
    hit.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openCell(r.cell); } });
    g.append(hit);
    kids.push(g);
  });
  const client = rows.some((r) => r.j.metric && r.j.metric !== m);
  if (rows.some((r) => r.j.status === "noisy")) kids.unshift(noisyPattern(stripes));
  return h("figure", { class: "panel", "data-ui": "Compare Panel", "data-ui-of": title },
    h("figcaption", {}, title, client ? h("span", { class: "sub" }, "client ops/s: no server-side rate") : null),
    svg("svg", { class: "bars dots", viewBox: `0 0 ${W} ${H}`, width: "100%", role: "group", "aria-label": `${title}: B against A` }, kids),
    below);
}
// opening a cell keeps where the overview was, so Back returns there
let backTo = null;
function openCell(cell) { backTo = { y: window.scrollY, cell: cell.hash }; S.cell = cell.hash; commit(); window.scrollTo(0, 0); }

// The scenario config of a panel's A and B runs, key by key, in a fold under the panel. The summary says the
// config and nothing else; what the two builds differ in is the build header's, in the Fingerprint section.
// a cell's config key by key: its scenario config, its server settings, and the run's other scenario fields
const cellLeaves = (d, c) => [...leaves(cellConfig(d.run, c).inline || cellConfig(d.run, c).path, "config"),
  ...leaves(serverConfig(d.run, c), "server_config"),
  ...fingerprint(d.run).fields.filter((f) => f.group === "scenario" && f.field !== "server_config").flatMap((f) => leaves(f.value, f.field))];
const BUILD_ONLY = ["repository", "commit", "build_version", "build_binary_sha256"];
function panelConfig(rows) {
  const key = (d, c) => (d ? `${d.run.id}\u0002${c.config}` : "");
  const pairs = [...new Map(rows.map((r) => [`${key(r.cell.da, r.cell.ca)}\u0001${key(r.cell.db, r.cell.cb)}`, r.cell])).values()];
  return pairs.map((c) => {
    const ds = configDiffRows(c.da && cellLeaves(c.da, c.ca), c.db && cellLeaves(c.db, c.cb));
    // under a panel whose cells ran under more than one config, the fold names the run it is the config of
    const run = pairs.length > 1 ? (c.da || c.db).run.id : null;
    return lazyDetails(configSummary(ds), () => h("div", {}, run ? h("p", { class: "note" }, `Run ${run}`) : null, diffTable(ds)),
      { class: "cfg", "data-ui": "Config Fold" });
  });
}

const onBoth = (c) => c.a && c.b;
function panels(cells, m) {
  const cs = [...cells.values()].filter(onBoth).map((c) => ({ c, j: comparison(c, m) }));
  const names = [...new Set(cs.map((x) => x.c.row))].sort(panelOrder);
  const shapes = [...new Set(cs.map((x) => x.c.shape))].sort(panelShapeOrder);
  const figs = names.map((name) => {
    const rows = shapes.flatMap((s) => cs.filter((x) => x.c.row === name && x.c.shape === s))
      .map((x) => ({ label: shapeShort(x.c.shape), j: x.j, cell: x.c, gstart: false }));
    return rows.length ? cmpPanel(rows, panelName(name), m, panelConfig(rows)) : null;
  }).filter(Boolean);
  if (!figs.length) return null;
  const [rel, abs] = S.bar, unit = metricBar(m)[2];
  const was = (s) => cs.some((x) => x.j.status === s);
  return h("section", { class: "block", id: "panels", "data-ui": "Compare Panels" },
    h("p", { class: "legend", "data-ui": "Compare Legend" },
      scaleKey(),
      was("noisy") ? [h("span", { class: "sw sc sc-noisy" }), "Noisy"] : null,
      was("invalid") ? [h("span", { class: "sw sc sc-void" }), `Invalid (no measurement, or under ${MIN_REPS} pairs)`] : null,
      h("span", { class: "sw cband" }), `bar: ${rel}% and ${abs} ${unit}`,
      h("span", { class: "sw whisker" }), "min to max",
      h("span", { class: "sw sdband" }), "\u00b11 std dev",
      h("span", { class: "sw pairdot" }), "pairs, B against A (hover)"),
    h("div", { class: "panels" }, figs));
}
// The scale's own key: the ramp, the changes it is read by, and the rule under them. Each tick is placed by the
// scale's own rule (shadeT) and painted the shade it names, so a label sits on its own colour, and its ink is
// the band of that shade. The ramp stands for the two sides, so neither takes a swatch of its own.
const SCALE_TICKS = [1, 2, 5, 10, 25, 50, 100]; // the changes named on each side
const SCALE_INK_BANDS = [2, 25]; // band 1 is up to +-2%, band 2 up to +-25%, band 3 above it
const SCALE_HALF = 50; // % of the strip each side's ramp takes; the neutral is at 50%
function scaleKey() {
  const half = SCALE_HALF;
  const ticks = SCALE_TICKS.map((d) => ({ t: shadeT(d), label: `${d}%`,
    band: `sb${d <= SCALE_INK_BANDS[0] ? 1 : d <= SCALE_INK_BANDS[1] ? 2 : 3}` }));
  const chip = (k, dir) => {
    const pos = dir === "up" ? half + half * k.t : half - half * k.t;
    return h("b", { class: `s-${dir} ${k.band}`, style: `--t: ${k.t.toFixed(3)}; left: ${pos.toFixed(2)}%`,
      "aria-label": `${dir === "up" ? "faster" : "slower"} by ${k.label}` }, k.label);
  };
  return h("span", { class: "scale", "data-ui": "Compare Delta Scale" },
    h("span", { class: "scl" },
      h("span", { class: "scg", "aria-hidden": "true" }),
      h("span", { class: "scstops" },
        [...ticks].reverse().map((k) => chip(k, "dn")),
        h("b", { class: "s-mid", style: "left: 50%", "aria-label": "no change" }, "0"),
        ticks.map((k) => chip(k, "up")))),
    h("span", { class: "scn" }, `slower \u2190 \u2192 faster. Shade grows with log(|change|) from `
      + `${SCALE_FLOOR_PCT}% to full at \u00b1${SCALE_CAP_PCT}%.`));
}

// Worse / Within bar / Better over the cells on both series, one total row
// (and Invalid, when a cell on both lacks the metric on a side or has too few reps to judge)
function tally(cells, m) {
  const both = [...cells.values()].filter(onBoth);
  if (!both.length) return h("section", { class: "block", id: "tally", "data-ui": "Comparison Totals" },
    h("p", { class: "empty", "data-ui": "Empty Note" }, "A and B have no cell in common, so there is nothing to judge. The cells each one has are listed below."));
  const js = both.map((c) => comparison(c, m));
  const t = Object.fromEntries(Object.keys(STATUS_TEXT).map((s) => [s, js.filter((j) => j.status === s).length]));
  const cols = [["worse", "Worse"], ["within", "Within bar"], ["better", "Better"], ...(t.invalid ? [["invalid", "Invalid"]] : []), ...(t.noisy ? [["noisy", "Noisy"]] : [])];
  // a column's swatch stands for a whole column of cells, so it takes no --t and the stylesheet mixes the
  // middle of the ramp; one cell's own change is on its diamond and in its cell table
  const colSwatch = (s) => h("span", { class: `sw sc ${SC_OFF_RAMP[s] || (s === "within" ? "sc-mid" : `sc-${s}`)}` });
  return h("section", { class: "block", id: "tally", "data-ui": "Comparison Totals" },
    h("table", { class: "coverage tally", "data-ui": "Comparison Totals Table" },
      h("thead", {}, h("tr", {}, h("td", {}), cols.map(([s, x]) => h("th", { scope: "col", class: "num" }, colSwatch(s), x)))),
      h("tbody", {}, h("tr", { class: "total" }, h("th", { scope: "row" }, "Total"), cols.map(([s]) => h("td", { class: `num v-${s}` }, t[s]))))));
}

// cells only one series has, listed once
function notOnBoth(cells) {
  const only = (k) => [...cells.values()].filter((c) => c[k] && !c[k === "a" ? "b" : "a"])
    .sort((x, y) => panelOrder(x.row, y.row) || panelShapeOrder(x.shape, y.shape))
    .map((c) => `${panelName(c.row)} · ${shapeShort(c.shape)}`);
  const a = only("a"), b = only("b");
  if (!a.length && !b.length) return null;
  const list = (name, xs) => (xs.length ? h("details", { class: "only", open: xs.length <= 12, "data-ui": "Only On Side Fold", "data-ui-of": name },
    h("summary", {}, `Only on ${name}: ${xs.length} ${xs.length === 1 ? "cell" : "cells"}`), h("ul", { class: "cells" }, xs.map((x) => h("li", {}, x)))) : null);
  return h("section", { class: "block", id: "not-on-both", "data-ui": "Not On Both" }, h("h2", {}, "Not on both"), list("A", a), list("B", b));
}

// ---------- sides that pool sittings ----------
// A side's sessions are the run.session_id its runs carry: one id is one sitting of the harness, both builds of
// an A/B and every shard of a sharded sitting included. A run written before those ids counts as its data set,
// the sitting as it was published. A build side holding more than one pools sittings, and a comparison never
// crosses them, so the page says so; ad= and bd= scope a side to one data set (README.md).
const sideSessions = (side) => [...new Set(sideRuns(side).map((r) => r.session_id || r.data_set))];
const pooledSides = () => ["a", "b"].filter((k) => S[k]).map((k) => [k.toUpperCase(), sideSessions(S[k]).length])
  .filter(([, n]) => n > 1).map(([K, n]) => `${K}: pooled across ${n} sessions: not a same-session comparison`);
function pooledBlock() {
  const ws = pooledSides();
  return ws.length ? h("div", { class: "notice pooled", role: "status", "data-ui": "Pooled Warning" }, ws.map((w) => h("p", {}, w))) : null;
}

const buildName = (b) => `${b.repo === "valkey-io/valkey" ? "" : `${b.repo} `}${b.ref} · ${b.sha.slice(0, 9)}`;
const seriesLabel = (side) => {
  const e = entry(side.r), rs = sideRuns(side);
  const name = e ? runLabel(e) : rs.length ? buildName(rs[0].build) : side.r;
  return [side.f, name, side.sl && sliceOf(side.f).label(side.sl)].filter(Boolean).join(" · ");
};
// a run in the Single run view
const runHref = (f, id) => `index.html#${new URLSearchParams({ s: f, run: id })}`;
// The two builds the comparison is of, at the top of the page: each side's repository, ref, commit and the args
// it was built with, the ones the other build does not pass the same way marked. One line a side, off the pair of
// runs the page compares; the Fingerprint section states every pair of runs in full.
function buildLineParts(setups) {
  const pick = (k) => { const p = setups.find((x) => x.a && x.b) || setups.find((x) => x[k]); return p && p[k]; };
  const a = pick("a"), b = pick("b");
  if (!a || !b) return null;
  const fa = fingerprint(a.run), fb = fingerprint(b.run);
  const part = (doc, own, other) => ({ build: doc.run.build, fp: own, args: buildArgMarks(own, other) });
  return { a: part(a, fa, fb), b: part(b, fb, fa) };
}
function buildLines(setups) {
  const parts = buildLineParts(setups);
  if (!parts) return null;
  const line = (name, side, other) => {
    const d = side.build;
    return h("p", { class: "ids", "data-ui": "Build Line", "data-ui-of": name }, `${name}: `,
      h("a", { href: `https://github.com/${d.repo}/tree/${d.ref}` }, `${d.repo} ${d.ref}`),
      " · ", h("a", { href: `https://github.com/${d.repo}/commit/${d.sha}`, class: "mono" }, d.sha.slice(0, 7)),
      " · build args ", buildArgsNodes(side.fp, other.fp));
  };
  return h("div", { class: "builds", "data-ui": "Build Lines" }, line("A", parts.a, parts.b), line("B", parts.b, parts.a));
}
// each setup both series ran on: the two runs' identity and fingerprints, and the fields they differ in, A against
// B in a fold
function header(setups) {
  // each build arg is its own word, and the ones the other build does not pass the same way carry the mark
  const id = (name, doc, sd, otherFp) => {
    const b = doc.run.build;
    return h("p", { class: "ids", "data-ui": "Run Identity", "data-ui-of": name }, `${name}: `,
      h("a", { href: `https://github.com/${b.repo}/tree/${b.ref}` }, `${b.repo} ${b.ref}`), " ",
      h("a", { href: `https://github.com/${b.repo}/commit/${b.sha}`, class: "mono" }, b.sha.slice(0, 9)),
      sd.sl ? ` · ${sliceOf(sd.f).label(sd.sl)}` : "", " · run ", h("a", { href: runHref(sd.f, doc.run.id), target: "_self", class: "mono" }, doc.run.id),
      " · build args ", buildArgsNodes(fingerprint(doc.run), otherFp));
  };
  // a differing slice is named once; a scenario without slices has none to name
  const sl = sliceOf(S.a.f) || sliceOf(S.b.f);
  const same = ["repository", "commit", ...(sl && S.a.sl !== S.b.sl ? [sl.name] : [])];
  const sameText = same.length > 2 ? `${same.slice(0, -1).join(", ")} and ${same[same.length - 1]}` : same.join(" and ");
  // setups only one side ran on are listed together, after the ones both did
  const one = (k) => {
    const ps = setups.filter((p) => !p[k === "a" ? "b" : "a"]);
    const name = k.toUpperCase();
    return ps.length ? h("details", { class: "only", "data-ui": "Setups Only One Side Fold" }, h("summary", {}, `Setups only ${name} ran on: ${ps.length}`),
      ps.map((p) => h("div", { class: "fprun", "data-ui": "Fingerprint Pair" }, id(name, p[k], S[k], null),
        fingerprintLine(fingerprint(p[k].run), `${name} Benchmark Fingerprint`)))) : null;
  };
  return [...setups.filter((p) => p.a && p.b).map((p) => {
    const fa = fingerprint(p.a.run), fb = fingerprint(p.b.run);
    // the binary and its version follow the commit
    const diff = fingerprintDiff(fa, fb, BUILD_ONLY);
    const rows = configDiffRows(fingerprintLeaves(fa), fingerprintLeaves(fb));
    return h("div", { class: "fprun", "data-ui": "Fingerprint Pair" }, id("A", p.a, S.a, fb), id("B", p.b, S.b, fa),
      fingerprintLine(fa, "A Benchmark Fingerprint"), fingerprintLine(fb, "B Benchmark Fingerprint"),
      h("p", { class: "fp-match", "data-ui": "Fingerprint Match Note" }, diff.length
        ? `Fingerprints differ beyond ${sameText}: ${diff.map(fieldName).join(", ")}`
        : `Fingerprints match on every field except ${sameText}`),
      lazyDetails(`Fields, A against B: ${rows.filter((r) => !r.same).length} of ${rows.length} differ`, () => diffTable(rows),
        { class: "cfg", "data-ui": "Config Fold" }));
  }), one("a"), one("b")];
}

// ---------- cell detail ----------
// The cell a cell= link names. A link made before a run held every config's cells names the key without the
// config, which is one cell of a run still, since a run holds a cell id under one config only.
const cellAt = (cells, hash) => [...cells.values()].find((c) => c.hash === hash) || [...cells.values()].find((c) => c.was === hash);
// A cell opens as the Cells over time view of the two cells the comparison matched, A and B both checked: the same
// charts and the same off= and hide= state that page has. A cell whose runs carry no per-second series has no line
// to draw, so it keeps the reps and comparison tables below.
function renderCell(m, cell) {
  const back = h("button", { type: "button", class: "back", "data-ui": "Back Button", onclick: () => { S.cell = ""; commit(); } }, "\u2190 Back to the comparison");
  if (!cell) return [back, h("p", { "data-ui": "Empty Note" }, "This cell is not in the selected series.")];
  const cs = overTimeCells(cell);
  return cs.some((c) => hasSeries(c.cell)) ? renderCellSeries(cell, cs, back) : renderCellReps(m, cell, back);
}
const cellTitle = (cell) => [panelName(cell.row), shapeLabel(cell.shape)].join(" · ");
// The cell on each side as a Cells over time cell, keyed as that page keys them (<run id>/<cell id>), so the chips
// and the link carry the same keys. A side the cell is not on is left out.
function overTimeCells(cell) {
  return [["a", cell.da, cell.ca], ["b", cell.db, cell.cb]]
    .map(([side, doc, c], i) => ({ side, name: side.toUpperCase(), doc, cell: c, color: LINE_COLORS[i],
      key: doc && c ? cellKey(doc.run.id, c.id) : null,
      label: doc && c ? `${side.toUpperCase()} · ${c.id} · ${doc.run.build.ref} ${doc.run.build.sha.slice(0, 7)}` : side.toUpperCase() }))
    .filter((c) => c.doc && c.cell);
}
// the two cells over time: a chip a side, the series to show, a card a side and a chart per series
function renderCellSeries(cell, cs, back) {
  const ids = seriesIds(cs.map((c) => c.cell));
  const shown = cs.filter((c) => !S.hide.has(c.key));
  const chip = (c) => cellChip(c, !S.hide.has(c.key), () => { S.hide.has(c.key) ? S.hide.delete(c.key) : S.hide.add(c.key); commit(true); },
    [c.name, " ", h("a", { href: runHref(S[c.side].f, c.doc.run.id), target: "_self", class: "mono" }, c.cell.id),
      h("span", { class: "sub" }, ` ${runLabel(entry(c.doc.run.id))}`)]);
  return [h("section", { class: "block", id: "cell", "data-ui": "Compare Cell View" }, back,
    h("h2", { style: "margin-top: 12px", tabindex: "-1", class: "cell-title", "data-ui": "Cell Title" }, cellTitle(cell)),
    h("div", { class: "chips", role: "group", "aria-label": "Cells", "data-ui": "Cell Chips" }, cs.map(chip)),
    h("p", { class: "note", "data-ui": "Series Note" }, LINES_NOTE),
    h("div", { class: "cells-layout" },
      h("aside", { class: "metrics", "aria-label": "Series", "data-ui": "Series Sidebar" }, seriesPicks(ids, S.off, (off) => { S.off = off; commit(true); })),
      h("div", {}, ...[cellCards(shown), cellTimeCharts(shown, ids, S.off)].filter(Boolean))),
    overTimeLink(cell))];
}

function renderCellReps(m, cell, back) {
  const mm = cell.a && cell.b ? cellMetric(cell, m) : m;
  const j = judge(cell.a && cell.a[mm], cell.b && cell.b[mm], mm, bothASides(cell));
  const jsc = compared(j) ? markShade(j, mm) : null; // the cell's own shade, beside its change
  const unit = DATA.metrics[m].unit;
  const any = cell.cb || cell.ca;
  const side = (name, st, by, c, doc) => {
    if (!by) return h("div", { class: "side", "data-ui": "Side Block", "data-ui-of": name },
      h("h3", {}, `${name}: ${seriesLabel(st)}`), h("p", { class: "note" }, "not on this series"));
    const ms = METRIC_ORDER.filter((x) => by[x]);
    return h("div", { class: "side", "data-ui": "Side Block", "data-ui-of": name },
      h("h3", {}, `${name}: ${seriesLabel(st)}`),
      h("p", { class: "note" }, h("span", { class: "mono" }, c.id), " · run ", h("a", { href: runHref(st.f, doc.run.id), target: "_self", class: "mono" }, doc.run.id),
        sessionText(by[mm]) ? ` · ${sessionText(by[mm])}` : ""),
      strip(by[mm] || (mm === "server_ops" ? by.ops : null)),
      repsTable(c, ms),
      h("h3", { style: "margin-top: 16px" }, `Rerun ${name}`),
      reproBlock(doc.run, c));
  };
  return [h("section", { class: "block", id: "cell", "data-ui": "Compare Cell View" },
    back,
    h("h2", { style: "margin-top: 12px", tabindex: "-1", class: "cell-title", "data-ui": "Cell Title" }, cellTitle(cell)),
    h("dl", { class: "kv", "data-ui": "Cell Facts" }, [
      ["Scenario", any.family], ["A", seriesLabel(S.a)], ["B", seriesLabel(S.b)], ["Command sent", any.command_line || "not recorded"],
    ].map(([k, v]) => [h("dt", {}, k), h("dd", {}, String(v))])),
    h("div", { class: "scroll" }, h("table", { "data-ui": "Cell Comparison Table" },
      h("thead", {}, h("tr", {}, [mm === m ? mlabel(m) : "Client throughput (ops/s)", "A", "B", "Change", "Absolute", "Pairs", "Comparison"].map((x, i) => h("th", { scope: "col", class: i && i < 5 ? "num" : "" }, x)))),
      h("tbody", {}, h("tr", {}, h("th", { scope: "row" }, "median"),
        h("td", { class: "num" }, cell.a && cell.a[mm] ? exact(cell.a[mm].value, unit) : "not on A"),
        h("td", { class: "num" }, cell.b && cell.b[mm] ? exact(cell.b[mm].value, unit) : "not on B"),
        h("td", { class: `num v-${j.status}` }, jsc ? [h("span", { class: `sw sc ${jsc.cls}`, style: jsc.style }), pctText(j.pct)] : ""),
        h("td", { class: "num" }, compared(j) ? absText(m, j.dabs) : ""),
        h("td", {}, compared(j) ? j.how : ""), h("td", {}, j.why || STATUS_TEXT[j.status]))))),
    compared(j) && j.pairs.length ? h("details", { open: j.pairs.length <= 12, style: "margin-top: 12px", "data-ui": "Pairs Fold" }, h("summary", {}, `Pairs (${j.pairs.length})`),
      h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["Pair", "A", "B", "Change"].map((x, i) => h("th", { scope: "col", class: i ? "num" : "" }, x)))),
        h("tbody", {}, j.pairs.map((p) => h("tr", {}, h("th", { scope: "row" }, p.p), h("td", { class: "num" }, compact(p.a, unit)),
          h("td", { class: "num" }, compact(p.b, unit)), h("td", { class: "num" }, pctText(100 * (p.b / p.a - 1))))))))) : null,
    overTimeLink(cell),
    h("div", { class: "sides" }, side("A", S.a, cell.a, cell.ca, cell.da), side("B", S.b, cell.b, cell.cb, cell.db)))];
}
// the same cells on the Cells over time page, which adds more runs of them; it takes the view's own state too
function overTimeLink(cell) {
  const cs = overTimeCells(cell);
  if (!cs.some((c) => hasSeries(c.cell))) return null;
  const more = [...(S.off.size ? [["off", [...S.off].join(",")]] : []), ...[...S.hide].map((k) => ["hide", k])];
  return h("p", { "data-ui": "Over Time Link" }, h("a", { href: cellsHref(cs.map((c) => c.key), more), target: "_self" }, "These cells in Cells over time, with other runs of them"));
}

// ---------- render ----------
// What a side can pick: every build of each scenario and, under a build of several run files, each of them, newest
// first, as run picker items (cascade: repository, scenario, branch, run). A link to one run file of a one-file
// build adds that file.
function compareItems() {
  if (compareItems.n !== DATA.runs.length) {
    const out = [];
    for (const [f, k, r] of buildsAll().sort(([, , x], [, , y]) => newest(x, y))) {
      const runs = sideRuns({ r: k, f }), b = r.build;
      out.push({ repo: b.repo, scenario: f, branch: b.ref, value: JSON.stringify({ r: k, f }),
        label: `${b.sha.slice(0, 9)}${r.started ? ` · ${r.started.slice(0, 10)}` : ""}`,
        hint: runs.length > 1 ? `every run file (${runs.length})` : "", search: b.sha });
      if (runs.length > 1) for (const e of runs) out.push(runItem(e, f));
    }
    compareItems.n = DATA.runs.length;
    compareItems.v = out;
  }
  return compareItems.v;
}
const runItem = (e, f) => ({ repo: e.build.repo, scenario: f, branch: e.build.ref, value: JSON.stringify({ r: e.id, f }),
  label: runShort(e), hint: e.id, search: e.build.sha });

let pickers = null;
function renderPickers() {
  document.getElementById("b-none").hidden = !!S.b;
  for (const k of ["a", "b"]) {
    const box = document.getElementById(`sel-${k}-slice`);
    if (!S[k]) { pickers[k].set([], null); box.closest("label").style.display = "none"; continue; }
    const v = JSON.stringify({ r: S[k].r, f: S[k].f });
    let items = k === "b" ? bItems() : compareItems();
    if (!items.some((i) => i.value === v) && entry(S[k].r)) items = [runItem(entry(S[k].r), S[k].f), ...items];
    pickers[k].set(items, v);
    const sl = sliceOf(S[k].f);
    box.closest("label").style.display = sl ? "" : "none";
    if (sl) {
      box.replaceChildren(...slicesOf(S[k]).map((x) => h("option", { value: x }, sl.label(x))));
      box.value = S[k].sl;
      box.previousElementSibling.textContent = `${k.toUpperCase()} ${sl.name}`;
    }
  }
}
function renderBar(m) {
  const [ir, ia] = [document.getElementById("bar-rel"), document.getElementById("bar-abs")];
  if (document.activeElement !== ir) ir.value = S.bar[0];
  if (document.activeElement !== ia) ia.value = S.bar[1];
  // the bar's absolute part is in its metric's unit: ns per call for throughput, ms for latency, B for memory
  const unit = metricBar(m)[2];
  ia.previousElementSibling.textContent = `Bar (${unit})`;
  ia.step = unit === "ms" ? "0.01" : unit === "B" ? "1" : "5";
}

// The comparison of the selected series: every run file of each, the metric, the matched cells. Null when the
// selection changed while its files loaded (the newer one renders). The setups and cells of a pair are kept, so
// a change of the bar only judges again.
const memo = { key: null, value: null };
async function compareState() {
  if (!S.b) return null;
  const want = JSON.stringify([S.a, S.b]);
  const load = (side) => Promise.all(sideRuns(side).map((r) => getRun(r.id)));
  const [a, b] = await Promise.all([load(S.a), load(S.b)]);
  // an open cell is charted over time, which needs the runs' series files
  if (S.cell) await Promise.all([...a, ...b].map((d) => getSeries(d.run.id)));
  if (JSON.stringify([S.a, S.b]) !== want) return null;
  const docs = { a, b };
  const m = tabMetric(S.m, [...a, ...b]);
  if (S.bar[0] == null) S.bar = metricBar(m).slice(0, 2);
  if (memo.key !== want) {
    const setups = setupsOf(docs);
    memo.key = want;
    memo.value = { docs, setups, cells: cellsOf(docs, setups) };
  }
  return { ...memo.value, m };
}

let renders = 0;
let shownCell = null; // the cell the view is already on, so only a new one takes the focus
async function render() {
  const my = ++renders;
  renderPickers();
  const out = document.getElementById("out");
  if (!S.b) { // nothing to compare A with: no published run shares a cell with it
    out.removeAttribute("aria-busy");
    out.replaceChildren(h("section", { class: "block", id: "summary", "data-ui": "Compare Summary" }, noticeBlock(notes), pooledBlock(),
      h("p", { class: "empty", "data-ui": "Empty Note" }, "No published run shares a cell with A. Pick another A.")));
    return;
  }
  out.setAttribute("aria-busy", "true");
  let st;
  try {
    st = await compareState();
  } catch (e) {
    if (my === renders) { out.removeAttribute("aria-busy"); out.replaceChildren(...[noticeBlock(notes), loadError(e, render)].filter(Boolean)); }
    return;
  }
  if (my !== renders || !st) return; // a newer selection is rendering
  out.removeAttribute("aria-busy");
  const { m, cells, setups } = st;
  const hsh = toHash(S); // a new tab takes its own metric's bar: keep it in the URL too
  if (hsh !== location.hash) { lastHash = hsh; history.replaceState(null, "", hsh); }
  renderBar(m);
  closeDrawer();
  if (S.cell) {
    const fresh = shownCell !== S.cell;
    shownCell = S.cell;
    out.replaceChildren(...renderCell(m, cellAt(cells, S.cell)).filter(Boolean));
    // the title takes the focus when the cell opens, not on the renders the view's own checkboxes make
    const t = fresh && out.querySelector(".cell-title");
    if (t) t.focus({ preventScroll: true });
    return;
  }
  shownCell = null;
  // the top: the comparison's title, what the link named that is gone, which side pools sittings, and the metric
  // tabs; both runs' identity and fingerprints close the page
  out.replaceChildren(...[h("section", { class: "block", id: "summary", "data-ui": "Compare Summary" },
    h("h2", { class: "run-title", "data-ui": "Compare Title" }, `${seriesLabel(S.a)} vs ${seriesLabel(S.b)}`),
    noticeBlock(notes),
    pooledBlock(),
    buildLines(setups),
    tabBar(S.m, (tab) => { S.m = tab; S.bar = [null, null]; S.cell = ""; commit(); })),
    tally(cells, m), panels(cells, m), notOnBoth(cells),
    h("section", { class: "block", id: "fingerprint", "data-ui": "Fingerprint Section" }, h("h2", {}, "Fingerprint"), header(setups))].filter(Boolean));
  if (backTo) {
    const b = backTo;
    backTo = null;
    window.scrollTo(0, b.y);
    const t = out.querySelector(`[data-cell="${b.cell}"]`);
    if (t) t.focus({ preventScroll: true });
  }
}

function wire() {
  for (const [id, i] of [["bar-rel", 0], ["bar-abs", 1]]) {
    document.getElementById(id).addEventListener("input", (e) => {
      const v = Number(e.target.value);
      if (e.target.value === "" || !Number.isFinite(v) || v < 0) return;
      S.bar = i ? [S.bar[0], v] : [v, S.bar[1]];
      commit(true);
    });
  }
  pickers = {};
  for (const k of ["a", "b"]) {
    pickers[k] = runPicker(document.getElementById(`pick-${k}`), k.toUpperCase(), (v) => { pickSide(k, v); commit(); });
    document.getElementById(`sel-${k}-slice`).addEventListener("change", (e) => {
      S[k] = { ...S[k], sl: e.target.value };
      if (k === "a") S.b = repick(S.a, S.b);
      S.cell = "";
      commit();
    });
  }
  onHashChange(() => {
    if (location.hash === lastHash) return;
    lastHash = location.hash;
    S = parseHash(location.hash);
    return render();
  });
}

start(async () => {
  S = parseHash(location.hash);
  wire();
  // sets the default bar, so the URL always carries the full state and a copied link keeps it
  try { await compareState(); } catch { /* render shows the error */ }
  lastHash = toHash(S);
  if (location.hash !== lastHash) history.replaceState(null, "", lastHash);
  document.getElementById("meta").textContent = `${DATA.runs.length} runs · ${families().length} scenarios`;
  return render();
});
