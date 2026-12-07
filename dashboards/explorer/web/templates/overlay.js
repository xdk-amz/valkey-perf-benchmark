/* Overlay: the per-second series of several results on one set of charts, a line per result. Reached from a
   Result and from Compare, and a picker adds another result. Needs common.js, series.js and web/model.js.
   URL: #r=<rundef fingerprint>&r=<...>&off=<series not drawn>&hide=<results not drawn> */
"use strict";

// r: the results, in the order they were added; off: the series not shown; hide: results whose line is off
let S = null;
let lastHash = "";

function parseHash(hash) {
  const q = new URLSearchParams((hash || "").replace(/^#/, ""));
  const r = [...new Set(q.getAll("r").filter(Boolean))];
  return { r, off: new Set((q.get("off") || "").split(",").filter(Boolean)),
    hide: new Set(q.getAll("hide").filter((k) => r.includes(k))) };
}
function toHash(st) {
  const q = new URLSearchParams(st.r.map((k) => ["r", k]));
  if (st.off.size) q.set("off", [...st.off].join(","));
  for (const k of st.hide) q.append("hide", k);
  return `#${q}`;
}
function commit() {
  const hsh = toHash(S);
  if (hsh !== location.hash) { lastHash = hsh; location.hash = hsh; }
  return render();
}

// each result of the URL with its colour and label; one not in the index says so
async function resultsOf(fps) {
  return Promise.all(fps.map(async (fp, i) => {
    const e = DATA.byFp.get(fp);
    const c = e ? cellOf(e.cell) : null;
    const short = c ? rundefShort(c.results) : [];
    const label = e ? `${c ? c.label + " · " : ""}${resultLabel(e, c ? short[c.results.findIndex((r) => r.rundef === fp)] : "")}` : fp.slice(0, 12);
    const out = { key: fp, color: LINE_COLORS[i % LINE_COLORS.length], label, entry: e, cell: c };
    if (!e) return { ...out, missing: "result not published" };
    const doc = await getSeries(fp);
    return { ...out, doc };
  }));
}

// a chip per result: its label links to the Result view, and a button takes it off the page
function chips(cs) {
  return cs.map((c) => {
    const on = !S.hide.has(c.key);
    const body = [c.entry ? h("a", { href: resultHref(c.key), target: "_self" }, c.label) : h("span", { class: "mono" }, c.key.slice(0, 12)),
      c.entry ? h("span", { class: "sub" }, ` ${c.entry.reps} ${c.entry.reps === 1 ? "rep" : "reps"}`) : null];
    return resultChip(c, on, () => { on ? S.hide.add(c.key) : S.hide.delete(c.key); commit(); }, body,
      h("button", { type: "button", class: "remove", "aria-label": `Remove ${c.label}`,
        onclick: () => { S.r = S.r.filter((k) => k !== c.key); S.hide.delete(c.key); commit(); } }, "\u00d7"));
  });
}

let picker = null;
function renderPicker() {
  picker.set(S.r[S.r.length - 1] || null);
}

async function render() {
  const out = document.getElementById("out"), want = toHash(S);
  out.setAttribute("aria-busy", "true");
  let cs;
  try {
    cs = await resultsOf(S.r);
  } catch (e) {
    out.removeAttribute("aria-busy");
    out.replaceChildren(loadError(e, render));
    return;
  }
  if (toHash(S) !== want) return; // a newer state is rendering
  out.removeAttribute("aria-busy");
  document.getElementById("chips").replaceChildren(...chips(cs));
  const drawn = cs.filter((c) => c.doc);
  const shown = drawn.filter((c) => !S.hide.has(c.key));
  const ids = seriesIds(drawn.map((c) => c.doc));
  document.getElementById("metrics").replaceChildren(
    h("h2", { "data-ui": "Series Sidebar Title" }, "Series"),
    ...seriesPicks(ids, S.off, (off) => { S.off = off; commit(); }));
  renderPicker();
  if (!cs.length) {
    out.replaceChildren(h("p", { "data-ui": "Empty Note" }, "No result yet. Pick one above, or open an overlay from a result or from Compare."));
    return;
  }
  out.replaceChildren(...[h("p", { class: "note", "data-ui": "Series Note" }, LINES_NOTE),
    resultCards(shown), resultTimeCharts(shown, ids, S.off)].filter(Boolean));
}

function wire() {
  picker = resultPicker(document.getElementById("pick-result"), null, (fp) => {
    if (fp && !S.r.includes(fp)) S.r.push(fp);
    commit();
  });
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
  document.getElementById("meta").textContent = dataLine();
  wire();
  return render();
});
