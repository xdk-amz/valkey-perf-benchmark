/* Template: Scenarios. The cells of one scenario, from one or more sources (a repository, a branch and the runs
   of them), picked by the dimensions they differ in, each a line in one chart per per-second series, the same
   view Cells over time draws (TEMPLATES.md). */
"use strict";

// ---------- state <-> URL ----------
// s: the scenario, shared by every source; src<i>.repo, src<i>.branch, src<i>.run (repeated) and
// src<i>.f.<dimension>=<value> (repeated): one source's levels, the runs whose cells it draws and its ticked
// values; off: the series not shown; hide: the lines that are off. A link written before the view held several
// sources (repo=, branch=, run=, f.<dimension>=) reads as src0.
let S = null;
let lastHash = "";
const SRC = /^src(\d+)\.(.+)$/;
const ONE_SOURCE = new Set(["repo", "branch", "run"]);
const newSource = () => ({ repo: null, branch: null, runs: [], f: {} });
function parseHash(hash) {
  const groups = new Map();
  let s = null, off = "", hide = [];
  for (const [k, v] of new URLSearchParams(hash.replace(/^#/, ""))) {
    const m = SRC.exec(k), key = m ? m[2] : k, at = m ? +m[1] : 0;
    if (k === "s") s = v;
    else if (k === "off") off = v;
    else if (k === "hide") hide.push(v);
    else if (m || ONE_SOURCE.has(key) || key.startsWith("f.")) groups.set(at, [...(groups.get(at) || []), [key, v]]);
  }
  const srcs = [...groups.keys()].sort((a, b) => a - b).map((i) => {
    const g = groups.get(i), one = (k) => (g.find(([x]) => x === k) || [])[1] || null;
    return { repo: one("repo"), branch: one("branch"),
      runs: [...new Set(g.filter(([x]) => x === "run").map(([, v]) => v))], f: parseFacetSel(g) };
  });
  return settle({ s, srcs: srcs.length ? srcs : [newSource()],
    off: new Set(off.split(",").filter(Boolean)), hide: new Set(hide) });
}
// the scenario, the levels and the runs the pickers settle on: a scenario or a level the hash leaves out, or no
// run at all, takes its default here, so the state is settled before its hash is taken and render draws what
// the pickers read
function settle(st) {
  st.s = scenarioModel(st.s).s;
  st.srcs = st.srcs.map((src) => {
    const m = sourceModel(st.s, src);
    return { ...src, repo: m.repo, branch: m.branch, runs: m.picked };
  });
  return st;
}
function toHash(st) {
  const q = new URLSearchParams(st.s ? [["s", st.s]] : []);
  st.srcs.forEach((src, i) => {
    const p = `src${i}.`;
    if (src.repo) q.set(`${p}repo`, src.repo);
    if (src.branch) q.set(`${p}branch`, src.branch);
    for (const id of src.runs) q.append(`${p}run`, id);
    for (const [k, v] of facetSelParams(src.f)) q.append(p + k, v);
  });
  if (st.off.size) q.set("off", [...st.off].join(","));
  for (const k of st.hide) q.append("hide", k);
  return "#" + q.toString();
}
function commit() {
  settle(S);
  addNote = null;
  const hsh = toHash(S);
  if (hsh !== location.hash) { lastHash = hsh; location.hash = hsh; }
  render();
}

// ---------- the pickers ----------
// The scenario is shared, so it is picked once; each source then picks a repository and a branch that have runs
// of it, and the runs of them.
function scenarioModel(want) {
  const all = families();
  const n = (v) => runsOf(v).length;
  return { s: all.includes(want) ? want : all[0],
    scenarios: all.map((v) => ({ value: v, label: v, hint: `${n(v)} ${n(v) === 1 ? "run" : "runs"}` })) };
}
// One source: the repositories with runs of the scenario, then the branches of the one picked, then its runs,
// newest first, each with a checkbox. A level whose value is gone takes its first choice; the runs take the
// newest when none is left.
function sourceModel(s, src) {
  const all = runsOf(s), uniq = (xs) => [...new Set(xs)];
  const count = (xs, v) => xs.filter((x) => x === v).length;
  const level = (vals, want) => { const vs = uniq(vals); return [vs, vs.includes(want) ? want : vs[0]]; };
  const [repos, repo] = level(all.map((e) => e.build.repo), src.repo);
  const inRepo = all.filter((e) => e.build.repo === repo);
  const [branches, branch] = level(inRepo.map((e) => e.build.ref), src.branch);
  const of = inRepo.filter((e) => e.build.ref === branch).sort(newest);
  const on = of.filter((e) => src.runs.includes(e.id));
  const picked = on.length ? on.map((e) => e.id) : of.slice(0, 1).map((e) => e.id);
  const opts = (vs, by) => vs.map((v) => ({ value: v, label: v, hint: `${by(v)} ${by(v) === 1 ? "run" : "runs"}` }));
  return { repo, branch, picked, name: sourceName(repo, branch),
    runs: of.map((e) => ({ id: e.id, label: runShort(e), checked: picked.includes(e.id) })),
    repos: opts(repos, (v) => count(all.map((e) => e.build.repo), v)),
    branches: opts(branches, (v) => count(inRepo.map((e) => e.build.ref), v)) };
}
// A source's short name for the legend: its branch, with the repository's own name in front when the branch
// says nothing of it, so valkey-io/valkey · unstable reads "valkey unstable" while a branch named after the
// work it carries keeps its own name ("data-tiering-unstable").
function sourceName(repo, branch) {
  if (!repo) return branch || "";
  const name = repo.split("/").pop();
  if (!branch) return name;
  const words = (x) => x.toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
  const said = new Set(words(branch));
  return words(name).some((w) => said.has(w)) ? branch : `${name} ${branch}`;
}
// A colour family per source, so one source's lines read together: its own hue, a step of lightness per line.
// A view with one source keeps the chart's own colours.
const SOURCE_HUES = [[255, 0.11], [52, 0.14], [155, 0.11], [330, 0.14], [210, 0.09], [100, 0.12]];
const SOURCE_LIGHT = [45, 58, 70, 38, 52, 64];
function sourceColor(si, j) {
  const [hue, chroma] = SOURCE_HUES[si % SOURCE_HUES.length];
  return `oklch(${SOURCE_LIGHT[j % SOURCE_LIGHT.length]}% ${chroma} ${hue})`;
}

// a pick at one level keeps the levels above it in that source; its runs are of the old branch, so they go. The
// ticked values stay: a dimension the new cells do not have simply stops filtering.
function pickLevel(i, key, v) {
  const src = S.srcs[i];
  S.srcs[i] = { repo: key === "repo" ? v : src.repo, branch: key === "repo" ? null : v, runs: [], f: src.f };
  S.hide = new Set();
  commit();
}
// a new scenario has its own dimensions and its own runs, so every source keeps its repository and branch only
function pickScenario(v) {
  S.s = v;
  S.srcs = S.srcs.map((src) => ({ repo: src.repo, branch: src.branch, runs: [], f: {} }));
  S.hide = new Set();
  commit();
}
// check a run to draw its matching cells, uncheck it to take them off; the last one checked stays
function setRun(i, id, on) {
  const m = sourceModel(S.s, S.srcs[i]);
  const next = on ? [...m.picked, id] : m.picked.filter((x) => x !== id);
  S.srcs[i] = { ...S.srcs[i], runs: next.length ? next : m.picked };
  commit();
}
// Add a source: the newest repository and branch with runs of this scenario that is not a source yet, with a
// copy of the last source's ticked values. The scenario is shared, so a pair with no run of it is never offered;
// when every pair is a source already the page says so and adds none.
function addSource() {
  const have = new Set(S.srcs.map((src) => `${src.repo}\u0001${src.branch}`));
  const free = runsOf(S.s).find((e) => !have.has(`${e.build.repo}\u0001${e.build.ref}`));
  if (!free) {
    addNote = `Every repository and branch with runs of ${S.s} is a source already.`;
    return render();
  }
  const prev = S.srcs[S.srcs.length - 1];
  S.srcs = [...S.srcs, { repo: free.build.repo, branch: free.build.ref, runs: [], f: { ...(prev ? prev.f : {}) } }];
  commit();
}
function removeSource(i) {
  if (S.srcs.length < 2) return;
  S.srcs = S.srcs.filter((_, j) => j !== i);
  S.hide = new Set();
  srcUi.length = S.srcs.length; // the controls stay with their position, so the tail goes and none is re-keyed
  commit();
}

// ---------- the cells ----------
// every cell of the scenario on a source's branch, with the run it was measured in
async function sourceCells(s, m) {
  const of = runsOf(s).filter((e) => e.build.repo === m.repo && e.build.ref === m.branch);
  // the runs checked are charted, so their series files come too; the others only fill the facets
  const docs = await Promise.all(of.map((e) => (m.picked.includes(e.id) ? getSeries(e.id) : getRun(e.id))));
  return docs.flatMap((doc) => doc.cells.filter((c) => c.family === s).map((cell) => ({ run: doc.run, doc, cell })));
}
// a line's key: its run and cell, with its source when that is not the first, so two sources drawing one run
// keep their own lines and a link written for a single source still names the lines it hid
const lineKey = (si, runId, cellId) => (si ? `s${si}/` : "") + cellKey(runId, cellId);
// One source's matching cells as the shared view's cells: the values the cell differs in, its source's name when
// there are several, and a colour from its source's own family.
function linesOf(v, nsrc) {
  const { m, items, facets, byId, shared, sel } = v;
  const named = new Set(shared.flat());
  const out = [];
  items.forEach((it, i) => {
    if (!m.picked.includes(it.run.id) || !facetHit(facets, sel, i)) return;
    const own = byId ? it.cell.id : facetLabelOf(facets, i) + (named.has(i) ? ` \u00b7 ${it.cell.id}` : "");
    // in the order the dimensions list their values, so the lines read in the order the sidebar does
    const at = facets.map((f) => f.values.findIndex((x) => x.value === f.at[i]));
    out.push({ key: lineKey(v.i, it.run.id, it.cell.id), label: nsrc > 1 ? `${m.name} \u00b7 ${own}` : own,
      at, cell: it.cell, doc: it.doc, run: it.run });
  });
  out.sort((a, b) => a.at.reduce((d, x, i) => d || x - b.at[i], 0) || a.key.localeCompare(b.key));
  return out.map((c, j) => ({ ...c, color: nsrc > 1 ? sourceColor(v.i, j) : LINE_COLORS[j % LINE_COLORS.length] }));
}
// What the page draws: per source its cells, the dimensions those cells differ in and the lines they make, then
// every source's lines in source order, capped as one chart's worth.
async function viewOf(sm, ms) {
  const srcs = await Promise.all(ms.map(async (m, i) => {
    const items = await sourceCells(sm.s, m);
    const d = deriveFacets(items);
    return { i, src: S.srcs[i], m, items, ...d, sel: cleanFacetSel(S.srcs[i].f, d.facets) };
  }));
  for (const v of srcs) v.lines = linesOf(v, srcs.length);
  const all = srcs.flatMap((v) => v.lines);
  return { sm, srcs, all, drawn: all.slice(0, FACET_MAX_LINES) };
}

// ---------- the page ----------
// One source's own controls, kept across renders so a pick keeps its focus. They stay with their position in the
// list, not with a source, so removing one drops the last set of controls.
let scenarioLevel = null, addNote = null, srcUi = [];
function uiFor(i) {
  if (!srcUi[i]) {
    srcUi[i] = { repo: combobox("Repository", (v) => pickLevel(i, "repo", v)),
      branch: combobox("Branch", (v) => pickLevel(i, "branch", v)),
      facets: h("div", { class: "facets", role: "group", "data-ui": "Facets" }), open: false };
  }
  return srcUi[i];
}
// the scenario, then a block per source: its levels, its runs and the dimensions of its own cells
function renderControls(sm, ms) {
  scenarioLevel.set(sm.scenarios, sm.s);
  document.getElementById("sources").replaceChildren(...ms.map((m, i) => sourceBlock(i, m, ms.length)),
    h("div", { class: "add-source", "data-ui": "Add Source" }, h("button", { type: "button", class: "copy", onclick: addSource }, "Add source"),
      addNote ? h("span", { class: "note", "data-ui": "Add Source Note" }, addNote) : null));
}
function sourceBlock(i, m, nsrc) {
  const u = uiFor(i);
  u.repo.set(m.repos, m.repo);
  u.branch.set(m.branches, m.branch);
  u.facets.setAttribute("aria-label", `Dimensions of ${m.name}`);
  u.facets.setAttribute("data-ui-of", m.name);
  const n = m.runs.filter((r) => r.checked).length;
  const d = h("details", { class: "runs-pick", "data-ui": "Runs Fold" }, h("summary", {}, `${n} of ${m.runs.length} checked`),
    h("fieldset", {}, h("legend", { class: "sr" }, `Runs of ${m.name}, newest first`),
      m.runs.map((r) => h("label", { title: r.id, "data-ui": "Run Checkbox", "data-ui-of": r.id },
        h("input", { type: "checkbox", checked: r.checked, onchange: (e) => setRun(i, r.id, e.target.checked) }),
        h("span", {}, r.label)))));
  d.open = u.open;
  d.addEventListener("toggle", () => { u.open = d.open; });
  d.addEventListener("keydown", (e) => { if (e.key === "Escape" && d.open) { d.open = false; d.querySelector("summary").focus(); } });
  return h("section", { class: nsrc > 1 ? "source many" : "source", "aria-label": `Source ${i + 1}: ${m.name}`,
    "data-ui": "Source Block", "data-ui-of": m.name,
    style: nsrc > 1 ? `border-left-color: ${sourceColor(i, 0)}` : null },
  h("div", { class: "selectors" }, h("div", { class: "pick", "data-ui": "Run Picker", "data-ui-of": `Source ${i + 1}` }, u.repo.el, u.branch.el,
    h("div", { class: "control runs" }, h("span", { class: "control-label" }, "Run"), d)),
  nsrc > 1 ? h("button", { type: "button", class: "copy", "data-ui": "Remove Source Button", onclick: () => removeSource(i) }, "Remove") : null),
  u.facets);
}
// a fieldset per dimension of that source's cells, a checkbox per value with the cells it has
function renderFacets(v) {
  const box = uiFor(v.i).facets;
  const tick = (f, val, on) => {
    const vs = new Set(v.sel[f.key] || []);
    on ? vs.add(val) : vs.delete(val);
    const f2 = { ...S.srcs[v.i].f, [f.key]: [...vs] };
    if (!vs.size) delete f2[f.key];
    S.srcs[v.i] = { ...S.srcs[v.i], f: f2 };
    commit();
  };
  box.replaceChildren(...v.facets.map((f) => h("fieldset", { class: "facet", "data-ui": "Facet", "data-ui-of": f.label }, h("legend", {}, f.label),
    f.values.map((val) => h("label", { title: `${f.path} · ${val.n} ${val.n === 1 ? "cell" : "cells"}` },
      h("input", { type: "checkbox", checked: (v.sel[f.key] || []).includes(val.value), onchange: (e) => tick(f, val.value, e.target.checked) }),
      h("span", {}, val.value))))));
}
// a chip per line: the checkbox takes its line off, and the cell id opens its run in Single run
function chips(cs) {
  return cs.map((c) => cellChip(c, !S.hide.has(c.key), () => { S.hide.has(c.key) ? S.hide.delete(c.key) : S.hide.add(c.key); commit(); },
    [h("span", {}, c.label), h("a", { href: `index.html#${new URLSearchParams({ s: c.cell.family, run: c.run.id })}`, target: "_self", class: "sub mono" }, ` ${c.cell.id}`)]));
}

async function render() {
  const out = document.getElementById("out"), want = toHash(S);
  const sm = scenarioModel(S.s), ms = S.srcs.map((src) => sourceModel(sm.s, src));
  out.setAttribute("aria-busy", "true");
  renderControls(sm, ms);
  let view;
  try {
    view = await viewOf(sm, ms);
  } catch (e) {
    out.removeAttribute("aria-busy");
    out.replaceChildren(loadError(e, render));
    return;
  }
  if (toHash(S) !== want) return; // a newer state is rendering
  out.removeAttribute("aria-busy");
  for (const v of view.srcs) renderFacets(v);
  const { all, drawn, srcs } = view;
  document.getElementById("chips").replaceChildren(...chips(drawn));
  const shown = drawn.filter((c) => !S.hide.has(c.key));
  const ids = seriesIds(drawn.map((c) => c.cell));
  document.getElementById("metrics").replaceChildren(...seriesPicks(ids, S.off, (off) => { S.off = off; commit(); }));
  const inRuns = srcs.reduce((n, v) => n + v.items.filter((it) => v.m.picked.includes(it.run.id)).length, 0);
  const count = `${all.length} of ${inRuns} cells in the runs checked match`;
  const notes = [h("p", { class: "note", "data-ui": "Match Count Note" }, all.length > drawn.length
    ? `${count}; the first ${FACET_MAX_LINES} are drawn. Tick more values to narrow it.` : count)];
  for (const v of srcs.filter((x) => x.byId || x.shared.length)) {
    const whose = srcs.length > 1 ? `${v.m.name}: ` : "";
    notes.push(h("p", { class: "note", "data-ui": "Grouping Note" }, v.byId
      ? `${whose}the cells of this scenario carry no config that tells them apart, so each cell is its own line, named by its cell id.`
      : `${whose}${v.shared.reduce((n, g) => n + g.length, 0)} cells share their values on every dimension; those lines carry their cell id too.`));
  }
  if (!all.length) return out.replaceChildren(...notes, h("p", { "data-ui": "Empty Note" }, "No cell of the runs checked matches. Untick a value, or check another run."));
  out.replaceChildren(...notes, h("p", { class: "note", "data-ui": "Series Note" }, LINES_NOTE), ...[cellCards(shown), cellTimeCharts(shown, ids, S.off)].filter(Boolean));
}

function wire() {
  scenarioLevel = combobox("Scenario", pickScenario);
  scenarioLevel.el.classList.add("combo-scenario");
  document.getElementById("pick-scenario").prepend(scenarioLevel.el);
  window.addEventListener("hashchange", () => {
    if (location.hash === lastHash) return;
    lastHash = location.hash;
    S = parseHash(location.hash);
    render();
  });
}

start(() => {
  S = parseHash(location.hash);
  lastHash = location.hash;
  document.getElementById("meta").textContent = `${DATA.runs.length} runs · ${families().length} scenarios`;
  wire();
  return render();
});
