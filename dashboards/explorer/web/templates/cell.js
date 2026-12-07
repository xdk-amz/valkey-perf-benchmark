/* Cell: one cell's identity, then its rundefs side by side -- a column per rundef and a row per thing that
   differs between them (binary fields, host fields, non-identity settings) -- with each rundef's median and its
   rep spread. Two picked rundefs open Compare. Needs common.js and web/model.js.
   URL: #c=<cell key>&m=<tab> */
"use strict";

let S = { c: null, m: "tps" };
let picked = [];

function parseHash(hash) {
  const p = new URLSearchParams((hash || "").replace(/^#/, ""));
  return { c: p.get("c") || null, m: parseTab(p) };
}
function toHash(st) {
  const p = new URLSearchParams();
  if (st.c) p.set("c", st.c);
  if (st.m && st.m !== "tps") p.set("m", st.m);
  return `#${p}`;
}
const setState = (next) => { S = next; location.hash = toHash(S); render(); };

// the cell a hash names, or the first published one
function cellInView(st) {
  const c = st.c ? cellOf(st.c) : null;
  if (c) return { cell: c, notes: [] };
  const first = DATA.cells.map((x) => cellOf(x.key)).find((x) => x.results.length);
  return { cell: first || null, notes: st.c ? [`The link's cell ${st.c} is not in the published data.`] : [] };
}

// the identity of the cell, field by field, in the spec's order
function identityBlock(c) {
  const ident = c.identity || {};
  const fields = identityFields(c.scenario);
  return h("section", { class: "block", "data-ui": "Cell Identity" },
    h("h2", { "data-ui": "Cell Title" }, c.label),
    h("dl", { class: "kv" }, h("dt", {}, "Scenario"), h("dd", {}, c.scenario),
      fields.map((f) => [h("dt", {}, fieldTitle(f)), h("dd", {}, ident[f] == null ? h("span", { class: "nr" }, "any") : identityValue(f, ident[f]))]),
      h("dt", {}, "Cell key"), h("dd", {}, h("code", { class: "mono" }, c.key))));
}

// the rundefs of the cell as columns: the median and its spread, then a row per thing that differs
function rundefTable(c, m) {
  const rs = c.results, unit = munit(m);
  const short = rundefShort(rs);
  const diffs = rundefDiffs(rs);
  const groups = [...new Set(diffs.map((d) => d.group))];
  const head = h("tr", {}, h("th", { scope: "col" }, "Rundef"), rs.map((r, i) => h("th", { scope: "col" },
    h("div", {}, resultLink(r, binaryLabel(r.binary), S.m)),
    h("div", { class: "sub" }, [hostLabel(r.host), short[i]].filter(Boolean).join(" · ")),
    h("div", {}, h("label", { class: "pickbox" },
      h("input", { type: "checkbox", checked: picked.includes(r.rundef), onchange: (e) => pick(r.rundef, e.target.checked) }), " compare")))));
  const valueRow = h("tr", { class: "median" }, h("th", { scope: "row" }, mlabel(m)), rs.map((r) => {
    const v = medianOf(r, m), sp = spreadPct(r, m);
    return h("td", {}, v == null ? h("span", { class: "nr" }, "not measured") : exact(v, unit),
      sp == null ? null : h("span", { class: "sub" }, ` spread ${+sp.toFixed(2)}% over ${r.metrics[m].n} reps`));
  }));
  const repRow = h("tr", {}, h("th", { scope: "row" }, "Reps"), rs.map((r) => h("td", {}, `${r.reps}`,
    (r.data_sets || []).length ? h("span", { class: "sub" }, ` ${r.data_sets.join(", ")}`) : null)));
  const rows = groups.flatMap((g) => [
    h("tr", { class: "grouphead" }, h("th", { scope: "row", colspan: rs.length + 1 }, g)),
    ...diffs.filter((d) => d.group === g).map((d) => h("tr", {}, h("th", { scope: "row" }, diffMark(), d.title),
      d.values.map((v) => h("td", {}, v === undefined ? h("span", { class: "nr" }, "not recorded") : h("span", { class: "mono" }, v))))),
  ]);
  return h("section", { class: "block", "data-ui": "Rundefs Table" },
    h("h2", {}, `${rs.length} ${rs.length === 1 ? "rundef" : "rundefs"} in this cell`),
    h("p", { class: "note", "data-ui": "Method Note" }, diffs.length
      ? "Each column is a rundef: the cell on one binary and one host with its own non-identity inputs. The rows below "
        + "the reading are what differs between them."
      : rs.length > 1 ? "The rundefs differ in nothing the results record." : "This cell has one rundef, so nothing differs."),
    h("div", { class: "scroll" }, h("table", { class: "wide rundefs" }, h("thead", {}, head),
      h("tbody", {}, valueRow, repRow, rows))));
}

// what the picked rundefs open: Compare for two, Overlay for two or more
function pickBar(c) {
  const chosen = picked.filter((fp) => c.results.some((r) => r.rundef === fp));
  const parts = [h("span", { class: "sub" }, chosen.length === 2 ? "Two rundefs picked."
    : `Pick two rundefs to compare (${chosen.length} picked).`)];
  if (chosen.length === 2) parts.push(h("a", { href: compareHref(chosen[0], chosen[1], S.m), target: "_self" }, "Compare them"));
  if (chosen.length >= 2) parts.push(h("a", { href: overlayHref(chosen), target: "_self" }, "Overlay their series"));
  return h("div", { class: "pickbar", "data-ui": "Compare Picks" }, parts);
}
function pick(fp, on) {
  picked = on ? [...picked.filter((x) => x !== fp), fp].slice(-2) : picked.filter((x) => x !== fp);
  render();
}

function render() {
  const out = document.getElementById("out");
  const { cell, notes } = cellInView(S);
  if (!cell) {
    document.getElementById("meta").textContent = dataLine();
    out.replaceChildren(noticeBlock(notes) || h("p", { class: "note", "data-ui": "Empty Note" }, "No cell is published yet."));
    return;
  }
  const m = tabMetric(S.m, cell.results);
  document.getElementById("meta").textContent = `${dataLine()} · ${cell.results.length} in this cell`;
  out.replaceChildren(...[
    noticeBlock(notes),
    tabBar(S.m, (t) => setState({ ...S, m: t })),
    h("nav", { class: "back", "data-ui": "Cell Links" },
      h("a", { href: cellsHref({ s: cell.scenario, m: S.m === "tps" ? null : S.m }), target: "_self" }, "All cells"),
      " · ",
      h("a", { href: commitsHref(cell.key, S.m), target: "_self" }, "Over commits")),
    identityBlock(cell),
    pickBar(cell),
    rundefTable(cell, m),
  ].filter(Boolean));
}

start(() => {
  S = parseHash(location.hash);
  render();
  onHashChange(() => { S = parseHash(location.hash); picked = []; render(); });
});
