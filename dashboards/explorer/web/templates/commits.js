/* Over commits: one cell's results on the binary's commit time axis, a line per rundef (the rundefs that share
   a host and the same non-identity inputs, so only the binary moves), each point a result the Result view opens.
   Reads the index alone. Needs common.js and web/model.js.
   URL: #c=<cell key>&m=<tab> */
"use strict";

let S = { c: null, m: "tps" };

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

function cellInView(st) {
  const c = st.c ? cellOf(st.c) : null;
  if (c) return { cell: c, notes: [] };
  const first = DATA.cells.map((x) => cellOf(x.key)).sort((a, b) => b.results.length - a.results.length)[0];
  return { cell: first || null, notes: st.c ? [`The link's cell ${st.c} is not in the published data.`] : [] };
}

// The lines: the cell's results grouped by everything but the binary, so a line is one rundef moving over the
// commits. Within a line the commits are the x axis, in commit-time order.
function linesOf(cell, m) {
  const rs = cell.results;
  const short = rundefShort(rs);
  const commits = [...new Map(rs.map((r) => [r.binary, binaryOf(r.binary) || { sha: r.binary }])).values()]
    .sort((a, b) => when(a.time) - when(b.time) || String(a.sha).localeCompare(String(b.sha)));
  const at = new Map(commits.map((b, i) => [b.sha, i]));
  const by = new Map();
  rs.forEach((r, i) => {
    const key = `${r.host}\u0001${canonical(r.inputs || {})}`;
    const label = [hostLabel(r.host), short[i]].filter(Boolean).join(" · ");
    const line = by.get(key) || { key, label, points: [] };
    by.set(key, line);
    const st = (r.metrics || {})[m];
    if (!st) return;
    const b = binaryOf(r.binary) || {};
    line.points.push({ x: at.get(b.sha), sha: b.sha || r.binary, ref: b.ref, time: b.time, rundef: r.rundef,
      value: st.median, min: st.min, max: st.max, reps: st.n });
  });
  const lines = [...by.values()];
  for (const l of lines) l.points.sort((a, b) => a.x - b.x);
  return { commits, lines, hasData: lines.some((l) => l.points.length) };
}

function graph(model, m) {
  const unit = munit(m);
  const fig = (...kids) => h("figure", { class: "panel", "data-ui": "Commits Graph", "data-ui-of": mlabel(m) },
    h("figcaption", {}, mlabel(m)), ...kids);
  if (!model.hasData) return fig(h("p", { class: "nodata", "data-ui": "Empty Note" }, "no data"));
  const pts = model.lines.flatMap((l) => l.points);
  let lo = Math.min(...pts.map((p) => p.min)), hi = Math.max(...pts.map((p) => p.max));
  const pad = (hi - lo) * 0.08 || Math.abs(hi) * 0.05 || 1;
  lo = Math.max(0, lo - pad); hi += pad;
  const n = model.commits.length, W = 640, L = 64, R = 12, TOP = 8, PH = 220;
  const rot = n > 6;
  const yb = TOP + PH, H = yb + (rot ? 62 : 34);
  const step = (W - L - R) / n;
  const X = (i) => L + step * (i + 0.5);
  const Y = (v) => TOP + PH * (1 - (v - lo) / (hi - lo));
  const ns = model.lines.length, dx = Math.min(5, (step * 0.5) / Math.max(1, ns));
  // a point's target never reaches into its neighbour's lane, or the lane in front would take the hover and
  // the click of the one behind it
  const hitR = ns > 1 ? Math.max(3.2, dx / 2) : 8;
  const colorOf = (i) => LINE_COLORS[i % LINE_COLORS.length];
  const kids = [];
  for (const t of niceTicks(lo, hi, 5)) {
    kids.push(svg("line", { class: "grid", x1: L, x2: W - R, y1: Y(t), y2: Y(t) }));
    kids.push(svg("text", { class: "tick", x: L - 5, y: Y(t) + 3.5, "text-anchor": "end" }, fmtv(t, unit)));
  }
  kids.push(svg("line", { class: "axis", x1: L, x2: W - R, y1: yb, y2: yb }));
  kids.push(svg("text", { class: "atitle", transform: `translate(11 ${TOP + PH / 2}) rotate(-90)`, "text-anchor": "middle" }, mlabel(m)));
  model.commits.forEach((b, i) => kids.push(rot
    ? svg("text", { class: "lab mono", transform: `translate(${X(i) + 3} ${yb + 8}) rotate(-50)`, "text-anchor": "end" }, String(b.sha).slice(0, 9))
    : svg("text", { class: "lab mono", x: X(i), y: yb + 13, "text-anchor": "middle" }, String(b.sha).slice(0, 9))));
  kids.push(svg("text", { class: "atitle", x: L + (W - L - R) / 2, y: H - 3, "text-anchor": "middle" }, "commit, oldest first"));
  model.lines.forEach((l, si) => {
    const color = colorOf(si);
    const off = (si - (ns - 1) / 2) * dx;
    const px = (p) => X(p.x) + off;
    if (l.points.length > 1) kids.push(svg("polyline", { class: "series", stroke: color, points: l.points.map((p) => `${px(p)},${Y(p.value)}`).join(" ") }));
    for (const p of l.points) {
      const pt = svg("g", { class: "pt", tabindex: 0, role: "link",
        "aria-label": `${l.label}, ${String(p.sha).slice(0, 9)}: ${exact(p.value, unit)}, open the result` },
      svg("line", { class: "range", stroke: color, x1: px(p), x2: px(p), y1: Y(p.min), y2: Y(p.max) }),
      svg("circle", { class: "dot", fill: color, cx: px(p), cy: Y(p.value), r: 3.2 }),
      svg("circle", { class: "hit", cx: px(p), cy: Y(p.value), r: hitR }));
      const show = (e) => showTip(e, l, p, unit);
      pt.addEventListener("mouseenter", show);
      pt.addEventListener("focus", show);
      pt.addEventListener("mouseleave", hideTip);
      pt.addEventListener("blur", hideTip);
      pt.addEventListener("click", () => openResult(p));
      pt.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openResult(p); } });
      kids.push(pt);
    }
  });
  const key = model.lines.length > 1
    ? h("p", { class: "skey", "data-ui": "Graph Legend" }, model.lines.map((l, i) => h("span", {}, h("span", { class: "sw", style: `background: ${colorOf(i)}` }), l.label || "one rundef")))
    : null;
  return fig(svg("svg", { class: "commits", viewBox: `0 0 ${W} ${H}`, width: "100%", role: "img",
    "aria-label": `${mlabel(m)} by commit` }, kids), key);
}
const openResult = (p) => { location.href = resultHref(p.rundef, S.m); };

// the small table a point shows
function showTip(e, l, p, unit) {
  const tip = document.getElementById("tip");
  tip.replaceChildren(h("table", {}, h("caption", {}, l.label || "one rundef"), h("tbody", {}, [
    ["Commit", String(p.sha).slice(0, 9)], ["Branch", p.ref || "not recorded"], ["Commit time", p.time || "not recorded"],
    ["Median", exact(p.value, unit)], ["Min", exact(p.min, unit)], ["Max", exact(p.max, unit)], ["Reps", p.reps],
  ].map(([k, v]) => h("tr", {}, h("th", { scope: "row" }, k), h("td", {}, String(v)))))));
  tip.hidden = false;
  const r = e.clientX != null && e.type === "mouseenter" ? { x: e.clientX, y: e.clientY }
    : (() => { const b = e.currentTarget.getBoundingClientRect(); return { x: b.right, y: b.bottom }; })();
  const w = tip.offsetWidth, ht = tip.offsetHeight;
  tip.style.left = `${Math.min(r.x + 12, innerWidth - w - 8)}px`;
  tip.style.top = `${r.y + 12 + ht > innerHeight ? r.y - ht - 12 : r.y + 12}px`;
}
function hideTip() { const t = document.getElementById("tip"); if (t) t.hidden = true; }

function selectors(cell) {
  const sel = document.getElementById("sel-cell");
  const opts = DATA.cells.map((c) => cellOf(c.key)).filter((c) => c.results.length)
    .sort((a, b) => b.results.length - a.results.length || a.label.localeCompare(b.label));
  sel.replaceChildren(...opts.map((c) => h("option", { value: c.key }, `${c.label} (${c.results.length})`)));
  sel.value = cell.key;
  sel.onchange = (e) => setState({ ...S, c: e.target.value });
}

function render() {
  const out = document.getElementById("out");
  const { cell, notes } = cellInView(S);
  if (!cell) {
    document.getElementById("meta").textContent = dataLine();
    out.replaceChildren(noticeBlock(notes) || h("p", { class: "note", "data-ui": "Empty Note" }, "No cell is published yet."));
    return;
  }
  selectors(cell);
  hideTip();
  const m = tabMetric(S.m, cell.results);
  const model = linesOf(cell, m);
  document.getElementById("meta").textContent = `${dataLine()} · ${model.commits.length} ${model.commits.length === 1 ? "commit" : "commits"} in this cell`;
  out.replaceChildren(...[
    noticeBlock(notes),
    tabBar(S.m, (t) => setState({ ...S, m: t })),
    h("nav", { class: "back", "data-ui": "Commits Links" },
      h("a", { href: cellHref(cell.key, S.m), target: "_self" }, "The cell"), " · ",
      h("a", { href: cellsHref({ s: cell.scenario }), target: "_self" }, "All cells")),
    h("section", { class: "block", "data-ui": "Commits View" },
      h("h2", { "data-ui": "Commits Title" }, cell.label),
      h("p", { class: "note", "data-ui": "Method Note" },
        "A line is one rundef over the commits: the same host and the same non-identity inputs, so only the binary "
        + "moves. A point is a result, and its whisker is the min to max of the reps it pooled."),
      h("div", { class: "panels" }, graph(model, m))),
  ].filter(Boolean));
}

start(() => {
  S = parseHash(location.hash);
  render();
  onHashChange(() => { S = parseHash(location.hash); render(); });
});
