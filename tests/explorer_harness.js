// Runs the explorer's own template code (web/model.js, web/common.js, web/series.js plus one template) in node,
// with no DOM, over the published layout -- data/index.json and one vpb-result/2 file per rundef -- and prints
// what the template computes as JSON. Used by tests/test_explorer.py.
//
// usage: node explorer_harness.js <template> <{name: JS expression} JSON> <index.json> <result.json>...
//        the template is cells-index, cell, result, compare, commits or overlay; each expression is evaluated
//        with the index loaded and every result file already in DATA.files, and its value is printed under its
//        own name. An expression may await, so getResult and getSeries read as they do in a page.
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const zlib = require("zlib");

const EXPLORER = path.join(__dirname, "..", "dashboards", "explorer");
const WEB = path.join(EXPLORER, "web");
const [template, queryJson, ...files] = process.argv.slice(2);
const read = (f) => JSON.parse(f.endsWith(".gz") ? zlib.gunzipSync(fs.readFileSync(f)).toString("utf8") : fs.readFileSync(f, "utf8"));
const noop = () => {};
// The site's data files are gzipped and common.js inflates them, so the context carries what it inflates with:
// the platform's DecompressionStream, unless HARNESS_NO_DECOMPRESSION asks for inflate.js instead, the way a
// browser that has none reads the same bytes.
const ctx = vm.createContext({ console, URLSearchParams, Promise, addEventListener: noop, location: { hash: "" },
  history: { replaceState: noop }, fetch: null, TextDecoder, TextEncoder, Response, Blob,
  DecompressionStream: process.env.HARNESS_NO_DECOMPRESSION ? undefined : DecompressionStream });
const run = (code, name) => vm.runInContext(code, ctx, { filename: name });
run(fs.readFileSync(path.join(WEB, "inflate.js"), "utf8"), "inflate.js");
run(fs.readFileSync(path.join(WEB, "model.js"), "utf8"), "model.js");
run(fs.readFileSync(path.join(WEB, "common.js"), "utf8"), "common.js");
run(fs.readFileSync(path.join(WEB, "series.js"), "utf8"), "series.js");
ctx.start = noop; // the template's boot step needs a page; the harness drives it instead
run(fs.readFileSync(path.join(WEB, "templates", `${template}.js`), "utf8"), `${template}.js`);
ctx.__index = read(files[0]);
ctx.__docs = files.slice(1).map(read);
ctx.__spec = read(path.join(EXPLORER, "model-fields.json"));
ctx.__metrics = read(path.join(EXPLORER, "metrics.json"));
ctx.__bars = read(path.join(EXPLORER, "bars.json"));
ctx.__query = JSON.parse(queryJson);
ctx.__gzip = (s) => new Uint8Array(zlib.gzipSync(Buffer.from(s, "utf8"), { level: 9 }));
// HARNESS_SERIES_URL: the index names each series file there instead of on the site, the way a site built with
// --series-source raw does, and the harness serves that URL as the plain file it is.
ctx.__seriesUrl = process.env.HARNESS_SERIES_URL || "";
// The index is loaded the way load() loads it; a result file is handed to the page already read, and a series
// file (vpb-series/2) is served to getSeries instead, the way the site serves it -- gzipped under data/, or
// plain at its own URL -- so a page that charts series fetches it.
run(`
  DATA.metrics = metricDefs(__metrics.metrics);
  DATA.bars = defaultBars(__bars.bars, __metrics.metrics);
  DATA.spec = __spec;
  const gz = new Map(), plain = new Map();
  for (const d of __docs) {
    if (d.schema === "vpb-series/2") {
      if (__seriesUrl) plain.set(__seriesUrl + "/" + d.rundef + "/series.json", d);
      else gz.set("data/" + d.rundef + "/series.json.gz", d);
      continue;
    }
    DATA.files.set(d.rundef.fingerprint, Promise.resolve(d));
  }
  readIndex(__index);
  if (__seriesUrl) for (const r of DATA.results) if (r.series_file) r.series_url = __seriesUrl + "/" + r.rundef + "/" + r.series_file;
  fetch = (url) => Promise.resolve({ ok: gz.has(url) || plain.has(url), status: gz.has(url) || plain.has(url) ? 200 : 404,
    json: () => Promise.resolve(plain.get(url)),
    arrayBuffer: () => Promise.resolve(__gzip(JSON.stringify(gz.get(url)))) });
`, "load");

run(`(async () => {
  const out = {};
  for (const [name, expr] of Object.entries(__query)) out[name] = await eval(expr);
  return JSON.stringify(out);
})()`, "query").then((s) => process.stdout.write(s)).catch((e) => {
  console.error(e.stack || e);
  process.exit(1);
});
