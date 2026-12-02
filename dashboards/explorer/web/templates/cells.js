/* Template: Cells over time. Any cells of any runs, each a line in one chart per per-second series (TEMPLATES.md). */
"use strict";

// ---------- state <-> URL ----------
// c: the cells, each <run id>/<cell id>, in the order they were added; off: the series not shown; hide: cells
// whose line is off
let S = null;
let lastHash = "";
function parseHash(hash) {
  const q = new URLSearchParams(hash.replace(/^#/, ""));
  const cells = [...new Set(q.getAll("c").filter((k) => k.includes("/")))];
  return { cells, off: new Set((q.get("off") || "").split(",").filter(Boolean)), hide: new Set(q.getAll("hide").filter((k) => cells.includes(k))) };
}
function toHash(st) {
  const q = new URLSearchParams(st.cells.map((k) => ["c", k]));
  if (st.off.size) q.set("off", [...st.off].join(","));
  for (const k of st.hide) q.append("hide", k);
  return "#" + q.toString();
}
function commit() {
  const hsh = toHash(S);
  if (hsh !== location.hash) { lastHash = hsh; location.hash = hsh; }
  render();
}
const splitKey = (k) => { const i = k.indexOf("/"); return [k.slice(0, i), k.slice(i + 1)]; };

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

// ---------- adding cells ----------
let picker = null;
let pick = null; // { s, r }: the run the add picker is on
function runItems() {
  if (runItems.n !== DATA.runs.length) {
    runItems.n = DATA.runs.length;
    runItems.v = runsOf().flatMap((e) => e.families.map((f) => ({ repo: e.build.repo, scenario: f, branch: e.build.ref,
      value: JSON.stringify({ s: f, r: e.id }), label: runShort(e), hint: e.id, search: `${e.build.sha} ${e.data_set}` })));
  }
  return runItems.v;
}
// the picker starts on the first cell's run, else on the newest run
async function renderAdd(cs) {
  const items = runItems(), first = cs.find((c) => c.cell);
  pick = pick || (first ? { s: first.cell.family, r: first.e.id } : JSON.parse(items[0].value));
  picker.set(items, JSON.stringify(pick));
  const sel = document.getElementById("sel-cell"), want = pick;
  const doc = await getRun(pick.r).catch(() => null);
  if (want !== pick) return;
  const left = doc ? doc.cells.filter((c) => c.family === pick.s && !S.cells.includes(cellKey(doc.run.id, c.id))) : [];
  sel.replaceChildren(...left.map((c) => h("option", { value: c.id }, `${c.id}${hasSeries(c) ? "" : " (no series)"}`)));
  document.getElementById("btn-add").disabled = !left.length;
}
// the same cell (its id, or the cell its base names) in other runs of the scenario, newest first
function sameCells(cs) {
  const have = new Set(cs.map((c) => c.key)), out = [];
  for (const c of cs.filter((x) => x.cell)) {
    const ids = new Set([c.cell.id, c.cell.base].filter(Boolean));
    for (const e of runsOf(c.cell.family)) {
      const ofRun = Object.values((e.cell_ids || {})[c.cell.family] || {}).flat();
      for (const id of ofRun.filter((x) => ids.has(x))) {
        const k = cellKey(e.id, id);
        if (!have.has(k)) { have.add(k); out.push([k, `${id} · ${runLabel(e)}`]); }
      }
    }
  }
  return out.slice(0, 12);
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
  const same = sameCells(cs);
  document.getElementById("same").replaceChildren(...(same.length ? [h("p", { class: "note" }, "The same cell in other runs:"),
    h("div", { class: "same" }, same.map(([k, label]) => h("button", { type: "button", class: "copy", onclick: () => { S.cells.push(k); commit(); } }, label)))] : []));
  if (!S.cells.length) document.getElementById("add").open = true;
  renderAdd(cs);
  if (!cs.length) return out.replaceChildren(h("p", {}, "No cells yet. Add one above, or open one from a cell in Single run or Compare."));
  out.replaceChildren(...[h("p", { class: "note" }, `Each line is a cell's median over its reps per second. ${SERIES_NOTE}`),
    cards(shown), ids.length && shown.length ? charts(shown, ids) : h("p", { class: "note" }, "None of the cells shown has per-second series.")].filter(Boolean));
}

function wire() {
  picker = runPicker(document.getElementById("pick-add"), "Add", (v) => { pick = JSON.parse(v); renderAdd([]); });
  document.getElementById("btn-add").addEventListener("click", () => {
    const id = document.getElementById("sel-cell").value;
    if (!id || !pick) return;
    S.cells.push(cellKey(pick.r, id));
    commit();
  });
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
