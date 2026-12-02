/* Template: Cells over time. Any cells of any runs, each a line in one chart per per-second series (TEMPLATES.md). */
"use strict";

// ---------- state <-> URL ----------
// c: the cells, each <run id>/<cell id>, in the order they were added; repo, branch, s and cell: where the picker
// is; off: the series not shown; hide: cells whose line is off
let S = null;
let lastHash = "";
const POS = ["repo", "branch", "s", "cell"];
function parseHash(hash) {
  const q = new URLSearchParams(hash.replace(/^#/, ""));
  // a cell of a run joined into another is that cell of the run it joined
  const moved = (k) => { const [rid, cid] = splitKey(k), m = !entry(rid) && DATA.redirects[rid]; return m ? cellKey(m.run, cid) : k; };
  const cells = [...new Set(q.getAll("c").filter((k) => k.includes("/")).map(moved))];
  const pos = Object.fromEntries(POS.map((k) => [k, q.get(k)]).filter(([, v]) => v));
  return { cells, pos: Object.keys(pos).length ? pos : startPos(cells), off: new Set((q.get("off") || "").split(",").filter(Boolean)),
    hide: new Set(q.getAll("hide").filter((k) => cells.includes(k))) };
}
function toHash(st) {
  const q = new URLSearchParams(st.cells.map((k) => ["c", k]));
  for (const k of POS) if (st.pos[k]) q.set(k, st.pos[k]);
  if (st.off.size) q.set("off", [...st.off].join(","));
  for (const k of st.hide) q.append("hide", k);
  return "#" + q.toString();
}
function commit() {
  // the hash names every picker level, so a shared link opens the picker where it was
  const m = pickerModel(S.pos, S.cells);
  S.pos = Object.fromEntries(POS.map((k, i) => [k, [m.repo, m.branch, m.s, m.cell][i]]).filter(([, v]) => v));
  const hsh = toHash(S);
  if (hsh !== location.hash) { lastHash = hsh; location.hash = hsh; }
  render();
}
const splitKey = (k) => { const i = k.indexOf("/"); return [k.slice(0, i), k.slice(i + 1)]; };
// the scenario of a run that holds a cell id
const familyOf = (e, cid) => Object.keys(e.cell_ids || {}).find((f) => Object.values(e.cell_ids[f]).flat().includes(cid));
// a link from Single run or Compare names only cells: the picker starts on the first one
function startPos(keys) {
  for (const k of keys) {
    const [rid, cid] = splitKey(k), e = entry(rid), f = e && familyOf(e, cid);
    if (f) return { repo: e.build.repo, branch: e.build.ref, s: f, cell: cid };
  }
  return {};
}

// ---------- the picker ----------
// Repository, branch, scenario and cell, each narrowing the next, then every run of them that holds the cell,
// newest first, each checked when its cell is on the page. A level whose value is gone takes its first choice:
// repositories and branches newest run first, scenarios and cells by name.
function pickerModel(pos, keys) {
  const all = runsOf(), uniq = (xs) => [...new Set(xs)];
  const count = (xs, v) => xs.filter((x) => x === v).length;
  const level = (vals, want, sort) => { const vs = uniq(vals); if (sort) vs.sort(sort); return [vs, vs.includes(want) ? want : vs[0]]; };
  const [repos, repo] = level(all.map((e) => e.build.repo), pos.repo);
  const inRepo = all.filter((e) => e.build.repo === repo);
  const [branches, branch] = level(inRepo.map((e) => e.build.ref), pos.branch);
  const inBranch = inRepo.filter((e) => e.build.ref === branch);
  const [scenarios, s] = level(inBranch.flatMap((e) => e.families), pos.s, (a, b) => a.localeCompare(b));
  const idsOf = (e) => uniq(Object.values((e.cell_ids || {})[s] || {}).flat());
  const [cells, cell] = level(inBranch.flatMap(idsOf), pos.cell, (a, b) => a.localeCompare(b));
  const runs = inBranch.filter((e) => idsOf(e).includes(cell)).map((e) => {
    const key = cellKey(e.id, cell);
    return { id: e.id, key, label: runShort(e), started: e.started, checked: keys.includes(key) };
  });
  const opts = (vs, of) => vs.map((v) => ({ value: v, label: v, hint: `${of(v)} ${of(v) === 1 ? "run" : "runs"}` }));
  return { repo, branch, s, cell, runs,
    repos: opts(repos, (v) => count(all.map((e) => e.build.repo), v)),
    branches: opts(branches, (v) => count(inRepo.map((e) => e.build.ref), v)),
    scenarios: opts(scenarios, (v) => inBranch.filter((e) => e.families.includes(v)).length),
    cells: opts(cells, (v) => inBranch.filter((e) => idsOf(e).includes(v)).length) };
}
// check a run to add its line, uncheck it to take the line off
function setRun(key, on) {
  if (on && !S.cells.includes(key)) S.cells.push(key);
  if (!on) { S.cells = S.cells.filter((k) => k !== key); S.hide.delete(key); }
  commit();
}
let levels = null, runsOpen = false;
function renderPicker() {
  const m = pickerModel(S.pos, S.cells);
  levels.repo.set(m.repos, m.repo);
  levels.branch.set(m.branches, m.branch);
  levels.s.set(m.scenarios, m.s);
  levels.cell.set(m.cells, m.cell);
  const n = m.runs.filter((r) => r.checked).length;
  const d = h("details", { class: "runs-pick" }, h("summary", {}, `${n} of ${m.runs.length} checked`),
    h("fieldset", {}, h("legend", { class: "sr" }, `Runs that hold ${m.cell}, newest first`),
      m.runs.map((r) => h("label", { title: r.id }, h("input", { type: "checkbox", checked: r.checked, onchange: (e) => setRun(r.key, e.target.checked) }),
        h("span", {}, r.label)))));
  d.open = runsOpen;
  d.addEventListener("toggle", () => { runsOpen = d.open; });
  d.addEventListener("keydown", (e) => { if (e.key === "Escape" && d.open) { d.open = false; d.querySelector("summary").focus(); } });
  document.getElementById("pick-runs").replaceChildren(h("span", { class: "control-label" }, "Run"), d);
}

// ---------- the cells ----------
// each cell of the URL with its run, colour and label; a run no longer published or a cell not in it says so
async function cellsOf(keys) {
  return Promise.all(keys.map(async (key, i) => {
    const [rid, cid] = splitKey(key), e = entry(rid);
    // the label lines and cards use: the cell, its branch and commit
    const out = { key, color: LINE_COLORS[i % LINE_COLORS.length], label: e ? `${cid} · ${e.build.ref} ${e.build.sha.slice(0, 7)}` : cid, e };
    if (!e) return { ...out, missing: "run not published" };
    const doc = await getRun(rid);
    const cell = doc.cells.find((c) => c.id === cid);
    return cell ? { ...out, doc, cell } : { ...out, missing: "cell not in the run" };
  }));
}

function chips(cs) {
  return cs.map((c) => {
    const on = !S.hide.has(c.key);
    const box = h("input", { type: "checkbox", checked: on && !c.missing, disabled: !!c.missing,
      onchange: () => { on ? S.hide.add(c.key) : S.hide.delete(c.key); commit(); } });
    return h("span", { class: "chip", style: `border-left-color: ${c.color}` },
      h("label", {}, box, c.cell ? h("a", { href: `index.html#${new URLSearchParams({ s: c.cell.family, run: c.e.id })}`, target: "_self", class: "mono" }, c.cell.id) : h("span", { class: "mono" }, splitKey(c.key)[1]),
        h("span", { class: "sub" }, c.e ? ` ${c.cell ? c.cell.family + " · " : ""}${runLabel(c.e)}` : ` ${splitKey(c.key)[0]}`),
        c.missing ? h("span", { class: "sub" }, ` (${c.missing})`) : c.cell && !hasSeries(c.cell) ? h("span", { class: "sub" }, " (no per-second series)") : null),
      h("button", { type: "button", class: "remove", "aria-label": `Remove ${c.label}`,
        onclick: () => { S.cells = S.cells.filter((k) => k !== c.key); S.hide.delete(c.key); commit(); } }, "\u00d7"));
  });
}

// the sidebar: a checkbox per series the cells have, by group
function sidebar(ids) {
  const set = (on) => { S.off = new Set(on ? [] : ids); commit(); };
  const groups = [...new Set(SERIES_DEFS.filter((d) => ids.includes(d.id)).map((d) => d.group))];
  return [h("div", { class: "allnone" }, h("button", { type: "button", class: "copy", onclick: () => set(true) }, "All"),
    h("button", { type: "button", class: "copy", onclick: () => set(false) }, "None")),
  ...groups.map((g) => h("fieldset", {}, h("legend", {}, g), SERIES_DEFS.filter((d) => d.group === g && ids.includes(d.id)).map((d) =>
    h("label", {}, h("input", { type: "checkbox", checked: !S.off.has(d.id), onchange: (e) => { e.target.checked ? S.off.delete(d.id) : S.off.add(d.id); commit(); } }), d.name))))];
}

// the run's throughput over its measured part, per cell
function cards(cs) {
  const xs = cs.map((c) => [c, cellLine(c.cell, "ops")]).filter(([, l]) => l);
  if (!xs.length) return null;
  return h("div", { class: "cards" }, xs.map(([c, l]) => h("div", { class: "card", style: `border-top-color: ${c.color}` },
    h("div", { class: "big" }, seriesFmt(runMedian(l.med), "ops/s")), h("div", { class: "sub" }, `median ops/s over the run · ${c.label}`))));
}

function charts(cs, ids) {
  return h("div", { class: "panels" }, ids.filter((id) => !S.off.has(id)).map((id) => {
    const def = SERIES_DEFS.find((d) => d.id === id);
    const ls = cs.map((c) => [c, cellLine(c.cell, id)]).filter(([, l]) => l);
    return timeChart(def, ls.map(([c, l]) => ({ label: c.label, color: c.color, pts: l.med })),
      ls.flatMap(([c, l]) => l.phases.map(([name, x]) => ({ name, x, color: c.color }))));
  }));
}

async function render() {
  const out = document.getElementById("out"), want = toHash(S);
  out.setAttribute("aria-busy", "true");
  let cs;
  try {
    cs = await cellsOf(S.cells);
  } catch (e) {
    out.removeAttribute("aria-busy");
    out.replaceChildren(loadError(e, render));
    return;
  }
  if (toHash(S) !== want) return; // a newer state is rendering
  out.removeAttribute("aria-busy");
  document.getElementById("chips").replaceChildren(...chips(cs));
  const shown = cs.filter((c) => c.cell && !S.hide.has(c.key));
  const ids = seriesIds(cs.filter((c) => c.cell).map((c) => c.cell));
  document.getElementById("metrics").replaceChildren(...sidebar(ids));
  renderPicker();
  if (!cs.length) return out.replaceChildren(h("p", {}, "No cells yet. Pick a cell above and check its runs, or open one from a cell in Single run or Compare."));
  out.replaceChildren(...[h("p", { class: "note" }, `Each line is a cell's median over its reps per second. ${SERIES_NOTE}`),
    cards(shown), ids.length && shown.length ? charts(shown, ids) : h("p", { class: "note" }, "None of the cells shown has per-second series.")].filter(Boolean));
}

function wire() {
  // a pick at one level keeps the levels above it; the ones below take their first choice that is left
  const box = document.getElementById("pick-cell"), at = (i) => (v) => { S.pos = { ...Object.fromEntries(POS.slice(0, i).map((k) => [k, S.pos[k]])), [POS[i]]: v }; commit(); };
  levels = { repo: combobox("Repository", at(0)), branch: combobox("Branch", at(1)), s: combobox("Scenario", at(2)), cell: combobox("Cell", at(3)) };
  levels.s.el.classList.add("combo-scenario");
  box.prepend(levels.repo.el, levels.branch.el, levels.s.el, levels.cell.el);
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
