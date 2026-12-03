/* Per-second series of a cell's reps (SCHEMA.md, a rep's series): one chart per series over time, shared by
   Single run's cell view and Cells over time. Needs common.js. */
"use strict";

// Every series a rep may carry, in the order the pages show them, by section. The same ids in the same order are
// cells.py SERIES_IDS, which the run-file check validates against; SCHEMA.md names each one's source. A section
// appears only when a cell on the page has data for one of its series.
const SERIES_DEFS = [
  { id: "ops", group: "Throughput", name: "Throughput, as the server counts it", unit: "ops/s" },
  { id: "total_commands_s", group: "Throughput", name: "Commands processed", unit: "ops/s" },
  { id: "keyspace_hits_s", group: "Throughput", name: "Keyspace hits", unit: "ops/s" },
  { id: "keyspace_misses_s", group: "Throughput", name: "Keyspace misses", unit: "ops/s" },
  { id: "used_memory", group: "Memory", name: "used_memory", unit: "B" },
  { id: "used_memory_rss", group: "Memory", name: "RSS", unit: "B" },
  { id: "maxmemory", group: "Memory", name: "maxmemory", unit: "B" },
  { id: "mem_frag_ratio", group: "Memory", name: "Memory fragmentation", unit: "ratio" },
  { id: "values_in_memory_pct", group: "Tiering", name: "Values in memory", unit: "%" },
  { id: "storage_bytes", group: "Tiering", name: "External storage used", unit: "B" },
  { id: "spilled_s", group: "Tiering", name: "Items spilled to external storage", unit: "items/s" },
  { id: "fetched_s", group: "Tiering", name: "Items fetched from external storage", unit: "items/s" },
  { id: "spilling_items", group: "Tiering", name: "Items spilling now", unit: "items" },
  { id: "transient_promotions_s", group: "Promotion", name: "Transient promotions", unit: "items/s" },
  { id: "promotion_clients_served_s", group: "Promotion", name: "Clients a transient promotion served", unit: "clients/s" },
  { id: "permanent_promotions_s", group: "Promotion", name: "Permanent promotions", unit: "items/s" },
  { id: "host_cpu_user_pct", group: "CPU", name: "Host CPU user", unit: "%" },
  { id: "host_cpu_sys_pct", group: "CPU", name: "Host CPU system", unit: "%" },
  { id: "valkey_cpu_user_pct", group: "CPU", name: "Server main thread CPU user", unit: "%" },
  { id: "valkey_cpu_sys_pct", group: "CPU", name: "Server main thread CPU system", unit: "%" },
  { id: "valkey_cpu_total_pct", group: "CPU", name: "Server main thread CPU", unit: "%" },
  { id: "asio_cpu_pct", group: "CPU", name: "Storage IO thread CPU", unit: "%" },
  { id: "disk_read_iops", group: "Disk", name: "Read IOPS", unit: "IO/s" },
  { id: "disk_write_iops", group: "Disk", name: "Write IOPS", unit: "IO/s" },
  { id: "disk_read_mb", group: "Disk", name: "Read throughput", unit: "MiB/s" },
  { id: "disk_write_mb", group: "Disk", name: "Write throughput", unit: "MiB/s" },
  { id: "disk_read_merges_s", group: "Disk", name: "Read merges", unit: "/s" },
  { id: "disk_write_merges_s", group: "Disk", name: "Write merges", unit: "/s" },
  { id: "disk_r_await_ms", group: "Disk", name: "Read await", unit: "ms" },
  { id: "disk_w_await_ms", group: "Disk", name: "Write await", unit: "ms" },
  { id: "disk_aqu_sz", group: "Disk", name: "Queue length", unit: "requests" },
  { id: "disk_util_pct", group: "Disk", name: "Utilization", unit: "%" },
  { id: "disk_in_flight", group: "Disk", name: "Requests in flight", unit: "requests" },
  { id: "disk_req_sz_kb", group: "Disk", name: "Request size", unit: "KiB" },
  { id: "disk_hit_pct", group: "Disk", name: "Key hits external storage served", unit: "%" },
  { id: "throttled_s", group: "Throttle", name: "Commands throttled", unit: "ops/s" },
  { id: "throttle_queued_clients", group: "Throttle", name: "Queued clients", unit: "clients" },
  // -1 from the server is a sentinel, not a rate, so the series carries null for it: the line's gaps say so
  { id: "throttle_rate", group: "Throttle", name: "Throttle rate", unit: "ops/s", gap: "not throttling" },
  { id: "throttle_allowed_ops_s", group: "Throttle", name: "Allowed rate", unit: "ops/s" },
  { id: "blocked_clients", group: "Throttle", name: "Blocked clients", unit: "clients" },
  { id: "spill_submitted_s", group: "Spill Pipeline", name: "Spills submitted", unit: "items/s" },
  { id: "spill_mean_bytes", group: "Spill Pipeline", name: "Mean spilled value", unit: "B" },
  { id: "spill_inflight_bytes", group: "Spill Pipeline", name: "Spill memory in flight", unit: "B" },
  { id: "server_p50_us", group: "Latency (server)", name: "Server command time p50", unit: "µs" },
  { id: "server_p99_us", group: "Latency (server)", name: "Server command time p99", unit: "µs" },
  { id: "server_get_us", group: "Latency (server)", name: "Server time per GET", unit: "µs" },
  { id: "server_set_us", group: "Latency (server)", name: "Server time per SET", unit: "µs" },
  { id: "server_get_p50_us", group: "Latency (server)", name: "Server GET time p50", unit: "µs" },
  { id: "server_get_p99_us", group: "Latency (server)", name: "Server GET time p99", unit: "µs" },
  { id: "server_set_p50_us", group: "Latency (server)", name: "Server SET time p50", unit: "µs" },
  { id: "server_set_p99_us", group: "Latency (server)", name: "Server SET time p99", unit: "µs" },
];
const SERIES_NOTE = "0 s is the start of the measured run; the populate and warmup before it are negative. A counter is "
  + "shown as its per-second rate, a gauge as it was read. Server command time is the time the server spent in each "
  + "command (LATENCY HISTOGRAM, interpolated in its power-of-2 buckets), not the client's latency. Values in memory are "
  + "the keys whose value is not in external storage (INFO). Tiering, Throttle, Spill Pipeline and Promotion need a "
  + "build with external storage on.";
const PHASE_LABEL = { populate: "populate", after_populate: "after populate", warmup: "warmup", run: "run" };

// What a rep's series were matched to its readings by, where that was not recorded (SCHEMA.md, series_match;
// cells.py SERIES_MATCHES holds the same values). "exact" and no value at all are recorded matches and say
// nothing; the three below are inferred, so the charts that draw such a series say how it was matched.
const MATCH_NOTES = {
  rate: "Per-second series matched by rate, not recorded.",
  "time-order": "Per-second series matched by sampling-time order, not recorded.",
  unmatched: "Per-second series not matched to a rep, not recorded: they are one of the cell's own reps.",
};
// The note for a set of cells whose series are drawn: a line per inferred match among the reps that carry
// series, or null when every one of them was recorded. Every view that charts series goes through cellCharts or
// cellTimeCharts below, which show it above their charts.
function matchNote(cells) {
  const marks = new Set((cells || []).filter(Boolean).flatMap((c) => c.reps).filter((r) => r.series).map((r) => r.series_match));
  const said = Object.keys(MATCH_NOTES).filter((k) => marks.has(k));
  return said.length ? said.map((k) => MATCH_NOTES[k]).join(" ") : null;
}

const hasSeries = (cell) => cell.reps.some((r) => r.series);
const seriesIds = (cells) => SERIES_DEFS.filter((d) => cells.some((c) => c.reps.some((r) => r.series && r.series[d.id]))).map((d) => d.id);

// one rep's line, on seconds from the start of its run phase
function repLine(rep, id) {
  const s = rep.series;
  if (!s || !s[id]) return null;
  const r0 = s.phases.run ?? 0;
  return { pts: s.t.map((t, i) => [t - r0, s[id][i]]).filter(([, v]) => v != null),
    phases: Object.entries(s.phases).map(([p, t]) => [p, t - r0]) };
}
// a cell's line: each valid rep's, their median at each whole second at least half of them reach, and the median
// start of each phase
function cellLine(cell, id) {
  const reps = cell.reps.filter((r) => r.ok !== false).map((r) => repLine(r, id)).filter(Boolean);
  if (!reps.length) return null;
  const at = new Map();
  for (const l of reps) for (const [x, v] of l.pts) { const k = Math.round(x); if (!at.has(k)) at.set(k, []); at.get(k).push(v); }
  const med = [...at].filter(([, vs]) => vs.length * 2 >= reps.length).sort((a, b) => a[0] - b[0]).map(([x, vs]) => [x, median(vs)]);
  const ph = new Map();
  for (const l of reps) for (const [p, x] of l.phases) { if (!ph.has(p)) ph.set(p, []); ph.get(p).push(x); }
  return { reps, med, phases: [...ph].map(([p, xs]) => [p, median(xs)]).sort((a, b) => a[1] - b[1]) };
}
// the median of a line over its run phase (x >= 0)
const runMedian = (pts) => { const vs = pts.filter(([x]) => x >= 0).map(([, v]) => v); return vs.length ? median(vs) : null; };

// a value in its unit to p significant digits; bytes in the binary unit of at (default: the value itself)
const BYTE_UNITS = [["GiB", 2 ** 30], ["MiB", 2 ** 20], ["KiB", 2 ** 10]];
function seriesFmt(v, unit, p = 3, at = v) {
  if (v == null) return "missing";
  if (unit === "B") {
    const k = BYTE_UNITS.find(([, n]) => Math.abs(at) >= n);
    return k ? `${+(v / k[1]).toPrecision(p)} ${k[0]}` : `${Math.round(v)} B`;
  }
  if (unit === "%") return `${+v.toPrecision(p)}%`;
  if (unit === "µs") return `${+v.toPrecision(p)} µs`;
  if (p === 3) return compact(v, unit);
  const a = Math.abs(v);
  return a >= 1e6 ? `${+(v / 1e6).toPrecision(p)}M` : a >= 1e3 ? `${+(v / 1e3).toPrecision(p)}k` : String(+v.toPrecision(p));
}
// tick labels with the fewest digits (3 or more) that tell every tick apart
function tickLabels(ts, unit) {
  const top = Math.max(...ts.map(Math.abs));
  for (let p = 3; p < 9; p++) { const ls = ts.map((t) => seriesFmt(t, unit, p, top)); if (new Set(ls).size === ls.length) return ls; }
  return ts.map((t) => seriesFmt(t, unit, 9, top));
}

// One chart: lines [{ label, color, pts: [[x, v]], thin }] and phase marks [{ name, x, color }], with a readout of
// every line's value at the second under the pointer.
function timeChart(def, lines, marks) {
  const pts = lines.flatMap((l) => l.pts);
  // a series whose missing seconds mean something (def.gap) says so under its title, since its line simply breaks there
  const fig = (...kids) => h("figure", { class: "panel tchart", "data-ui": "Time Chart", "data-ui-of": def.id },
    h("figcaption", {}, `${def.name} (${def.unit})`),
    def.gap ? h("p", { class: "note", "data-ui": "Series Gap Note" }, `A second with no point is ${def.gap}.`) : null, ...kids);
  if (!pts.length) return fig(h("p", { class: "nodata", "data-ui": "Empty Note" }, "no data"));
  const xs = [...pts.map(([x]) => x), ...marks.map((m) => m.x)], vs = pts.map(([, v]) => v);
  const x0 = Math.min(...xs), x1 = Math.max(...xs, x0 + 1);
  let lo = Math.min(...vs), hi = Math.max(...vs);
  if (lo >= 0 && lo < hi * 0.5) lo = 0;
  const pad = (hi - lo) * 0.08 || Math.abs(hi) * 0.05 || 1;
  lo = lo === 0 ? 0 : lo - pad; hi += pad;
  const W = 520, L = 62, R = 12, TOP = 18, PH = 170, H = TOP + PH + 34;
  const X = (x) => L + ((x - x0) / (x1 - x0)) * (W - L - R);
  const Y = (v) => TOP + PH * (1 - (v - lo) / (hi - lo));
  const kids = [];
  const yt = niceTicks(lo, hi, 5), yl = tickLabels(yt, def.unit);
  yt.forEach((t, i) => {
    kids.push(svg("line", { class: "grid", x1: L, x2: W - R, y1: Y(t), y2: Y(t) }));
    kids.push(svg("text", { class: "tick", x: L - 5, y: Y(t) + 3.5, "text-anchor": "end" }, yl[i]));
  });
  for (const t of niceTicks(x0, x1, 7)) kids.push(svg("text", { class: "tick", x: X(t), y: TOP + PH + 14, "text-anchor": "middle" }, `${t}`));
  kids.push(svg("line", { class: "axis", x1: L, x2: W - R, y1: TOP + PH, y2: TOP + PH }));
  kids.push(svg("text", { class: "atitle", x: L + (W - L - R) / 2, y: H - 3, "text-anchor": "middle" }, "seconds from the start of the run"));
  // a phase mark per phase start; marks of several lines within a second of each other share one label
  const labelled = [];
  for (const m of marks) {
    kids.push(svg("line", { class: "phase", stroke: m.color || null, x1: X(m.x), x2: X(m.x), y1: TOP, y2: TOP + PH }));
    if (labelled.some((l) => l.name === m.name && Math.abs(l.x - m.x) < 1)) continue;
    labelled.push(m);
    kids.push(svg("text", { class: "phase-lab", x: X(m.x) + 3, y: TOP - 5 }, PHASE_LABEL[m.name] || m.name));
  }
  for (const l of lines) {
    if (l.pts.length > 1) kids.push(svg("polyline", { class: l.thin ? "series thin" : "series", stroke: l.color, points: l.pts.map(([x, v]) => `${X(x).toFixed(1)},${Y(v).toFixed(1)}`).join(" ") }));
    else kids.push(svg("circle", { class: "dot", fill: l.color, cx: X(l.pts[0][0]), cy: Y(l.pts[0][1]), r: 2.5 }));
  }
  const cursor = svg("line", { class: "cursor", x1: 0, x2: 0, y1: TOP, y2: TOP + PH, visibility: "hidden" });
  kids.push(cursor);
  const readout = h("p", { class: "note readout", "aria-live": "polite", "data-ui": "Time Chart Readout" }, " ");
  const named = lines.filter((l) => !l.thin);
  const show = (x) => {
    const near = (l) => l.pts.reduce((b, p) => (Math.abs(p[0] - x) < Math.abs(b[0] - x) ? p : b), l.pts[0]);
    cursor.setAttribute("x1", X(x)); cursor.setAttribute("x2", X(x)); cursor.setAttribute("visibility", "visible");
    readout.textContent = `${Math.round(x)} s: ` + named.map((l) => { const p = near(l); return `${l.label} ${Math.abs(p[0] - x) <= 1 ? seriesFmt(p[1], def.unit) : def.gap || "no sample"}`; }).join(" · ");
  };
  const box = svg("rect", { class: "hit", x: L, y: TOP, width: W - L - R, height: PH, tabindex: 0, role: "img",
    "aria-label": `${def.name} over time; arrow keys read the values` });
  let at = 0;
  const toX = (e) => { const b = box.getBoundingClientRect(); return x0 + ((e.clientX - b.left) / b.width) * (x1 - x0); };
  box.addEventListener("mousemove", (e) => show(toX(e)));
  box.addEventListener("mouseleave", () => cursor.setAttribute("visibility", "hidden"));
  box.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    at = Math.min(x1, Math.max(x0, at + (e.key === "ArrowRight" ? 1 : -1)));
    show(at);
  });
  kids.push(box);
  return fig(svg("svg", { class: "tseries", viewBox: `0 0 ${W} ${H}`, width: "100%" }, kids), readout);
}

// a cell's charts: each rep thin, their median per second thick, its phase marks, under how its series were
// matched when that was inferred
function cellCharts(cell) {
  const note = matchNote([cell]);
  const panels = h("div", { class: "panels" }, seriesIds([cell]).map((id) => {
    const def = SERIES_DEFS.find((d) => d.id === id), l = cellLine(cell, id);
    const lines = l ? [...l.reps.map((r) => ({ pts: r.pts, color: LINE_COLORS[0], thin: true })), { label: "median", pts: l.med, color: LINE_COLORS[0] }] : [];
    return timeChart(def, lines, l ? l.phases.map(([name, x]) => ({ name, x })) : []);
  }));
  return note ? h("div", {}, h("p", { class: "note", "data-ui": "Series Match Note" }, note), panels) : panels;
}
// the link to a set of cells over time: each named by its run and cell id, plus any more of that page's state
const cellsHref = (keys, more) => `cells.html#${new URLSearchParams([...keys.map((k) => ["c", k]), ...(more || [])])}`;
const cellKey = (runId, cellId) => `${runId}/${cellId}`;

// ---------- the cells over time view ----------
// Cells over time and Compare's cell view show the same thing for a set of cells: a chip per cell, the series as
// checkboxes, a card per cell and a chart per series. A cell is { key: cellKey(run, cell), label, color, cell },
// or { missing } for one with no line; off holds the series ids not shown and setOff(next) takes the new set.
const LINES_NOTE = `Each line is a cell's median over its reps per second. ${SERIES_NOTE}`;

// a chip: a checkbox that shows or hides the cell's line, the name the page gives it, and what it has no line for
function cellChip(c, on, toggle, body, ...kids) {
  return h("span", { class: "chip", style: `border-left-color: ${c.color}`, "data-ui": "Cell Chip", "data-ui-of": c.key },
    h("label", {}, h("input", { type: "checkbox", checked: on && !c.missing, disabled: !!c.missing, onchange: toggle }), body,
      c.missing ? h("span", { class: "sub" }, ` (${c.missing})`) : c.cell && !hasSeries(c.cell) ? h("span", { class: "sub" }, " (no per-second series)") : null),
    ...kids);
}
// a checkbox per series the cells have, by group, with All and None
function seriesPicks(ids, off, setOff) {
  const groups = [...new Set(SERIES_DEFS.filter((d) => ids.includes(d.id)).map((d) => d.group))];
  return [h("div", { class: "allnone", "data-ui": "Series All None" }, h("button", { type: "button", class: "copy", onclick: () => setOff(new Set()) }, "All"),
    h("button", { type: "button", class: "copy", onclick: () => setOff(new Set(ids)) }, "None")),
  ...groups.map((g) => h("fieldset", { "data-ui": "Series Group", "data-ui-of": g }, h("legend", {}, g), SERIES_DEFS.filter((d) => d.group === g && ids.includes(d.id)).map((d) =>
    h("label", {}, h("input", { type: "checkbox", checked: !off.has(d.id),
      onchange: (e) => { const n = new Set(off); e.target.checked ? n.delete(d.id) : n.add(d.id); setOff(n); } }), d.name))))];
}
// a card per cell: its throughput over its measured part
function cellCards(cs) {
  const xs = cs.map((c) => [c, cellLine(c.cell, "ops")]).filter(([, l]) => l);
  if (!xs.length) return null;
  return h("div", { class: "cards" }, xs.map(([c, l]) => h("div", { class: "card", style: `border-top-color: ${c.color}`, "data-ui": "Cell Card", "data-ui-of": c.key },
    h("div", { class: "big" }, seriesFmt(runMedian(l.med), "ops/s")), h("div", { class: "sub" }, `median ops/s over the run · ${c.label}`))));
}
// one chart per series shown, a line per cell with its phase marks in the cell's colour, under how the cells'
// series were matched where that was inferred
function cellTimeCharts(cs, ids, off) {
  const shown = ids.filter((id) => !off.has(id));
  if (!cs.length || !shown.length) return h("p", { class: "note", "data-ui": "Empty Note" }, "None of the cells shown has per-second series.");
  const note = matchNote(cs.map((c) => c.cell));
  const panels = h("div", { class: "panels" }, shown.map((id) => {
    const def = SERIES_DEFS.find((d) => d.id === id);
    const ls = cs.map((c) => [c, cellLine(c.cell, id)]).filter(([, l]) => l);
    return timeChart(def, ls.map(([c, l]) => ({ label: c.label, color: c.color, pts: l.med })),
      ls.flatMap(([c, l]) => l.phases.map(([name, x]) => ({ name, x, color: c.color }))));
  }));
  return note ? h("div", {}, h("p", { class: "note", "data-ui": "Series Match Note" }, note), panels) : panels;
}
