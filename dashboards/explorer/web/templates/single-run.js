/* Template: Single run. One run file (one build on one setup), shown as absolute numbers (TEMPLATES.md). */
"use strict";

// ---------- state <-> URL ----------
let S = null;
let lastHash = "";
let notes = []; // what the link named that the published data no longer has

// The hash names the picker's levels in order (repo, s, branch, run). The run decides; without one, the page opens
// the newest run that matches the levels named, each level that matches nothing left out (a run not in the named
// scenario names its repo and branch). Links that name only s and run, in any order, open as before. A run id no longer published
// opens its republished run (resolveRun) and says so.
function parseHash(hash) {
  const q = new URLSearchParams(hash.replace(/^#/, ""));
  const fs = families();
  notes = [];
  const res = resolveRun(q.get("run"));
  if (res.note) notes.push(res.note + (res.id ? "" : " Showing the newest run instead."));
  const given = res.id && entry(res.id);
  const want = { repo: q.get("repo"), scenario: fs.includes(q.get("s")) ? q.get("s") : null, branch: q.get("branch") };
  let s, r;
  if (given && (!want.scenario || given.families.includes(want.scenario))) [s, r] = [want.scenario || given.families[0], given.id];
  else {
    if (given) Object.assign(want, { repo: want.repo || given.build.repo, branch: want.branch || given.build.ref });
    if (!want.repo && !want.scenario) want.scenario = fs[0];
    let xs = runItems();
    for (const [k] of LEVELS) { const keep = xs.filter((x) => x[k] === want[k]); if (keep.length) xs = keep; }
    ({ s, r } = JSON.parse(xs[0].value));
  }
  // a link to a run joined into another opens its cell there
  const cell = /^[0-9a-f]{8}$/.test(q.get("cell") || "") ? q.get("cell") : res.cell ? fnv(res.cell) : "";
  return { s, r, m: parseTab(q), cell };
}
function toHash(st) {
  const e = entry(st.r);
  const q = new URLSearchParams(e ? { repo: e.build.repo, s: st.s, branch: e.build.ref, run: st.r } : { s: st.s });
  q.set("m", st.m || "tps");
  if (st.cell) q.set("cell", st.cell);
  return "#" + q.toString();
}
function commit() {
  const hsh = toHash(S);
  if (hsh !== location.hash) { lastHash = hsh; location.hash = hsh; }
  render();
}

// ---------- the run ----------
function runOf(doc) {
  const cs = doc.cells.filter((c) => c.family === S.s);
  const varying = ROW_DIMS.filter(([, , get]) => new Set(cs.map(get)).size > 1);
  const rowOf = (c) => [c.command, ...varying.map(([, name, get]) => `${name} ${get(c)}`)].join(" · ");
  // two cells on one row, shape and mix (cells that differ only in a parameter the format does not name) keep
  // their own ids as rows
  const seen = new Map();
  for (const c of cs) { const k = [rowOf(c), shapeKey(c), c.mix].join("\u0001"); seen.set(k, (seen.get(k) || 0) + 1); }
  const cells = new Map();
  for (const c of cs) {
    const row = seen.get([rowOf(c), shapeKey(c), c.mix].join("\u0001")) > 1 ? c.id : rowOf(c);
    cells.set(c.id, { key: c.id, hash: fnv(c.id), row, shape: shapeKey(c), mix: c.mix, cell: c, by: cellView(c) });
  }
  const metrics = METRIC_ORDER.filter((m) => cs.some((c) => c.metrics[m]));
  const shown = metrics.includes("server_ops") ? metrics.filter((m) => m !== "ops") : metrics;
  return { doc, run: doc.run, cells, metrics, shown, varying, m: tabMetric(S.m, [doc]) };
}

// ---------- render ----------
// repository, scenario, branch and run, each a type-to-filter list (runPicker): every run once per scenario it
// holds, newest first
let picker = null;
function runItems() {
  if (runItems.n !== DATA.runs.length) {
    runItems.n = DATA.runs.length;
    runItems.v = runsOf().flatMap((e) => e.families.map((f) => ({ repo: e.build.repo, scenario: f, branch: e.build.ref,
      value: JSON.stringify({ s: f, r: e.id }), label: runShort(e), hint: e.id, search: `${e.build.sha} ${e.data_set}` })));
  }
  return runItems.v;
}
function renderSelectors() {
  picker.set(runItems(), JSON.stringify({ s: S.s, r: S.r }));
}

function runHeader(run) {
  const r = run.run, b = r.build;
  return [
    h("p", { class: "ids", "data-ui": "Run Identity" }, `${S.s} · `, h("a", { href: `https://github.com/${b.repo}/tree/${b.ref}` }, `${b.repo} ${b.ref}`),
      ` · commit `, h("a", { href: `https://github.com/${b.repo}/commit/${b.sha}`, class: "mono" }, b.sha.slice(0, 9)),
      b.time ? ` (${b.time.slice(0, 10)})` : "",
      r.started ? ` · run ${r.started.slice(0, 10)}` : "",
      ` · valkey-perf-benchmark `, h("span", { class: "mono" }, (r.harness.sha || "").slice(0, 7))),
    fingerprintLine(fingerprint(r)),
    h("p", { class: "note", "data-ui": "Compare This Run Link" }, h("a", { href: `compare.html#${new URLSearchParams({ a: r.id })}`, target: "_self" }, "Compare this run with another")),
  ];
}

function sectionTables(run, sec) {
  const cs = [...run.cells.values()].filter((c) => sec.test(c.mix));
  if (!cs.length) return null;
  const rows = [...new Set(cs.map((c) => c.row))].sort((a, b) => a.localeCompare(b));
  const shapes = [...new Set(cs.map((c) => c.shape))].sort(shapeOrder);
  const cols = shapes.flatMap((s) => [...new Set(cs.filter((c) => c.shape === s).map((c) => c.mix))].sort(mixOrder).map((m) => [s, m]));
  const at = new Map(cs.map((c) => [`${c.row}\u0001${c.shape}\u0001${c.mix}`, c]));
  const gstart = (i) => i > 0 && cols[i][0] !== cols[i - 1][0] ? "gstart" : null;
  const multiMix = sec.head != null;
  return h("section", { class: "block", id: `tab-${sec.id}`, "data-ui": "Exact Values Section", "data-ui-of": sec.id },
    h("h3", {}, sec.title),
    run.shown.filter((m) => cs.some((c) => c.by[m])).map((m) => {
      const md = DATA.metrics[m];
      return h("div", { class: "metric" },
        h("h4", {}, mlabel(m)),
        h("div", { class: "scroll" }, h("table", { class: "grid", "data-ui": "Exact Values Table", "data-ui-of": m },
          h("thead", {},
            h("tr", { class: "shape" }, h("th", { scope: "col", rowspan: multiMix ? 2 : 1 }, "Command"),
              shapes.map((s) => h("th", { scope: "colgroup", class: multiMix ? null : "single", colspan: cols.filter(([x]) => x === s).length }, shapeLabel(s)))),
            multiMix && h("tr", { class: "mix" }, cols.map(([, mx], i) => h("th", { scope: "col", class: gstart(i), title: `${sec.head}: ${mx}` }, MIX_LABEL[mx] || mx)))),
          h("tbody", {}, rows.map((row) => h("tr", {},
            h("th", { scope: "row" }, row),
            cols.map(([s, mx], i) => {
              const c = at.get(`${row}\u0001${s}\u0001${mx}`);
              const r = c && c.by[m];
              const cls = ["num", gstart(i)].filter(Boolean).join(" ");
              if (!r) return h("td", { class: cls }, "");
              const tip = r.value == null ? `missing: ${r.missing}`
                : `${exact(r.value, md.unit)}, median of ${r.n} reps` + (r.spread && r.spread.cv != null ? `, CV ${(r.spread.cv * 100).toFixed(1)}%` : "") +
                  (sessionText(r) ? `\n${sessionText(r)}` : "");
              return h("td", { class: cls }, h("button", { type: "button", class: r.value == null ? "cellbtn miss" : "cellbtn", title: tip,
                "data-ui": "Cell Value Button", "data-ui-of": c.key, onclick: () => openCell(c) }, exactNum(r.value, md.unit)));
            })))))),
        null);
    }));
}

function panel(rows, metric, title) {
  const md = DATA.metrics[metric];
  const sense = md.better === "higher" ? 1 : -1;
  const vals = rows.filter((r) => r.rec && r.rec.value > 0);
  if (!vals.length) return null;
  // reference: the first column of the smallest shape (listpack 16 for sets), else the leftmost measured column
  const ref = vals.find((r) => r.shape === rows[0].shape) || vals[0];
  const R0 = ref.rec.value;
  // log y domain over the panel's values, at least ×1.25 tall, padded so bar ends clear the frame
  const ends = vals.flatMap((r) => [r.rec.value, ...(r.rec.spread ? [r.rec.spread.min, r.rec.spread.max] : [])]).filter((v) => v > 0);
  let lo = Math.min(...ends), hi = Math.max(...ends);
  if (hi / lo < 1.25) { const f = Math.sqrt(1.25 / (hi / lo)); lo /= f; hi *= f; }
  const pad = (Math.log2(hi) - Math.log2(lo)) * 0.08;
  const L2 = Math.log2(lo) - pad, H2 = Math.log2(hi) + pad;
  const grouped = rows.some((r) => r.sub);
  const n = rows.length, W = 440, L = 52, R = 6, TOP = 8, PH = 150;
  const step = (W - L - R) / n;
  const xlab = grouped ? 54 : 18, glab = grouped ? 16 : 0;
  const yb = TOP + PH, H = yb + xlab + glab + 4;
  const Y = (v) => TOP + PH * (1 - (Math.log2(v) - L2) / (H2 - L2));
  const X = (i) => L + step * (i + 0.5);
  const kids = [];
  // y ticks: the reference value, then absolute values at ratio steps from it, 16 px apart at least
  const ticks = [[R0, true]];
  for (const side of [1, -1]) {
    let last = Y(R0);
    for (const r of RATIOS) {
      const v = R0 * r ** side;
      if (Math.log2(v) < L2 || Math.log2(v) > H2) break;
      if (Math.abs(Y(v) - last) < 16) continue;
      last = Y(v);
      ticks.push([v, false]);
    }
  }
  for (const [v, isRef] of ticks) {
    kids.push(svg("line", { class: isRef ? "refline" : "grid", x1: L, x2: W - R, y1: Y(v), y2: Y(v) }));
    kids.push(svg("text", { class: isRef ? "tick ref" : "tick", x: L - 5, y: Y(v) + 3.5, "text-anchor": "end" }, fmtv(v, md.unit)));
  }
  kids.push(svg("line", { class: "axis", x1: L, x2: W - R, y1: yb, y2: yb }));
  // x: shape groups, with the mixes inside each group in the TTL and expired sections
  const groups = [];
  rows.forEach((r, i) => { const g = groups[groups.length - 1]; if (!g || g.name !== r.group) groups.push({ name: r.group, a: i, b: i }); else g.b = i; });
  groups.forEach((g, gi) => {
    if (gi) kids.push(svg("line", { class: "sep", x1: L + step * g.a, x2: L + step * g.a, y1: TOP, y2: yb + (grouped ? xlab : 0) }));
    const xc = L + step * (g.a + g.b + 1) / 2;
    if (grouped) kids.push(svg("text", { class: "glab", x: xc, y: yb + xlab + 12, "text-anchor": "middle" }, g.name));
  });
  const bw = Math.min(26, step * 0.62), narrow = step < 34;
  rows.forEach((r, i) => {
    const g = svg("g", { class: "col" });
    const x = X(i);
    g.append(grouped
      ? svg("text", { class: "lab", transform: `translate(${x + 3} ${yb + 8}) rotate(-60)`, "text-anchor": "end" }, r.sub)
      : svg("text", { class: "lab", x, y: yb + 13, "text-anchor": "middle" }, r.group));
    const v = r.rec && r.rec.value;
    if (!(v > 0)) {
      g.append(svg("text", { class: "gap", transform: `translate(${x + 3} ${Y(R0) - 4}) rotate(-90)` }, r.rec ? "missing" : "not measured"));
    } else if (r === ref) {
      g.append(svg("rect", { class: "bar centre", x: x - bw / 2, y: Y(R0) - 2, width: bw, height: 4 }));
    } else {
      const y = Y(v), y0 = Y(R0);
      const cls = sense * Math.log2(v / R0) > 0 ? "bar better" : "bar worse";
      g.append(svg("rect", { class: cls, x: x - bw / 2, y: Math.min(y, y0), width: bw, height: Math.max(1, Math.abs(y - y0)) }));
    }
    // the session's spread on the bar: a min-max whisker, a +/-1 std dev band, and each rep as a dot on hover
    const spr = v > 0 && r.rec.spread;
    if (spr) {
      const bottom = 2 ** L2, c = Math.max(2, bw * 0.22);
      if (spr.sd) {
        const top = Y(spr.mean + spr.sd), bot = Y(Math.max(bottom, spr.mean - spr.sd));
        g.append(svg("rect", { class: "sdband", x: x - bw * 0.3, y: top, width: bw * 0.6, height: Math.max(1, bot - top) }));
      }
      if (spr.max > spr.min) {
        const y1 = Y(spr.max), y2 = Y(Math.max(bottom, spr.min));
        g.append(svg("path", { class: "whisker", d: `M${x},${y1}V${y2}M${x - c},${y1}H${x + c}M${x - c},${y2}H${x + c}` }));
      }
      g.append(svg("g", { class: "reps" }, r.rec.reps.filter((p) => ok(p) && p.v > 0).map((p, k) =>
        svg("circle", { class: "rep", cx: x + ((k % 5) - 2) * Math.min(3, bw / 10), cy: Y(p.v), r: 2 }))));
    }
    if (v > 0) {
      const y = Y(v);
      // labels clear the whisker; a label hanging below a short downward column would run into the x axis: put it
      // above the column instead
      const yTop = spr ? Math.min(y, Y(spr.max)) : y, yBot = spr ? Math.max(y, Y(Math.max(2 ** L2, spr.min))) : y;
      let up = v >= R0, ty = up ? yTop - 4 : yBot + 4;
      if (!up && narrow && ty + fmtv(v, md.unit).length * 5.6 > yb - 2) { up = true; ty = Math.min(yTop, Y(R0)) - 4; }
      g.append(narrow
        ? svg("text", { class: "val", transform: `translate(${x + 3} ${ty}) rotate(-90)`, "text-anchor": up ? "start" : "end" }, fmtv(v, md.unit))
        : svg("text", { class: "val", x, y: up ? ty : ty + 9, "text-anchor": "middle" }, fmtv(v, md.unit)));
    }
    const sp = r.rec && r.rec.spread;
    const tip = `${title} · ${r.label}\n` + (v > 0
      ? `${exact(v, md.unit)}, median of ${r.rec.n} reps` +
        (sp ? `\nrange ${exact(sp.min, md.unit)} to ${exact(sp.max, md.unit)}${sp.cv != null ? `, CV ${(sp.cv * 100).toFixed(1)}%` : ""}` : "") +
        (sp && sp.sd ? `\n\u00b11 std dev ${exact(sp.mean - sp.sd, md.unit)} to ${exact(sp.mean + sp.sd, md.unit)}` : "") +
        (sessionText(r.rec) ? `\n${sessionText(r.rec)}` : "") + (sp && sp.cv != null ? `\n${CV_TEXT}` : "")
      : r.rec ? `missing: ${r.rec.missing}` : "not measured");
    const hit = svg("rect", { class: "hit", x: L + step * i, y: TOP, width: step, height: PH + xlab, tabindex: r.cell ? 0 : null,
      role: r.cell ? "button" : null, "data-cell": r.cell ? r.cell.hash : null, "aria-label": tip.replace(/\n/g, "; ") }, svg("title", {}, tip));
    if (r.cell) {
      hit.addEventListener("click", () => openCell(r.cell));
      hit.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openCell(r.cell); } });
    }
    g.append(hit);
    kids.push(g);
  });
  return h("figure", { class: "panel", "data-ui": "Bar Panel", "data-ui-of": title },
    h("figcaption", {}, title),
    svg("svg", { class: "bars", viewBox: `0 0 ${W} ${H}`, width: "100%", role: "group", "aria-label": `${title}: ${mlabel(metric)}` }, kids));
}
// opening a cell keeps where the run view was, so Back returns there
let backTo = null;
function openCell(cell) { backTo = { y: window.scrollY, cell: cell.hash }; S.cell = cell.hash; commit(); window.scrollTo(0, 0); }

function sectionPanels(run, sec, m) {
  // TPS is the server-side rate; a command none of whose cells has it shows the client rate
  const all = [...run.cells.values()].filter((c) => sec.test(c.mix));
  const rowMetric = new Map([...new Set(all.map((c) => c.row))].map((row) => [row,
    m === "server_ops" && !all.some((c) => c.row === row && c.by.server_ops) ? "ops" : m]));
  const cs = all.filter((c) => c.by[rowMetric.get(c.row)]);
  if (!cs.length) return null;
  const names = [...new Set(cs.map((c) => c.row))].sort(panelOrder);
  const shapes = [...new Set(cs.map((c) => c.shape))].sort(panelShapeOrder);
  const figs = names.map((name) => {
    const mm = rowMetric.get(name);
    const mine = cs.filter((c) => c.row === name);
    const rows = [];
    for (const s of shapes) {
      const ms = mine.filter((c) => c.shape === s).sort((a, b) => mixOrder(a.mix, b.mix));
      ms.forEach((c, j) => rows.push({ label: sec.head ? `${shapeShort(s)} · ${mixShort(c.mix)}` : shapeShort(s),
        shape: s, group: shapeShort(s), sub: sec.head ? mixShort(c.mix) : null,
        rec: c.by[mm], cell: c, gstart: j === 0 && ms.length > 1 }));
    }
    return panel(rows, mm, panelName(name) + (mm !== m ? " (client ops/s)" : ""));
  }).filter(Boolean);
  if (!figs.length) return null;
  const w = words(m);
  return h("section", { class: "block", id: `sec-${sec.id}`, "data-ui": "Metric Section", "data-ui-of": sec.id },
    sec.title && h("h2", {}, sec.title),
    h("p", { class: "legend", "data-ui": "Panel Legend" },
      h("span", { class: "sw better" }), w.better,
      h("span", { class: "sw worse" }), w.worse,
      h("span", { class: "sw centre" }), shapeShort(shapes[0]),
      h("span", { class: "sw whisker" }), "min to max",
      h("span", { class: "sw sdband" }), "\u00b11 std dev",
      h("span", { class: "sw repdot" }), "reps (hover)",
      h("span", { class: "legend-note" }, CV_TEXT)),
    h("div", { class: "panels" }, figs));
}

function renderRun(run) {
  if (!run.cells.size) return [h("p", { "data-ui": "Empty Note" }, "No cells of this scenario in the run.")];
  const cell = S.cell && [...run.cells.values()].find((c) => c.hash === S.cell);
  if (S.cell) return renderCell(run, cell);
  const appendix = h("details", { class: "appendix", id: "exact", "data-ui": "Exact Values Fold" }, h("summary", {}, "Exact values (tables)"));
  appendix.addEventListener("toggle", () => {
    if (appendix.open && appendix.childElementCount === 1) appendix.append(...sectionsOf(S.s).map((sec) => sectionTables(run, sec)).filter(Boolean));
  });
  // the top: the run's title and the metric tabs; the run's identity and fingerprint close the page
  const top = h("section", { class: "block", id: "run", "data-ui": "Single Run View" },
    h("h2", { class: "run-title", "data-ui": "Run Title" }, `${S.s} · ${runLabel(entry(S.r))}`),
    noticeBlock(notes), tabBar(S.m, (tab) => { S.m = tab; S.cell = ""; commit(); }));
  const fp = h("section", { class: "block", id: "fingerprint", "data-ui": "Fingerprint Section" }, h("h2", {}, "Fingerprint"), runHeader(run));
  if (![...run.cells.values()].some((c) => c.by[run.m])) return [top, h("p", { class: "note", "data-ui": "Empty Note" }, "no data"), appendix, fp];
  return [top, ...sectionsOf(S.s).map((sec) => sectionPanels(run, sec, run.m)), appendix, fp];
}

// ---------- cell detail ----------
// Every metric a cell measured, as rows of the cell view: the page's metrics first, then the rest in groups by name,
// each in the order metrics.json defines them, and what no group takes last.
const METRIC_GROUPS = [["Phase times", /^phase_/], ["Values in memory", /^mem_values_pct/], ["INFO memory", /^mem_(load|run)_/]];
function cellMetricGroups(run, cell) {
  const fixed = run.metrics.filter((m) => cell.by[m]);
  const rest = Object.keys(DATA.metrics).filter((m) => cell.by[m] && !fixed.includes(m));
  const groups = METRIC_GROUPS.map(([name, re]) => [name, rest.filter((m) => re.test(m))]);
  const grouped = new Set(groups.flatMap(([, ms]) => ms));
  return [[null, fixed], ...groups, ["Other", rest.filter((m) => !grouped.has(m))]].filter(([, ms]) => ms.length);
}

function renderCell(run, cell) {
  const back = h("button", { type: "button", class: "back", "data-ui": "Back Button", onclick: () => { S.cell = ""; commit(); } }, "\u2190 Back to the run");
  if (!cell) return [back, h("p", { "data-ui": "Empty Note" }, "This cell is not in the selected run.")];
  const ms = run.metrics.filter((m) => cell.by[m]);
  const r = run.run, c = cell.cell, fp = r.fingerprint;
  const sec = sectionsOf(S.s).find((s) => s.test(cell.mix));
  return [h("section", { class: "block", id: "cell", "data-ui": "Cell View" },
    back,
    h("h2", { style: "margin-top: 12px", tabindex: "-1", class: "cell-title", "data-ui": "Cell Title" }, [cell.row, shapeLabel(cell.shape), sec.head ? `${sec.head}: ${MIX_LABEL[cell.mix] || cell.mix}` : sec.title].filter(Boolean).join(" · ")),
    h("dl", { class: "kv", "data-ui": "Cell Facts" }, [
      ["Scenario", S.s], ["Run", r.id], ["Branch", `${r.build.repo} ${r.build.ref}`], ["Commit", r.build.sha],
      ["Mix id", c.mix], ["Pipeline", c.pipeline], ["Clients", c.clients], ["io-threads", cellSetup(r, c).io_threads ?? "not recorded"],
      ["Server", fp.server.instance_type || "not recorded"], ["Client host", fp.client.instance_type || "not recorded"],
      ["Cell id", c.id], ["Command sent", c.command_line || "not recorded"],
      ["Harness", `${r.harness.repo} ${r.harness.sha || "not recorded"}`], ["Data set", r.data_set],
    ].map(([k, v]) => [h("dt", {}, k), h("dd", {}, String(v))])),
    h("h3", {}, "Values"),
    sessionText(cell.by[run.m]) ? h("p", { class: "note" }, `Each value is ${sessionText(cell.by[run.m])}; every session is below.`) : null,
    h("div", { class: "scroll" }, h("table", { "data-ui": "Cell Values Table" },
      h("thead", {}, h("tr", {}, ["Metric", "Median", "Valid reps", "Min", "Max", "CV"].map((x, i) => h("th", { scope: "col", class: i ? "num" : "",
        title: x === "CV" ? CV_TEXT : null }, x)))),
      cellMetricGroups(run, cell).map(([name, gms]) => h("tbody", {},
        name ? h("tr", { class: "group" }, h("th", { scope: "colgroup", colspan: 6 }, name)) : null,
        gms.map((m) => {
          const v = cell.by[m], u = DATA.metrics[m].unit, sp = v.spread;
          return h("tr", {}, h("th", { scope: "row" }, mlabel(m)),
            h("td", { class: "num" }, v.value == null ? `missing: ${v.missing}` : exact(v.value, u)), h("td", { class: "num" }, v.n),
            h("td", { class: "num" }, sp ? exact(sp.min, u) : ""), h("td", { class: "num" }, sp ? exact(sp.max, u) : ""),
            h("td", { class: "num" }, sp && sp.cv != null ? `${(sp.cv * 100).toFixed(1)}%` : ""));
        }))))),
    h("p", { class: "note" }, CV_TEXT),
    sessionsTable(cell.by[run.m] || cell.by[ms[0]]),
    c.missing ? h("p", { class: "note" }, `Missing: ${c.missing}`) : null,
    strip(cell.by[run.m] || cell.by[run.shown[0]] || cell.by[ms[0]]),
    h("h3", { style: "margin-top: 20px" }, "Over time"),
    overTime(r, c),
    h("h3", { style: "margin-top: 20px" }, "Rerun"),
    reproBlock(r, c),
    repsTable(c.reps, ms),
    h("details", { "data-ui": "Cell As Stored" }, h("summary", {}, "Cell as stored"), h("pre", { class: "mono raw" }, JSON.stringify(c, null, 1))))];
}

// the cell's per-second series, each rep and their median, and the way to compare it with other cells
function overTime(r, c) {
  if (!hasSeries(c)) return h("p", { class: "note", "data-ui": "Empty Note" }, "This cell's reps carry no per-second series.");
  return [h("p", { class: "note", "data-ui": "Series Note" }, `Each rep thin, their median per second thick. ${SERIES_NOTE}`), cellCharts(c),
    h("p", { class: "note", "data-ui": "Over Time Link" }, h("a", { href: cellsHref([cellKey(r.id, c.id)]), target: "_self" }, "Compare this cell over time with other cells"))];
}

// a cell's sessions in one metric, the shown one marked, then all of them pooled, labelled as such
function sessionsTable(r) {
  if (!r || !r.pooled) return null;
  const u = DATA.metrics[r.metric].unit;
  const row = (name, n, st, cls) => h("tr", { class: cls }, h("th", { scope: "row" }, name), h("td", { class: "num" }, n),
    ["median", "min", "max"].map((k) => h("td", { class: "num" }, st ? exact(st[k], u) : "")),
    h("td", { class: "num" }, st && st.cv != null ? `${(st.cv * 100).toFixed(1)}%` : ""));
  return [h("h3", {}, `Sessions (${mlabel(r.metric)})`),
    h("div", { class: "scroll" }, h("table", { "data-ui": "Sessions Table" },
      h("thead", {}, h("tr", {}, ["Session", "Valid reps", "Median", "Min", "Max", "CV"].map((x, i) => h("th", { scope: "col", class: i ? "num" : "", title: x === "CV" ? CV_TEXT : null }, x)))),
      h("tbody", {}, r.sessions.map((s) => row(s.id === r.session ? `${s.id} (shown)` : s.id, s.n, s.stats, s.id === r.session ? "shown" : null)),
        row(`Pooled across ${r.pooled.sessions} sessions`, r.pooled.n, r.pooled.stats, "pooled"))))];
}

async function render() {
  const want = S.r, out = document.getElementById("out");
  renderSelectors();
  out.setAttribute("aria-busy", "true");
  let doc = null;
  try {
    // an open cell charts its reps' series, which are in the run's series file
    doc = want ? await (S.cell ? getSeries(want) : getRun(want)) : null;
  } catch (e) {
    if (S.r === want) { out.removeAttribute("aria-busy"); out.replaceChildren(...[noticeBlock(notes), loadError(e, render)].filter(Boolean)); }
    return;
  }
  if (S.r !== want) return; // a newer selection is rendering
  out.removeAttribute("aria-busy");
  const run = doc ? runOf(doc) : null;
  closeDrawer();
  out.replaceChildren(...(run ? renderRun(run) : [h("p", { "data-ui": "Empty Note" }, "No runs.")]).filter(Boolean));
  const t = S.cell && out.querySelector(".cell-title");
  if (t) t.focus({ preventScroll: true });
  if (!S.cell && backTo) {
    const b = backTo;
    backTo = null;
    window.scrollTo(0, b.y);
    const el = out.querySelector(`[data-cell="${b.cell}"]`);
    if (el) el.focus({ preventScroll: true });
  }
}

function wire() {
  picker = runPicker(document.getElementById("pick-run"), "", (v) => { const x = JSON.parse(v); S = { s: x.s, r: x.r, m: S.m, cell: "" }; commit(); });
  onHashChange(() => {
    if (location.hash === lastHash) return;
    lastHash = location.hash;
    S = parseHash(location.hash);
    return render();
  });
}

start(() => {
  S = parseHash(location.hash);
  lastHash = location.hash;
  const n = DATA.runs.reduce((a, r) => a + r.cells, 0);
  document.getElementById("meta").textContent = `${DATA.runs.length} runs · ${n.toLocaleString("en-US")} cells · ${families().length} scenarios`;
  wire();
  return render();
});
