/* Compare: one comparison over every cell a selection names. The cells are picked the way the Cells view picks
   them -- a scenario, then one filter per identity field (common.js cellsMatching) -- and each side is a side
   of a rundef: its binary, its host, or any leaf of a declared input (common.js sideFields). A row per cell in
   the tab's metric, and an opened cell reads metric by metric: the medians rule (web/model.js compareResults),
   the bar band, each side's reps and what differs between the two rundefs. Needs common.js, series.js, model.js.
   URL: #s=<scenario>&f.<field>=<value>&a.<side field>=<value>&b.<side field>=<value>&c=<cell key>&m=<tab>
        &rel=<bar %>&abs=<bar absolute part> */
"use strict";

let S = { s: null, f: {}, a: {}, b: {}, c: null, m: "tps", bar: null };

// rows read at once; past this the selection has to narrow first, since every row reads two result files
const ROW_MAX = 500;

// one side as the address holds it: a.<field>=<value>, b.<field>=<value>
const sideFrom = (p, name) => {
  const out = {};
  for (const [k, v] of p) if (k.startsWith(`${name}.`) && v !== "") out[k.slice(name.length + 1)] = v;
  return out;
};
function parseHash(hash) {
  const p = new URLSearchParams((hash || "").replace(/^#/, ""));
  const rel = parseFloat(p.get("rel")), abs = parseFloat(p.get("abs"));
  return { s: p.get("s") || null, f: parseFilters(p), a: sideFrom(p, "a"), b: sideFrom(p, "b"),
    c: p.get("c") || null, m: parseTab(p), bar: isNaN(rel) && isNaN(abs) ? null : [rel, abs] };
}
function toHash(st) {
  const p = new URLSearchParams();
  if (st.s) p.set("s", st.s);
  writeFilters(p, st.f);
  for (const name of ["a", "b"]) {
    for (const k of Object.keys(st[name] || {}).sort()) p.set(`${name}.${k}`, String(st[name][k]));
  }
  if (st.c) p.set("c", st.c);
  if (st.m && st.m !== "tps") p.set("m", st.m);
  if (st.bar) { p.set("rel", String(st.bar[0])); p.set("abs", String(st.bar[1])); }
  return `#${p}`;
}
const setState = (next) => { S = next; location.hash = toHash(S); return render(); };
// the bar in force: the reader's, else the metric's own from bars.json
const barOf = (m) => {
  const own = metricBar(m);
  const rel = S.bar && !isNaN(S.bar[0]) ? S.bar[0] : own[0];
  const abs = S.bar && !isNaN(S.bar[1]) ? S.bar[1] : own[1];
  return [rel, abs, own[2]];
};

// ---------- the selection ----------
// A row per cell the selection names: the cell, the one result each side names, and what stops the row when a
// side names none or several of that cell's rundefs. A filter may match many cells, so a selection is a whole
// comparison and not one pair.
function rowsInView(st) {
  const picked = Object.keys(st.a).length || Object.keys(st.b).length;
  const cells = cellsMatching(st.s, st.f).filter((c) => c.results.length);
  const rows = cells.slice(0, ROW_MAX).map((c) => {
    const as = sideResults(c, st.a), bs = sideResults(c, st.b);
    const why = (name, rs) => (!rs.length ? `no rundef of this cell is ${name}'s`
      : rs.length > 1 ? `${name} names ${rs.length} of this cell's rundefs` : null);
    const stop = why("A", as) || why("B", bs)
      || (as[0].rundef === bs[0].rundef ? "A and B are the same rundef" : null);
    return { cell: c, a: stop ? null : as[0], b: stop ? null : bs[0], why: stop };
  });
  return { rows, cells: cells.length, over: Math.max(0, cells.length - ROW_MAX), picked };
}
// a result as the model compares it: its rundef, its host blob, its cell and its reps. The cell comes with it
// because the interval's session floor is the cell's own operating point's.
const side = (doc) => ({ rundef: doc.rundef, host: hostOf(doc.rundef.host) || {},
  cell: cellOf(doc.rundef.cell) || {}, reps: doc.reps });

// ---------- the controls ----------
// The cells: a scenario, then one select per identity field that scenario declares, the Cells view's own
// controls over the Cells view's own selection.
function filters(st) {
  const box = document.getElementById("filters");
  const fields = st.s ? identityFields(st.s) : [];
  box.replaceChildren(
    pickOne("Scenario", "scenario", st.s, scenarios().map((s) => [s, null]),
      (v) => setState({ ...S, s: v, f: {}, a: {}, b: {}, c: null })),
    ...fields.map((f) => pickOne(fieldTitle(f), f, st.f[f], fieldValues(st.s, f).map(([v, n]) => [v, `${n} cells`]),
      (v) => { const next = { ...S.f }; if (v == null) delete next[f]; else next[f] = v; setState({ ...S, f: next, c: null }); })));
}
// One side: a select per side field the cells in view record, each with the values that field takes among
// them. Picking nothing on a field leaves it open, so a side is as narrow as the reader makes it.
function sidePickers(st, cells) {
  const fields = sideFields(cells);
  for (const name of ["a", "b"]) {
    const box = document.getElementById(`pick-${name}`);
    const cur = st[name];
    box.replaceChildren(h("legend", {}, name.toUpperCase()),
      ...fields.map((f) => pickOne(sideTitle(f), f, cur[f],
        sideValues(cells, f).map(([v, n]) => [v, `${n} ${n === 1 ? "rundef" : "rundefs"}`, sideText(f, v)]),
        (v) => {
          const next = { ...S[name] };
          if (v == null) delete next[f]; else next[f] = String(v);
          setState({ ...S, [name]: next });
        }, "Side Filter")));
  }
}

// ---------- the delta scale ----------
// 0.5% to full colour at 100%, so a fixed multiple of the change is a fixed step of colour over the whole range
// a benchmark reads. Every measured comparison takes the shade of its own change, whatever Compare counted it
// as, so one within the bar at +1.5% is a light faster shade: the colour says the size and the direction, the
// outcome word says what it counted as. The stops are the stylesheet's, one set per theme, so this carries only
// the intensity, as --t (app.css). Which direction is faster is the metric's: its operator says whether a rise
// or a fall is the better one.
const SCALE_CAP_PCT = 100; // |change| where the colour is full
const SCALE_FLOOR_PCT = 0.5; // |change| at or under which the colour is the neutral
const SCALE_UNKNOWN = 0.5; // read faster or slower, but the change did not reach the page: mid-ramp
const shadeT = (m) => Math.min(1, Math.max(0, Math.log(m / SCALE_FLOOR_PCT) / Math.log(SCALE_CAP_PCT / SCALE_FLOOR_PCT)));
function deltaShade(pct, worse) {
  if (pct == null || isNaN(pct)) return null; // no change to scale by
  return { dir: worse ? "worse" : "better", t: shadeT(Math.abs(pct)) };
}
// the scale class of one mark, and its --t. An unclear comparison and one with nothing to read are off the
// ramp: its interval crosses a bar edge, so the direction it points is not one the interval settles.
const SC_OFF_RAMP = { unclear: "sc-unclear", invalid: "sc-void", "not comparable": "sc-void" };
function markShade(j, m) {
  if (SC_OFF_RAMP[j.status]) return { cls: SC_OFF_RAMP[j.status] };
  const worse = j.pct != null && m ? (higherBetter(m) ? j.pct < 0 : j.pct > 0) : j.status === "slower";
  const s = deltaShade(j.pct, worse);
  if (!s && j.status === "within") return { cls: "sc-mid" };
  return { cls: `sc-${worse ? "worse" : "better"}`, style: `--t: ${(s ? s.t : SCALE_UNKNOWN).toFixed(3)}` };
}
// The scale's own key: the ramp, the changes it is read by, and the rule under them.
const SCALE_TICKS = [1, 2, 5, 10, 25, 50, 100];
const SCALE_INK_BANDS = [2, 25];
const SCALE_HALF = 50;
function scaleKey() {
  const half = SCALE_HALF;
  const ticks = SCALE_TICKS.map((d) => ({ t: shadeT(d), label: `${d}%`,
    band: `sb${d <= SCALE_INK_BANDS[0] ? 1 : d <= SCALE_INK_BANDS[1] ? 2 : 3}` }));
  const chip = (k, dir) => {
    const pos = dir === "up" ? half + half * k.t : half - half * k.t;
    return h("b", { class: `s-${dir} ${k.band}`, style: `--t: ${k.t.toFixed(3)}; left: ${pos.toFixed(2)}%`,
      "aria-label": `${dir === "up" ? "faster" : "slower"} by ${k.label}` }, k.label);
  };
  return h("span", { class: "scale", "data-ui": "Compare Delta Scale" },
    h("span", { class: "scl" },
      h("span", { class: "scg", "aria-hidden": "true" }),
      h("span", { class: "scstops" },
        [...ticks].reverse().map((k) => chip(k, "dn")),
        h("b", { class: "s-mid", style: "left: 50%", "aria-label": "no change" }, "0"),
        ticks.map((k) => chip(k, "up")))),
    h("span", { class: "scn" }, `slower \u2190 \u2192 faster. Shade grows with log(|change|) from `
      + `${SCALE_FLOOR_PCT}% to full at \u00b1${SCALE_CAP_PCT}%.`));
}

// ---------- formatting ----------
const STATUS_TEXT = { slower: "Slower", within: "Within bar", faster: "Faster", unclear: "Unclear",
  "not comparable": "Not comparable", invalid: "Invalid" };
// the interval's ends as text, and the reps and sessions one side was read from
const ciText = (j) => (j.ci ? `${pctText(j.ci.lo)} to ${pctText(j.ci.hi)}` : "none");
const sideCount = (n, s) => `${n} ${n === 1 ? "rep" : "reps"} in ${s} ${s === 1 ? "session" : "sessions"}`;
const pctText = (v) => `${v >= 0 ? "+" : "\u2212"}${Math.abs(v).toFixed(1)}%`;
const sign = (v) => (v >= 0 ? "+" : "\u2212");
function nsText(v) {
  const a = Math.abs(v);
  const s = a >= 1e6 ? `${(a / 1e6).toFixed(2)} ms` : a >= 1e3 ? `${(a / 1e3).toFixed(1)} µs` : `${a.toFixed(0)} ns`;
  return `${sign(v)}${s}`;
}
// the absolute change in the metric's own unit; what a throughput change is worth per call is nsText's
function absText(m, v) {
  const u = munit(m), a = Math.abs(v);
  if (u === "ops/s") return `${sign(v)}${compact(a, u)} ops/s`;
  if (u === "ms") return `${sign(v)}${a < 1 ? `${+(a * 1000).toPrecision(3)} µs` : `${+a.toPrecision(3)} ms`}`;
  return `${sign(v)}${+a.toPrecision(3)} ${u}`;
}
// the change in ns per call a throughput change is worth, which is what a throughput bar's absolute part is in
const nsPerCall = (j) => (j.a && j.b ? (1 / j.b - 1 / j.a) * 1e9 : 0);

// ---------- the comparison, metric by metric ----------
// every metric either side measured, in the page's order, the tab's metric first
function metricsOf(da, db, tab) {
  const ms = new Set([...Object.keys(modelResult(da.reps).metrics), ...Object.keys(modelResult(db.reps).metrics)]);
  const first = tabMetric(tab, [DATA.byFp.get(da.rundef.fingerprint), DATA.byFp.get(db.rundef.fingerprint)].filter(Boolean));
  return [...ms].sort(metricOrder).sort((x, y) => (x === first ? -1 : y === first ? 1 : 0));
}
// one metric's comparison, the rule straight from the model
const judge = (ra, rb, m) => compareResults(ra, rb, m, operatorOf(m), [barOf(m)[0], barOf(m)[1]], munit(m));

// The change against the bar: the bar as a band around no change, A at the band's middle, B's change as a
// diamond shaded by its own size and the 95% interval around it as a whisker. The axis is the change in per
// cent, so the band is the bar and where the whisker lies against its edges is the class.
function changeChart(j, m) {
  const W = 620, L = 10, R = 10, H = 56, y = 24;
  const barHi = j.bar_hi != null ? j.bar_hi : j.medians ? j.medians.bar_pct : barOf(m)[0];
  const barLo = j.bar_lo != null ? j.bar_lo : -barHi;
  const ends = j.ci ? [j.ci.lo, j.ci.hi] : [];
  const lim = Math.max(barHi * 1.6, Math.abs(barLo) * 1.6, Math.abs(j.pct || 0) * 1.3,
    ...ends.map((v) => Math.abs(v) * 1.15), 1);
  const x = (p) => L + ((p + lim) / (2 * lim)) * (W - L - R);
  const sc = markShade(j, m);
  const kids = [
    svg("rect", { class: "cband", x: x(barLo), y: y - 10, width: Math.max(1, x(barHi) - x(barLo)), height: 20 },
      svg("title", {}, `bar ${+barLo.toFixed(2)}% to +${+barHi.toFixed(2)}%`)),
    svg("line", { class: "axis", x1: L, x2: W - R, y1: y + 14, y2: y + 14 }),
    svg("line", { class: "zero", x1: x(0), x2: x(0), y1: y - 14, y2: y + 14 }),
  ];
  for (const t of niceTicks(-lim, lim, 7)) {
    kids.push(svg("line", { class: "axis", x1: x(t), x2: x(t), y1: y + 14, y2: y + 18 }));
    kids.push(svg("text", { class: "tick", x: x(t), y: y + 30, "text-anchor": "middle" }, `${+t.toFixed(2)}%`));
  }
  if (j.ci) {
    kids.push(svg("line", { class: `ci ${sc.cls}`, x1: x(j.ci.lo), x2: x(j.ci.hi), y1: y, y2: y },
      svg("title", {}, `95% interval ${ciText(j)}`)));
    for (const e of ends)
      kids.push(svg("line", { class: `ci-cap ${sc.cls}`, x1: x(e), x2: x(e), y1: y - 6, y2: y + 6 }));
  }
  if (j.pct != null) {
    kids.push(svg("path", { class: `med ${sc.cls}`, style: sc.style || null,
      d: `M ${x(j.pct)} ${y - 7} L ${x(j.pct) + 7} ${y} L ${x(j.pct)} ${y + 7} L ${x(j.pct) - 7} ${y} Z` },
    svg("title", {}, `${pctText(j.pct)} · ${STATUS_TEXT[j.status]}`)));
  }
  return svg("svg", { class: "dots", viewBox: `0 0 ${W} ${H}`, width: "100%", role: "img",
    "aria-label": `B against A in ${mlabel(m)}: ${j.pct == null ? STATUS_TEXT[j.status] : pctText(j.pct)}`
      + `, 95% interval ${ciText(j)}` }, kids);
}

// one panel per metric: the outcome, the two medians, the change against the bar, and each side's reps
function metricPanel(j, m, da, db) {
  const unit = munit(m);
  const sc = markShade(j, m);
  const va = metricView(da, m), vb = metricView(db, m);
  const hasChange = j.pct != null;
  return h("figure", { class: "panel", "data-ui": "Comparison Panel", "data-ui-of": m },
    h("figcaption", {}, mlabel(m)),
    h("p", { class: "outcome", "data-ui": "Comparison Outcome" },
      h("span", { class: `sw sc ${sc.cls}`, style: sc.style || null }),
      h("b", {}, STATUS_TEXT[j.status]),
      hasChange ? ` · ${pctText(j.pct)} · ${absText(m, j.diff)}${unit === "ops/s" ? ` · ${nsText(nsPerCall(j))} per call` : ""}` : "",
      hasChange ? ` · 95% interval ${ciText(j)}` : "",
      j.why ? ` · ${j.why}` : "",
      hasChange ? ` · ${j.how}` : ""),
    hasChange ? changeChart(j, m) : null,
    h("div", { class: "scroll" }, h("table", { class: "sides" },
      h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Side"), h("th", { scope: "col" }, "Median"),
        h("th", { scope: "col", class: "num" }, "Reps"), h("th", { scope: "col", class: "num" }, "Sessions"),
        h("th", { scope: "col" }, "Spread"))),
      h("tbody", {}, [["A", va, j.sessions_a], ["B", vb, j.sessions_b]].map(([n, v, ns]) => h("tr", {},
        h("th", { scope: "row" }, n),
        h("td", {}, v.value == null ? h("span", { class: "nr" }, "not measured") : exact(v.value, unit)),
        h("td", { class: "num" }, v.n),
        h("td", { class: "num" }, ns == null ? "" : ns),
        h("td", {}, v.spread && v.n ? `${exact(v.spread.min, unit)} to ${exact(v.spread.max, unit)}` : "")))))),
    strip(va), strip(vb));
}

// what the two rundefs differ in, as an A against B table
function rundefDiffBlock(ea, eb) {
  const rows = rundefDiffs([ea, eb]).map((d) => ({ key: d.title, a: d.values[0], b: d.values[1], same: false }));
  return h("section", { class: "block", "data-ui": "Rundef Differences" },
    h("h2", {}, "What differs between the two rundefs"),
    rows.length ? diffTable(rows, ["A", "B"])
      : h("p", { class: "note", "data-ui": "Empty Note" }, "The two rundefs differ in nothing the results record."));
}

function barControls() {
  const m = tabMetric(S.m, DATA.results);
  const [rel, abs, unit] = barOf(m);
  const relIn = document.getElementById("bar-rel"), absIn = document.getElementById("bar-abs");
  relIn.value = rel;
  absIn.value = abs;
  absIn.previousElementSibling.textContent = `Bar (${unit === "ops/s" ? "ns per call" : unit})`;
  const read = () => setState({ ...S, bar: [parseFloat(relIn.value), parseFloat(absIn.value)] });
  relIn.onchange = read;
  absIn.onchange = read;
}

// ---------- a row per cell ----------
// one row's comparison, the rule straight from the model, over the two results the row's sides named
const rowJudge = (row, m, docs) => judge(side(docs.get(row.a.rundef)), side(docs.get(row.b.rundef)), m);
// the result files the rows that are read need, by fingerprint
const rowDocs = (rows) => Promise.all([...new Set(rows.filter((r) => !r.why)
  .flatMap((r) => [r.a.rundef, r.b.rundef]))].map((fp) => getResult(fp)))
  .then((ds) => new Map(ds.map((d) => [d.rundef.fingerprint, d])));
// One row: the cell, each side's median in the tab's metric, the change and the outcome. A row the sides do
// not name one rundef each says so instead, and reads nothing.
function cellRow(row, m, docs) {
  const unit = munit(m);
  const open = (cls, text) => h("a", { href: toHash({ ...S, c: row.cell.key }), target: "_self",
    class: cls, "data-ui": "Comparison Row Link", "data-ui-of": row.cell.key }, text);
  if (row.why) {
    return h("tr", {}, h("th", { scope: "row" }, cellLink(row.cell, S.m)),
      h("td", { colspan: 4, class: "nr" }, row.why));
  }
  const j = rowJudge(row, m, docs);
  const sc = markShade(j, m);
  return h("tr", { class: row.cell.key === S.c ? "open" : null },
    h("th", { scope: "row" }, cellLink(row.cell, S.m)),
    h("td", {}, j.a == null ? h("span", { class: "nr" }, "not measured") : exact(j.a, unit)),
    h("td", {}, j.b == null ? h("span", { class: "nr" }, "not measured") : exact(j.b, unit)),
    h("td", { class: "num" }, j.pct == null ? "" : pctText(j.pct)),
    h("td", {}, h("span", { class: `sw sc ${sc.cls}`, style: sc.style || null }),
      open("outcome", STATUS_TEXT[j.status])));
}
// the cells in view as one table, the tab's metric, A and B named once above it
function rowsTable(rows, m, docs, sides) {
  const read = rows.filter((r) => !r.why);
  return h("section", { class: "block", "data-ui": "Comparison Rows" },
    h("h2", {}, `${rows.length} ${rows.length === 1 ? "cell" : "cells"} in ${mlabel(m)}`),
    read.length ? classCountsLine(read.map((r) => rowJudge(r, m, docs).status), { one: "cell", many: "cells" }) : null,
    h("dl", { class: "kv", "data-ui": "Compare Sides" },
      h("dt", {}, "A"), h("dd", {}, sides[0]), h("dt", {}, "B"), h("dd", {}, sides[1])),
    h("div", { class: "scroll" }, h("table", { class: "wide rows" },
      h("thead", {}, h("tr", {}, h("th", { scope: "col" }, "Cell"), h("th", { scope: "col" }, "A"),
        h("th", { scope: "col" }, "B"), h("th", { scope: "col", class: "num" }, "Change"),
        h("th", { scope: "col" }, "Outcome"))),
      h("tbody", {}, rows.map((r) => cellRow(r, m, docs))))));
}
// a side in words: every field it picks, or "any rundef" when it picks nothing
const sideWords = (st) => (Object.keys(st).length
  ? Object.keys(st).sort().map((f) => `${sideTitle(f)} ${sideText(f, st[f])}`).join(" · ") : "any rundef");

// ---------- one cell, metric by metric ----------
// The opened cell: every metric either side measured, each with the outcome, the change against the bar and
// each side's reps, then what the two rundefs differ in.
function cellDetail(da, db) {
  const ea = DATA.byFp.get(da.rundef.fingerprint), eb = DATA.byFp.get(db.rundef.fingerprint);
  const c = cellOf(da.rundef.cell);
  const short = c ? rundefShort(c.results) : [];
  const nameOf = (e) => resultLabel(e, c ? short[c.results.findIndex((r) => r.rundef === e.rundef)] : "");
  const ms = metricsOf(da, db, S.m);
  const ra = side(da), rb = side(db);
  const js = ms.map((m) => ({ m, j: judge(ra, rb, m) }));
  return [
    h("section", { class: "block", "data-ui": "Compare Header" },
      h("h2", { "data-ui": "Compare Title" }, c ? c.label : da.rundef.cell),
      h("dl", { class: "kv" },
        h("dt", {}, "A"), h("dd", {}, h("a", { href: resultHref(da.rundef.fingerprint, S.m), target: "_self" }, nameOf(ea))),
        h("dt", {}, "B"), h("dd", {}, h("a", { href: resultHref(db.rundef.fingerprint, S.m), target: "_self" }, nameOf(eb)))),
      h("nav", { class: "back", "data-ui": "Compare Links" },
        c ? h("a", { href: cellHref(c.key, S.m), target: "_self" }, "The cell") : null, c ? " · " : null,
        h("a", { href: overlayHref([da.rundef.fingerprint, db.rundef.fingerprint]), target: "_self" }, "Overlay their series"))),
    h("section", { class: "block", "data-ui": "Compare Panels" },
      classCountsLine(js.map(({ j }) => j.status), { one: "metric", many: "metrics" }),
      h("p", { class: "legend", "data-ui": "Compare Legend" }, scaleKey(),
        h("span", { class: "sw cband" }), js.length && js[0].j.method && js[0].j.method !== "spread bar"
          ? `bar: ${barOf(ms[0] || "server_ops")[0]}%`
          : `bar: the larger of ${barOf(ms[0] || "server_ops")[0]}% and each side's rep spread`,
        h("span", { class: "sw sdband" }), "\u00b11 std dev"),
      h("p", { class: "note", "data-ui": "Method Note" },
        "Each side's reading is the median of every valid rep of that rundef, pooled, and its reps are grouped into "
        + "session units -- one pod in one launch, or the whole launch for a rep that names no unit. The 95% "
        + "interval comes from each side's unit means, their spread within and between units, and a floor on the "
        + "between-unit spread set by the cell's pipeline and io-threads. When both sides record blocks that ran "
        + "the two builds back to back on the same servers, over 2 or more units, the interval is read over the "
        + "block ratios instead (paired). With 2 or more units a side the bar is its relative part, raised to its "
        + "absolute part where that is wider; with fewer it is also raised to the sides' rep spreads. The bar is "
        + "drawn as the band. A comparison is faster or slower when its "
        + "95% interval lies entirely beyond the band, within when the interval lies entirely inside it, and unclear "
        + "when the interval crosses a band edge. Under 2 reps a side is invalid; two results of different cells or "
        + "on different host shapes are not comparable."),
      ms.length ? h("div", { class: "panels" }, js.map(({ m, j }) => metricPanel(j, m, da, db)))
        : h("p", { class: "note", "data-ui": "Empty Note" }, "Neither result measured a metric the other did.")),
    rundefDiffBlock(ea, eb),
  ];
}

function draw(view, docs) {
  const out = document.getElementById("out");
  const { rows, cells, over, picked } = view;
  const m = tabMetric(S.m, DATA.results);
  const read = rows.filter((r) => !r.why);
  const notes = [];
  if (over) notes.push(`${cells} cells match: the first ${ROW_MAX} are read. Narrow the filters to reach the rest.`);
  if (S.c && !rows.some((r) => r.cell.key === S.c && !r.why)) notes.push(`The link's cell ${S.c} is not one the selection reads.`);
  const opened = read.find((r) => r.cell.key === S.c);
  document.getElementById("meta").textContent = `${dataLine()} · ${read.length} of ${cells} `
    + `${cells === 1 ? "cell" : "cells"} read`;
  out.replaceChildren(...[
    noticeBlock(notes),
    tabBar(S.m, (t) => setState({ ...S, m: t })),
    h("p", { class: "note", "data-ui": "Method Note" },
      "The comparison covers every cell the filters match, a row each, B against A in the tab's metric. A side is "
      + "a side of a rundef: its binary, its host, or any declared input. A cell whose rundefs a side does not "
      + "name exactly one of is listed and not read. An outcome opens that cell metric by metric."),
    !S.s ? h("p", { class: "note", "data-ui": "Empty Note" }, "Pick a scenario, then narrow its cells.")
      : !picked ? h("p", { class: "note", "data-ui": "Empty Note" },
        `${cells} ${cells === 1 ? "cell" : "cells"} in view. Pick what each side is: a binary, a host, or any other side of a rundef.`)
        : !rows.length ? h("p", { class: "note", "data-ui": "Empty Note" }, "No cell matches these filters.")
          : rowsTable(rows, m, docs, [sideWords(S.a), sideWords(S.b)]),
    ...(opened ? cellDetail(docs.get(opened.a.rundef), docs.get(opened.b.rundef)) : []),
  ].filter(Boolean));
  out.removeAttribute("aria-busy");
}

function render() {
  const out = document.getElementById("out");
  const view = rowsInView(S);
  filters(S);
  sidePickers(S, cellsMatching(S.s, S.f).filter((c) => c.results.length));
  barControls();
  if (!view.rows.some((r) => !r.why)) {
    draw(view, new Map());
    return Promise.resolve();
  }
  out.setAttribute("aria-busy", "true");
  return rowDocs(view.rows).then((docs) => draw(view, docs), (e) => {
    out.replaceChildren(loadError(e, () => render()));
    out.removeAttribute("aria-busy");
  });
}

start(() => {
  S = parseHash(location.hash);
  const p = render();
  onHashChange(() => { S = parseHash(location.hash); return render(); });
  return p;
});
