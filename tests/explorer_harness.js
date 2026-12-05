// Runs the explorer's own template code (web/common.js plus one template) in node, with no DOM, over vpb-result
// run files, and prints what the template computes as JSON. Used by tests/test_explorer.py.
// usage: node explorer_harness.js compare|single-run|history|scenarios <query JSON> <run file>...
//        node explorer_harness.js eval:<template> <{name: JS expression} JSON> <run file>...  (each expression's value)
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const zlib = require("zlib");

const EXPLORER = path.join(__dirname, "..", "dashboards", "explorer");
const WEB = path.join(EXPLORER, "web");
const [mode, queryJson, ...files] = process.argv.slice(2);
const template = mode.replace(/^eval:/, "");
const read = (f) => JSON.parse(f.endsWith(".gz") ? zlib.gunzipSync(fs.readFileSync(f)).toString("utf8") : fs.readFileSync(f, "utf8"));
const noop = () => {};
// The site's data files are gzipped and common.js inflates them, so the context carries what it inflates with:
// the platform's DecompressionStream, unless HARNESS_NO_DECOMPRESSION asks for inflate.js instead, the way a
// browser that has none reads the same bytes.
const ctx = vm.createContext({ console, URLSearchParams, Promise, addEventListener: noop, location: { hash: "" }, history: { replaceState: noop }, fetch: null,
  TextDecoder, TextEncoder, Response, Blob, DecompressionStream: process.env.HARNESS_NO_DECOMPRESSION ? undefined : DecompressionStream });
const run = (code, name) => vm.runInContext(code, ctx, { filename: name });
run(fs.readFileSync(path.join(WEB, "inflate.js"), "utf8"), "inflate.js");
run(fs.readFileSync(path.join(WEB, "common.js"), "utf8"), "common.js");
run(fs.readFileSync(path.join(WEB, "series.js"), "utf8"), "series.js");
run(fs.readFileSync(path.join(WEB, "facets.js"), "utf8"), "facets.js");
ctx.start = noop; // the template's boot step needs a page; the harness drives it instead
run(fs.readFileSync(path.join(WEB, "templates", `${template}.js`), "utf8"), `${template}.js`);
ctx.__docs = files.map(read);
ctx.__spec = read(path.join(EXPLORER, "fingerprint-fields.json"));
ctx.__metrics = read(path.join(EXPLORER, "metrics.json"));
ctx.__bars = read(path.join(EXPLORER, "bars.json"));
ctx.__query = JSON.parse(queryJson);
ctx.__gzip = (s) => new Uint8Array(zlib.gzipSync(Buffer.from(s, "utf8"), { level: 9 }));
// HARNESS_SERIES_URL: the manifest names each series file there instead of on the site, the way a site built
// with --series-source raw does, and the harness serves that URL as the plain file it is.
ctx.__seriesUrl = process.env.HARNESS_SERIES_URL || "";
// A run file is given to the page as loaded; a series file (vpb-series) is served to getSeries instead, the way
// the site serves it -- gzipped under data/, or plain at its own URL -- so a page that charts series fetches it.
run(`
  FP.fields = __spec.fields;
  DATA.metrics = metricDefs(__metrics.metrics);
  DATA.bars = defaultBars(__bars.bars, __metrics.metrics);
  const gz = new Map(), plain = new Map();
  for (const d of __docs) {
    if (d.schema === "vpb-redirects") { DATA.redirects = d.runs; continue; }
    if (d.schema === "vpb-series") {
      if (__seriesUrl) plain.set(__seriesUrl + "/" + d.run + ".series.json", d);
      else gz.set("data/" + d.run + ".series.json.gz", d);
      continue;
    }
    withReps(d);
    DATA.files.set(d.run.id, Promise.resolve(d));
    const e = manifestEntry(d);
    if (__seriesUrl && e.series_file) e.series_url = __seriesUrl + "/" + e.series_file;
    DATA.runs.push(e);
  }
  fetch = (url) => Promise.resolve({ ok: gz.has(url) || plain.has(url), status: gz.has(url) || plain.has(url) ? 200 : 404,
    json: () => Promise.resolve(plain.get(url)),
    arrayBuffer: () => Promise.resolve(__gzip(JSON.stringify(gz.get(url)))) });
`, "load");

const COMPARE = `(async () => {
  const out = {};
  for (const [name, hash] of Object.entries(__query)) {
    S = parseHash(hash);
    const said = notes; // the round trip below parses again
    const { docs, groups, cells, m } = await compareState();
    const counts = { worse: 0, within: 0, better: 0, noisy: 0, "not comparable": 0, invalid: 0, notOnBoth: 0 };
    for (const c of cells.values()) {
      if (!(c.a && c.b)) { counts.notOnBoth++; continue; }
      counts[comparison(c, m).status]++;
    }
    const setups = groups.flatMap((g) => g.setups);
    const p = setups.find((x) => x.a && x.b) || setups[0];
    const fa = p.a && fingerprint(p.a.run), fb = p.b && fingerprint(p.b.run);
    const back = parseHash(toHash(S));
    const both = [...cells.values()].filter((c) => c.a && c.b);
    out[name] = { a: S.a, b: S.b, tab: S.m, bar: S.bar, m, counts, fa: fa && fa.hash, fb: fb && fb.hash, hash: toHash(S),
      roundTrip: JSON.stringify(back) === JSON.stringify(S), runs: [docs.a.length, docs.b.length],
      setups: setups.map((x) => [x.a && x.a.run.id, x.b && x.b.run.id]),
      rows: [...new Set(both.map((c) => c.row))].sort(),
      comparisons: Object.fromEntries(both.map((c) => [c.ca.id + (c.row.includes("io-threads") ? " " + c.row : ""), comparison(c, m).status])),
      notes: said, shapes: groups.map((g) => g.label), counted: countedOf(groups, m), leftOut: leftOut(groups, docs),
      countedPer: groups.map((g) => countedOf([g], m)), countedText: countedText(groups, leftOut(groups, docs), m),
      benchSets: groups.map((g) => { const x = benchSetOf(g); return x && [x.side, x.set, x.ids.size]; }),
      crossShape: crossShapeCells(docs, groups).map((c) => [c.ca.id, comparison(c, m).why]), items: compareItems().map((i) => [JSON.parse(i.value).r, i.hint]),
      readings: Object.fromEntries(both.map((c) => [c.ca.id, [c.da.run.id, c.db.run.id]])),
      // the run files each side POOLED its reps from, and how many reps that was
      pooled: Object.fromEntries(both.map((c) => [c.ca.id, [c.fa.map((x) => x.doc.run.id).sort(), c.fb.map((x) => x.doc.run.id).sort()]])),
      reps: Object.fromEntries(both.map((c) => [c.ca.id, [c.a[m] ? c.a[m].n : 0, c.b[m] ? c.b[m].n : 0]])),
      panelRows: [...new Set(both.map((c) => c.row + " | " + c.shape))].length, matched: both.length,
      rules: both.map((c) => comparison(c, m).how || "").reduce((o, h) => { const k = h.startsWith("medians") ? "medians"
        : h.startsWith("not comparable") ? "not comparable" : "none";
        o[k] = (o[k] || 0) + 1; return o; }, {}),
      diff: fa && fb ? fingerprintDiff(fa, fb, ["repository", "commit", "build_version", "build_binary_sha256"]) : null };
  }
  return JSON.stringify(out);
})()`;
const SINGLE = `(async () => {
  const out = {};
  for (const [name, hash] of Object.entries(__query)) {
    S = parseHash(hash);
    const r = runOf(await getRun(S.r));
    const cells = [...r.cells.values()];
    out[name] = { s: S.s, r: S.r, tab: S.m, m: r.m, cells: cells.length, label: runLabel(entry(S.r)),
      hash: toHash(S), roundTrip: JSON.stringify(parseHash(toHash(S))) === JSON.stringify(S),
      measured: cells.filter((c) => c.by[r.m] && c.by[r.m].value != null).length,
      sections: sectionsOf(S.s).map((x) => [x.title, cells.filter((c) => x.test(c.mix)).length]),
      values: cells.map((c) => [c.row, c.shape, c.mix, c.by[r.m] ? c.by[r.m].value : null]),
      fingerprint: fingerprint(r.run).hash };
  }
  return JSON.stringify(out);
})()`;
const HISTORY = `(async () => {
  const out = {};
  for (const [name, hash] of Object.entries(__query)) {
    S = parseHash(hash);
    const docs = await Promise.all(runsInView().map((r) => getRun(r.id)));
    const model = historyOf(docs, tabMetric(S.m, docs));
    out[name] = { b: S.b, s: S.s, tab: S.m, m: model.metric, hash: toHash(S),
      roundTrip: JSON.stringify(parseHash(toHash(S))) === JSON.stringify(S),
      branches: branchesAll(), scenarios: scenariosOn(S.b), split: model.split,
      commits: model.commits.map((b) => [b.sha.slice(0, 9), b.time]),
      graphs: model.graphs.map((g) => ({ title: g.title, hasData: g.hasData,
        series: g.series.map((s) => ({ label: s.label, points: s.points.map((p) => [p.sha.slice(0, 9), p.value, p.min, p.max, p.reps, p.run]) })) })) };
  }
  return JSON.stringify(out);
})()`;
const SCENARIOS = `(async () => {
  const out = {};
  const flat = (st) => JSON.stringify({ s: st.s, srcs: st.srcs, off: [...st.off], hide: [...st.hide] });
  for (const [name, hash] of Object.entries(__query)) {
    S = parseHash(hash);
    const sm = scenarioModel(S.s), ms = S.srcs.map((src) => sourceModel(sm.s, src));
    // the state render takes its stale check from must already name what the pickers read, or it draws nothing
    const settled = JSON.stringify([S.s, S.srcs.map((x) => [x.repo, x.branch, x.runs])])
      === JSON.stringify([sm.s, ms.map((m) => [m.repo, m.branch, m.picked])]);
    const view = await viewOf(sm, ms);
    out[name] = { s: sm.s, settled, hash: toHash(S), roundTrip: flat(parseHash(toHash(S))) === flat(S),
      cap: FACET_MAX_LINES, matched: view.all.length, drawn: view.drawn.length,
      labels: view.all.map((l) => l.label), colors: view.all.map((l) => l.color),
      keys: view.all.map((l) => l.key), ids: view.all.map((l) => l.cell.id),
      srcs: view.srcs.map((v) => ({ repo: v.m.repo, branch: v.m.branch, name: v.m.name, runs: v.m.picked,
        cells: v.items.length, byId: v.byId, sel: v.sel, matched: v.lines.length,
        series: seriesIds(v.lines.map((l) => l.cell)),
        facets: v.facets.map((f) => ({ key: f.key, label: f.label, path: f.path, values: f.values.map((x) => x.value),
          counts: f.values.map((x) => x.n) })),
        shared: v.shared.map((g) => g.map((i) => v.items[i].cell.id)) })) };
  }
  return JSON.stringify(out);
})()`;
const EVAL = `(async () => {
  const out = {};
  for (const [name, expr] of Object.entries(__query)) out[name] = await eval(expr);
  return JSON.stringify(out);
})()`;
run(mode.startsWith("eval:") ? EVAL : { compare: COMPARE, history: HISTORY, scenarios: SCENARIOS }[template] || SINGLE, "query").then((s) => process.stdout.write(s)).catch((e) => {
  console.error(e.stack || e);
  process.exit(1);
});
