/* Cells: every published cell, filtered by scenario and by any identity field, with how many rundefs it has and
   each rundef's median in the metric shown. The way into the Cell view. Needs common.js and web/model.js.
   URL: #s=<scenario>&f.<field>=<value>&binary=<key>&host=<key>&q=<words>&m=<tab> */
"use strict";

let S = { s: null, f: {}, binary: null, host: null, q: "", m: "tps" };

function parseHash(hash) {
  const p = new URLSearchParams((hash || "").replace(/^#/, ""));
  const f = {};
  for (const [k, v] of p) if (k.startsWith("f.") && v !== "") f[k.slice(2)] = v;
  return { s: p.get("s") || null, f, binary: p.get("binary") || null, host: p.get("host") || null,
    q: p.get("q") || "", m: parseTab(p) };
}
function toHash(st) {
  const p = new URLSearchParams();
  if (st.s) p.set("s", st.s);
  for (const k of Object.keys(st.f).sort()) p.set(`f.${k}`, String(st.f[k]));
  if (st.binary) p.set("binary", st.binary);
  if (st.host) p.set("host", st.host);
  if (st.q) p.set("q", st.q);
  if (st.m && st.m !== "tps") p.set("m", st.m);
  return `#${p}`;
}
const setState = (next) => { S = next; location.hash = toHash(S); render(); };

// ---------- the view ----------
// The cells in view: the scenario, every identity field filter, the binary and host filters (a cell is in view
// when one of its results used them) and the words typed, all of which narrow the same list.
function cellsInView(st) {
  const words = (st.q || "").toLowerCase().split(/\s+/).filter(Boolean);
  return DATA.cells.map((c) => cellOf(c.key)).filter((c) => {
    if (st.s && c.scenario !== st.s) return false;
    for (const [f, v] of Object.entries(st.f)) if (String((c.identity || {})[f]) !== String(v)) return false;
    const rs = c.results.filter((r) => (!st.binary || r.binary === st.binary) && (!st.host || r.host === st.host));
    if (!rs.length) return false;
    c.shown = rs;
    if (words.length) {
      const t = `${c.scenario} ${c.label} ${c.key}`.toLowerCase();
      if (!words.every((w) => t.includes(w))) return false;
    }
    return true;
  });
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

// one select: a label, the "any" choice and one option per value
function pickOne(label, of, value, options, onpick) {
  const sel = h("select", { onchange: (e) => onpick(e.target.value || null) },
    h("option", { value: "" }, "any"),
    options.map(([v, hint]) => h("option", { value: String(v), selected: String(v) === String(value ?? "") }, hint ? `${v} (${hint})` : String(v))));
  return h("label", { class: "control", "data-ui": "Cells Filter", "data-ui-of": of }, h("span", {}, label), sel);
}

function filters(st) {
  const box = document.getElementById("filters");
  const fields = st.s ? identityFields(st.s) : [];
  const text = h("input", { type: "search", value: st.q, oninput: (e) => { S.q = e.target.value; location.hash = toHash(S); drawTables(); } });
  const bins = [...new Set(DATA.results.map((r) => r.binary))].map((k) => [k, binaryLabel(k)])
    .sort((a, b) => a[1].localeCompare(b[1]));
  const hosts = [...new Set(DATA.results.map((r) => r.host))].map((k) => [k, hostLabel(k)])
    .sort((a, b) => a[1].localeCompare(b[1]));
  box.replaceChildren(
    pickOne("Scenario", "scenario", st.s, scenarios().map((s) => [s, null]), (v) => setState({ ...S, s: v, f: {} })),
    ...fields.map((f) => pickOne(fieldTitle(f), f, st.f[f], fieldValues(st.s, f).map(([v, n]) => [v, `${n} cells`]),
      (v) => { const next = { ...S.f }; if (v == null) delete next[f]; else next[f] = v; setState({ ...S, f: next }); })),
    h("label", { class: "control", "data-ui": "Cells Filter", "data-ui-of": "binary" }, h("span", {}, "Binary"),
      h("select", { onchange: (e) => setState({ ...S, binary: e.target.value || null }) }, h("option", { value: "" }, "any"),
        bins.map(([k, l]) => h("option", { value: k, selected: k === st.binary }, l)))),
    h("label", { class: "control", "data-ui": "Cells Filter", "data-ui-of": "host" }, h("span", {}, "Host"),
      h("select", { onchange: (e) => setState({ ...S, host: e.target.value || null }) }, h("option", { value: "" }, "any"),
        hosts.map(([k, l]) => h("option", { value: k, selected: k === st.host }, l)))),
    h("label", { class: "control", "data-ui": "Cells Filter", "data-ui-of": "words" }, h("span", {}, "Find"), text));
}

// a scenario's cells as one table: a column per identity field, then the rundefs and their medians
function scenarioTable(scenario, cells, m) {
  const fields = identityFields(scenario);
  const unit = munit(m);
  const rows = cells.map((c) => {
    const short = rundefShort(c.shown);
    const medians = c.shown.map((r, i) => {
      const v = medianOf(r, m);
      return h("span", { class: "rundef-median" }, resultLink(r, v == null ? "not measured" : compact(v, unit), S.m),
        h("span", { class: "sub" }, ` ${resultLabel(r, short[i])}`));
    });
    return h("tr", {},
      h("th", { scope: "row" }, cellLink(c, S.m)),
      fields.map((f) => h("td", {}, (c.identity || {})[f] == null ? "" : identityValue(f, c.identity[f]))),
      h("td", { class: "num" }, c.shown.length),
      h("td", {}, h("div", { class: "medians" }, medians)));
  });
  return h("section", { class: "block", "data-ui": "Cells Table", "data-ui-of": scenario },
    h("h2", {}, `${scenario} · ${cells.length} ${cells.length === 1 ? "cell" : "cells"}`),
    h("div", { class: "scroll" }, h("table", { class: "wide cells" },
      h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Cell"), fields.map((f) => h("th", { scope: "col" }, fieldTitle(f))),
        h("th", { scope: "col", class: "num" }, "Rundefs"), h("th", { scope: "col" }, mlabel(m)))),
      h("tbody", {}, rows))));
}

function drawTables() {
  const out = document.getElementById("out");
  const cells = cellsInView(S);
  const m = tabMetric(S.m, DATA.results);
  document.getElementById("meta").textContent = `${dataLine()} · ${cells.length} in view`;
  if (!cells.length) {
    out.replaceChildren(tabBar(S.m, (t) => setState({ ...S, m: t })),
      h("p", { class: "note", "data-ui": "Empty Note" }, "No cell matches these filters."));
    return;
  }
  const byScenario = [...new Set(cells.map((c) => c.scenario))].sort();
  out.replaceChildren(
    tabBar(S.m, (t) => setState({ ...S, m: t })),
    h("p", { class: "note", "data-ui": "Method Note" },
      "A cell is a scenario and the values of the identity fields it declares; a setting off that list never splits "
      + "a cell, so it is one of the cell's rundefs instead. A rundef's median is the median of every rep it pooled."),
    ...byScenario.map((s) => scenarioTable(s, cells.filter((c) => c.scenario === s), m)));
}

function render() {
  filters(S);
  drawTables();
}

start(() => {
  S = parseHash(location.hash);
  render();
  onHashChange(() => { S = parseHash(location.hash); render(); });
});
