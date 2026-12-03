/* Template: Scenarios. The cells of one scenario picked by the dimensions they differ in, each a line in one
   chart per per-second series, the same view Cells over time draws (TEMPLATES.md). */
"use strict";

// ---------- state <-> URL ----------
// repo, branch and s: the scenario in view; run: the runs whose cells are drawn, repeated; f.<dimension>: a
// ticked value, repeated; off: the series not shown; hide: cells whose line is off
let S = null;
let lastHash = "";
const POS = ["repo", "branch", "s"];
function parseHash(hash) {
  const q = new URLSearchParams(hash.replace(/^#/, ""));
  const pos = Object.fromEntries(POS.map((k) => [k, q.get(k)]).filter(([, v]) => v));
  return settle({ pos, runs: [...new Set(q.getAll("run"))], f: parseFacetSel(q),
    off: new Set((q.get("off") || "").split(",").filter(Boolean)), hide: new Set(q.getAll("hide")) });
}
// the levels and the runs the picker settles on: a level the hash leaves out, or no run at all, takes its
// default here, so the state is settled before its hash is taken and render draws what the picker reads
function settle(st) {
  const m = pickerModel(st.pos, st.runs);
  st.pos = { repo: m.repo, branch: m.branch, s: m.s };
  st.runs = m.picked;
  return st;
}
function toHash(st) {
  const q = new URLSearchParams(POS.map((k) => [k, st.pos[k]]).filter(([, v]) => v));
  for (const id of st.runs) q.append("run", id);
  for (const [k, v] of facetSelParams(st.f)) q.append(k, v);
  if (st.off.size) q.set("off", [...st.off].join(","));
  for (const k of st.hide) q.append("hide", k);
  return "#" + q.toString();
}
function commit() {
  settle(S);
  const hsh = toHash(S);
  if (hsh !== location.hash) { lastHash = hsh; location.hash = hsh; }
  render();
}

// ---------- the picker ----------
// Repository, branch and scenario, each narrowing the next, then the runs of them, newest first, each with a
// checkbox. A level whose value is gone takes its first choice; the runs take the newest when none is left.
function pickerModel(pos, runs) {
  const all = runsOf(), uniq = (xs) => [...new Set(xs)];
  const count = (xs, v) => xs.filter((x) => x === v).length;
  const level = (vals, want, sort) => { const vs = uniq(vals); if (sort) vs.sort(sort); return [vs, vs.includes(want) ? want : vs[0]]; };
  const [repos, repo] = level(all.map((e) => e.build.repo), pos.repo);
  const inRepo = all.filter((e) => e.build.repo === repo);
  const [branches, branch] = level(inRepo.map((e) => e.build.ref), pos.branch);
  const inBranch = inRepo.filter((e) => e.build.ref === branch);
  const [scenarios, s] = level(inBranch.flatMap((e) => e.families), pos.s, (a, b) => a.localeCompare(b));
  const of = inBranch.filter((e) => e.families.includes(s)).sort(newest);
  const on = of.filter((e) => runs.includes(e.id));
  const picked = on.length ? on.map((e) => e.id) : of.slice(0, 1).map((e) => e.id);
  const opts = (vs, by) => vs.map((v) => ({ value: v, label: v, hint: `${by(v)} ${by(v) === 1 ? "run" : "runs"}` }));
  return { repo, branch, s, picked, runs: of.map((e) => ({ id: e.id, label: runShort(e), checked: picked.includes(e.id) })),
    repos: opts(repos, (v) => count(all.map((e) => e.build.repo), v)),
    branches: opts(branches, (v) => count(inRepo.map((e) => e.build.ref), v)),
    scenarios: opts(scenarios, (v) => inBranch.filter((e) => e.families.includes(v)).length) };
}
// check a run to draw its matching cells, uncheck it to take them off; the last one checked stays
function setRun(id, on) {
  const m = pickerModel(S.pos, S.runs);
  const next = on ? [...m.picked, id] : m.picked.filter((x) => x !== id);
  S.runs = next.length ? next : m.picked;
  commit();
}
let levels = null, runsOpen = false;
function renderPicker(m) {
  levels.repo.set(m.repos, m.repo);
  levels.branch.set(m.branches, m.branch);
  levels.s.set(m.scenarios, m.s);
  const n = m.runs.filter((r) => r.checked).length;
  const d = h("details", { class: "runs-pick" }, h("summary", {}, `${n} of ${m.runs.length} checked`),
    h("fieldset", {}, h("legend", { class: "sr" }, `Runs of ${m.s}, newest first`),
      m.runs.map((r) => h("label", { title: r.id }, h("input", { type: "checkbox", checked: r.checked, onchange: (e) => setRun(r.id, e.target.checked) }),
        h("span", {}, r.label)))));
  d.open = runsOpen;
  d.addEventListener("toggle", () => { runsOpen = d.open; });
  d.addEventListener("keydown", (e) => { if (e.key === "Escape" && d.open) { d.open = false; d.querySelector("summary").focus(); } });
  document.getElementById("pick-runs").replaceChildren(h("span", { class: "control-label" }, "Run"), d);
}

// ---------- the facets ----------
// a fieldset per dimension, a checkbox per value with the cells it has
function renderFacets(facets, sel) {
  const box = document.getElementById("facets");
  if (!facets.length) return box.replaceChildren();
  const tick = (f, v, on) => {
    const vs = new Set(sel[f.key] || []);
    on ? vs.add(v) : vs.delete(v);
    S.f = { ...S.f, [f.key]: [...vs] };
    if (!vs.size) delete S.f[f.key];
    commit();
  };
  box.replaceChildren(...facets.map((f) => h("fieldset", { class: "facet" }, h("legend", {}, f.label),
    f.values.map((v) => h("label", { title: `${f.path} · ${v.n} ${v.n === 1 ? "cell" : "cells"}` },
      h("input", { type: "checkbox", checked: (sel[f.key] || []).includes(v.value), onchange: (e) => tick(f, v.value, e.target.checked) }),
      h("span", {}, v.value))))));
}

// ---------- the cells ----------
// every cell of the scenario on the branch in view, with the run it was measured in
async function scenarioCells(m) {
  const of = runsOf(m.s).filter((e) => e.build.repo === m.repo && e.build.ref === m.branch);
  const docs = await Promise.all(of.map((e) => getRun(e.id)));
  return docs.flatMap((doc) => doc.cells.filter((c) => c.family === m.s).map((cell) => ({ run: doc.run, doc, cell })));
}
// the matching cells as the shared view's cells: a colour, and the name its line takes
function linesOf(items, facets, byId, shared, picked, sel) {
  const names = new Map();
  for (const g of shared) for (const i of g) names.set(i, true);
  const out = [];
  items.forEach((it, i) => {
    if (!picked.includes(it.run.id) || !facetHit(facets, sel, i)) return;
    const label = byId ? it.cell.id : facetLabelOf(facets, i) + (names.has(i) ? ` · ${it.cell.id}` : "");
    // in the order the dimensions list their values, so the lines read in the order the sidebar does
    const at = facets.map((f) => f.values.findIndex((v) => v.value === f.at[i]));
    out.push({ key: cellKey(it.run.id, it.cell.id), label, at, cell: it.cell, doc: it.doc, run: it.run });
  });
  out.sort((a, b) => a.at.reduce((d, v, i) => d || v - b.at[i], 0) || a.key.localeCompare(b.key));
  return out.map((c, i) => ({ ...c, color: LINE_COLORS[i % LINE_COLORS.length] }));
}
// a chip per line: the checkbox takes its line off, and the cell id opens its run in Single run
function chips(cs) {
  return cs.map((c) => cellChip(c, !S.hide.has(c.key), () => { S.hide.has(c.key) ? S.hide.delete(c.key) : S.hide.add(c.key); commit(); },
    [h("span", {}, c.label), h("a", { href: `index.html#${new URLSearchParams({ s: c.cell.family, run: c.run.id })}`, target: "_self", class: "sub mono" }, ` ${c.cell.id}`)]));
}

async function render() {
  const out = document.getElementById("out"), want = toHash(S);
  const m = pickerModel(S.pos, S.runs);
  out.setAttribute("aria-busy", "true");
  renderPicker(m);
  let items;
  try {
    items = await scenarioCells(m);
  } catch (e) {
    out.removeAttribute("aria-busy");
    out.replaceChildren(loadError(e, render));
    return;
  }
  if (toHash(S) !== want) return; // a newer state is rendering
  out.removeAttribute("aria-busy");
  const { facets, byId, shared } = deriveFacets(items);
  const sel = cleanFacetSel(S.f, facets);
  renderFacets(facets, sel);
  const all = linesOf(items, facets, byId, shared, m.picked, sel);
  const drawn = all.slice(0, FACET_MAX_LINES);
  document.getElementById("chips").replaceChildren(...chips(drawn));
  const shown = drawn.filter((c) => !S.hide.has(c.key));
  const ids = seriesIds(drawn.map((c) => c.cell));
  document.getElementById("metrics").replaceChildren(...seriesPicks(ids, S.off, (off) => { S.off = off; commit(); }));
  const count = `${all.length} of ${items.filter((it) => m.picked.includes(it.run.id)).length} cells in the runs checked match`;
  const notes = [h("p", { class: "note" }, all.length > drawn.length
    ? `${count}; the first ${FACET_MAX_LINES} are drawn. Tick more values to narrow it.` : count)];
  if (byId) notes.push(h("p", { class: "note" }, "The cells of this scenario carry no config that tells them apart, so each cell is its own line, named by its cell id."));
  else if (shared.length) notes.push(h("p", { class: "note" }, `${shared.reduce((n, g) => n + g.length, 0)} cells share their values on every dimension; those lines carry their cell id too.`));
  if (!all.length) return out.replaceChildren(...notes, h("p", {}, "No cell of the runs checked matches. Untick a value, or check another run."));
  out.replaceChildren(...notes, h("p", { class: "note" }, LINES_NOTE), ...[cellCards(shown), cellTimeCharts(shown, ids, S.off)].filter(Boolean));
}

function wire() {
  // a pick at one level keeps the levels above it; the runs and the ticked values are of the old scenario, so they go
  const box = document.getElementById("pick-scenario"), at = (i) => (v) => {
    S.pos = { ...Object.fromEntries(POS.slice(0, i).map((k) => [k, S.pos[k]])), [POS[i]]: v };
    S.runs = []; S.f = {}; S.hide = new Set();
    commit();
  };
  levels = { repo: combobox("Repository", at(0)), branch: combobox("Branch", at(1)), s: combobox("Scenario", at(2)) };
  levels.s.el.classList.add("combo-scenario");
  box.prepend(levels.repo.el, levels.branch.el, levels.s.el);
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
