/* Result: every rep of one rundef, pooled. The median per metric with each rep drawn as the spread behind it,
   the reps with their times and data sets, their per-second series, the rerun command, and the rundef's binary,
   host and inputs. Needs common.js, series.js and web/model.js.
   URL: #r=<rundef fingerprint>&m=<tab>&off=<series not drawn>&hide=<reps not drawn> */
"use strict";

let S = { r: null, m: "tps", off: new Set(), hide: new Set() };

function parseHash(hash) {
  const p = new URLSearchParams((hash || "").replace(/^#/, ""));
  return { r: p.get("r") || null, m: parseTab(p),
    off: new Set((p.get("off") || "").split(",").filter(Boolean)),
    hide: new Set((p.get("hide") || "").split(",").filter(Boolean)) };
}
function toHash(st) {
  const p = new URLSearchParams();
  if (st.r) p.set("r", st.r);
  if (st.m && st.m !== "tps") p.set("m", st.m);
  if (st.off.size) p.set("off", [...st.off].join(","));
  if (st.hide.size) p.set("hide", [...st.hide].join(","));
  return `#${p}`;
}
const setState = (next) => { S = next; location.hash = toHash(S); return render(); };

// the result a hash names, or the first published one
function resultInView(st) {
  const e = st.r ? DATA.byFp.get(st.r) : null;
  if (e) return { entry: e, notes: [] };
  return { entry: DATA.results[0] || null,
    notes: st.r ? [`The link's result ${st.r} is not in the published data.`] : [] };
}

// the pooled reading per metric, each with every rep drawn behind it
function readings(doc) {
  const ms = Object.keys(modelResult(doc.reps || []).metrics).sort(metricOrder);
  if (!ms.length) return h("p", { class: "note", "data-ui": "Empty Note" }, `Nothing was measured: ${doc.missing || "no valid rep"}.`);
  return h("div", { class: "panels" }, ms.map((m) => {
    const v = metricView(doc, m);
    return h("figure", { class: "panel", "data-ui": "Reading", "data-ui-of": m },
      h("figcaption", {}, mlabel(m)),
      h("div", { class: "big" }, v.value == null ? "not measured" : exact(v.value, munit(m))),
      h("div", { class: "sub" }, `median of ${v.n} ${v.n === 1 ? "rep" : "reps"}`
        + (v.spread && v.spread.cv != null ? ` · CV ${+(v.spread.cv * 100).toFixed(2)}%` : "")
        + (v.spread ? ` · ${exact(v.spread.min, munit(m))} to ${exact(v.spread.max, munit(m))}` : "")),
      strip(v));
  }));
}

// the series sidebar: a checkbox per series the result has, and one per rep whose line is drawn
function sidebar(doc) {
  const box = document.getElementById("metrics");
  const ids = seriesIds([doc]);
  if (!ids.length) {
    box.replaceChildren(h("p", { class: "note", "data-ui": "Empty Note" }, "This result has no per-second series."));
    return;
  }
  const reps = doc.reps.filter((r) => r.series);
  box.replaceChildren(
    h("h2", { "data-ui": "Series Sidebar Title" }, "Series"),
    ...seriesPicks(ids, S.off, (next) => setState({ ...S, off: next })),
    h("fieldset", { "data-ui": "Series Group", "data-ui-of": "Reps" }, h("legend", {}, "Reps drawn"),
      reps.map((r) => h("label", {}, h("input", { type: "checkbox", checked: !S.hide.has(String(r.rep)),
        onchange: (e) => { const n = new Set(S.hide); e.target.checked ? n.delete(String(r.rep)) : n.add(String(r.rep)); setState({ ...S, hide: n }); } }),
      `rep ${r.rep}`)))
  );
}

// the charts: the result with the reps the reader left on, so hiding a rep changes the lines and not the reading
const drawnDoc = (doc) => ({ ...doc, reps: doc.reps.filter((r) => !S.hide.has(String(r.rep))) });
function charts(doc) {
  const ids = seriesIds([doc]).filter((id) => !S.off.has(id));
  if (!ids.length) return h("p", { class: "note", "data-ui": "Empty Note" }, "No per-second series is drawn.");
  const shown = drawnDoc(doc);
  return h("div", {}, h("p", { class: "note", "data-ui": "Series Note" }, SERIES_NOTE),
    resultCharts({ ...shown, reps: shown.reps.filter((r) => r.series) }));
}

// what this result is: its cell, its binary, its host and its own non-identity inputs
function header(doc, entry) {
  const c = cellOf(doc.rundef.cell) || { key: doc.rundef.cell, label: doc.cell ? doc.cell.label : doc.rundef.cell, scenario: (doc.cell || {}).scenario, results: [] };
  const siblings = c.results.filter((r) => r.rundef !== doc.rundef.fingerprint);
  const short = rundefShort(c.results);
  const mine = c.results.findIndex((r) => r.rundef === doc.rundef.fingerprint);
  return h("section", { class: "block", "data-ui": "Result Header" },
    h("h2", { "data-ui": "Result Title" }, c.label || c.key),
    h("p", { class: "sub", "data-ui": "Result Subtitle" }, resultLabel({ binary: doc.rundef.binary, host: doc.rundef.host }, mine >= 0 ? short[mine] : "")),
    h("dl", { class: "kv" },
      h("dt", {}, "Cell"), h("dd", {}, h("a", { href: cellHref(c.key, S.m), target: "_self" }, c.label || c.key),
        c.results.length > 1 ? ` · ${c.results.length} rundefs` : null),
      h("dt", {}, "Reps"), h("dd", {}, `${doc.reps.length}`,
        (modelResult(doc.reps).data_sets || []).length ? ` · ${modelResult(doc.reps).data_sets.join(", ")}` : ""),
      h("dt", {}, "Rundef"), h("dd", {}, h("code", { class: "mono", title: doc.rundef.fingerprint }, doc.rundef.fingerprint.slice(0, 16)))),
    h("div", { class: "fps" },
      keyLine("Binary", doc.rundef.binary, () => blobGroups(doc).filter((g) => g.group === "Binary")),
      keyLine("Host", doc.rundef.host, () => blobGroups(doc).filter((g) => g.group.startsWith("Host"))),
      keyLine("Inputs", doc.rundef.inputs.config || doc.rundef.fingerprint.slice(0, 12), () => blobGroups(doc).filter((g) => g.group === "Inputs"))),
    siblings.length ? h("nav", { class: "back", "data-ui": "Result Links" }, "Compare with ",
      siblings.map((r, i) => [i ? " · " : null, h("a", { href: compareHref(doc.rundef.fingerprint, r.rundef, S.m), target: "_self" },
        resultLabel(r, short[c.results.indexOf(r)]))]),
      " · ", h("a", { href: overlayHref([doc.rundef.fingerprint, siblings[0].rundef]), target: "_self" }, "Overlay")) : null);
}

function draw(doc, entry, notes) {
  const out = document.getElementById("out");
  const ms = Object.keys(modelResult(doc.reps || []).metrics).sort(metricOrder);
  document.getElementById("meta").textContent = `${dataLine()} · this result holds ${doc.reps.length} ${doc.reps.length === 1 ? "rep" : "reps"}`;
  sidebar(doc);
  out.replaceChildren(...[
    noticeBlock(notes),
    tabBar(S.m, (t) => setState({ ...S, m: t })),
    header(doc, entry),
    h("section", { class: "block", "data-ui": "Result Readings" }, h("h2", {}, "Readings"), readings(doc)),
    repsTable(doc.reps, ms),
    h("section", { class: "block", "data-ui": "Result Series" }, h("h2", {}, "Per-second series"), charts(doc)),
    h("section", { class: "block", "data-ui": "Result Rerun" }, h("h2", {}, "Rerun"), reproBlock(doc)),
  ].filter(Boolean));
  out.removeAttribute("aria-busy");
}

function render() {
  const out = document.getElementById("out");
  const { entry, notes } = resultInView(S);
  if (!entry) {
    document.getElementById("meta").textContent = dataLine();
    out.replaceChildren(noticeBlock(notes) || h("p", { class: "note", "data-ui": "Empty Note" }, "No result is published yet."));
    return Promise.resolve();
  }
  out.setAttribute("aria-busy", "true");
  return getSeries(entry.rundef).then((doc) => draw(doc, entry, notes), (e) => {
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
