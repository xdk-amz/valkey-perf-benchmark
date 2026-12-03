/* The facets of a scenario: the dimensions its cells differ in, derived from each cell's own fields, its scenario
   config and its server settings. Nothing here names a scenario. Used by Scenarios (templates/scenarios.js).
   Needs common.js. */
"use strict";

// ---------- value formats ----------
// A benchmark's access pattern, from the arguments it was given: the generator flag, else uniform.
function accessPattern(v) {
  if (v === undefined) return "not set";
  if (/--zipfian/.test(v)) return "Zipfian";
  if (/--hot-?key/.test(v)) return "Hot key";
  return "Uniform";
}
const onOff = (v) => (v === undefined ? "Off" : /^(yes|1|true)$/i.test(String(v)) ? "On" : "Off");
// the reads and writes a config's read fraction asks for, as percentages: 0.8 is 80 reads to every 20 writes
function readWriteMix(v) {
  if (v === undefined) return "not set";
  const r = Math.round(Number(v) * 100);
  return Number.isFinite(r) ? `${r}/${100 - r}` : String(v);
}
// the commands a cell's command line runs, each once, in the order they appear: "GET {key} | SET {key} {value}"
// is "GET | SET"
function commandVerbs(v) {
  if (v === undefined) return "not set";
  const vs = String(v).split("|").map((p) => p.trim().split(/\s+/)[0].toUpperCase()).filter(Boolean);
  return [...new Set(vs)].join(" | ") || String(v);
}

// The dimensions we have a name for, in the order the page shows them: `leaf` matches the last segment of a
// config or server key (array indices stripped), `path` a cell field's own path. `fmt` makes the value the page
// shows and matches on, `num` sorts those values by their number, `order` lists them, `cmp` compares the raw
// values. Any other key keeps its own name and its raw value.
const FACET_LABELS = [
  { leaf: "benchmark_args", label: "Access pattern", fmt: accessPattern, order: ["Zipfian", "Uniform", "Hot key"] },
  { leaf: "ext-storage-enabled", label: "Tiering", fmt: onOff, order: ["On", "Off"] },
  { leaf: "data_size", label: "Data size", fmt: (v) => `${v} B`, num: true },
  { path: "shape", label: "Shape", fmt: (v) => shapeLabel(v), cmp: shapeOrder },
  { path: "command_line", label: "Command", fmt: commandVerbs },
  { path: "pipeline", label: "Pipeline", num: true },
  { path: "clients", label: "Clients", num: true },
  { path: "mix", label: "Mix" },
  { leaf: "read_fraction", label: "R/W mix", fmt: readWriteMix, num: true },
  { leaf: "cluster-enabled", label: "Cluster mode", fmt: onOff, order: ["On", "Off"] },
  { leaf: "maxmemory-policy", label: "Eviction policy" },
  { leaf: "keyspacelen", label: "Keys", num: true },
  { path: "keyspace", label: "Keys", num: true },
];
// keys that name a cell or describe it in prose: they tell cells apart without grouping them
const FACET_DENY = new Set(["id", "cell", "config", "description", "notes", "test_name", "scenario", "path", "port"]);
const FACET_MAX_VALUES = 24; // a key with more values than this is a cell's name, not a dimension
const FACET_MAX_TEXT = 48; // an unnamed key whose values are longer than this is prose
const FACET_MAX_LINES = 12; // as many lines as a chart stays readable with

const facetLeaf = (key) => key.replace(/\[\d+\]/g, "").split(".").pop();
const facetSpec = (key) => FACET_LABELS.find((s) => (s.path ? s.path === key : s.leaf === facetLeaf(key)));
const facetText = (spec, raw) => (spec && spec.fmt ? spec.fmt(raw) : raw === undefined ? "not set" : String(raw));
// the name an unnamed key takes: its own last segment in words
const facetName = (key) => { const l = facetLeaf(key).replace(/[_-]+/g, " "); return l[0].toUpperCase() + l.slice(1); };
const facetKey = (label) => label.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");

// Every value a cell is measured under, flattened: its own fields, its scenario config's inline config, and the
// server settings it ran with. A cell whose config is a path in the harness has only its own fields.
function cellFacetValues(run, cell) {
  const out = new Map();
  const put = (k, v) => { if (v !== undefined && v !== null && v !== "") out.set(k, typeof v === "string" ? v : String(v)); };
  if (cell.shape) put("shape", shapeKey(cell));
  for (const k of ["command_line", "pipeline", "clients", "mix", "keyspace"]) put(k, cell[k]);
  const cf = cellConfig(run, cell);
  for (const [p, v] of leaves(cf.inline || {})) put(`config.${p}`, v);
  for (const [k, v] of Object.entries(serverConfig(run, cell))) put(`server.${k}`, v);
  return out;
}

// ---------- the dimensions ----------
// items: [{ run, cell }], every cell of the scenario in view. Returns the dimensions its cells differ in, each
// with its values in order and how many cells take each, and the value every cell takes (`at`, by item index).
// A key is a dimension only when it splits cells the dimensions before it leave together, so a key that follows
// from them (the maxmemory a tiering cell's size implies, the clients a pipeline implies) is left out.
function deriveFacets(items) {
  const maps = items.map(({ run, cell }) => cellFacetValues(run, cell));
  const n = maps.length;
  const cands = [];
  for (const key of [...new Set(maps.flatMap((m) => [...m.keys()]))]) {
    if (FACET_DENY.has(facetLeaf(key))) continue;
    const spec = facetSpec(key);
    const raw = maps.map((m) => m.get(key));
    const vals = raw.map((v) => facetText(spec, v));
    const uniq = [...new Set(vals)];
    if (uniq.length < 2 || uniq.length > FACET_MAX_VALUES) continue;
    if (uniq.length === n && n > 2) continue; // one value per cell: a name, not a dimension
    if (!spec && vals.some((v) => v.length > FACET_MAX_TEXT)) continue; // prose
    cands.push({ key, spec, raw, vals, uniq, rank: spec ? FACET_LABELS.indexOf(spec) : FACET_LABELS.length,
      sig: vals.map((v) => uniq.indexOf(v)).join(",") });
  }
  // keys that split the cells the same way are one dimension: the one with a name of its own wins
  const bySig = new Map();
  for (const c of cands.sort((a, b) => a.rank - b.rank || a.key.length - b.key.length || a.key.localeCompare(b.key))) {
    if (!bySig.has(c.sig)) bySig.set(c.sig, c);
  }
  const facets = [], taken = new Set();
  let part = maps.map(() => "");
  for (const c of [...bySig.values()].sort((a, b) => a.rank - b.rank || a.key.localeCompare(b.key))) {
    const next = part.map((p, i) => `${p}\u0001${c.vals[i]}`);
    if (new Set(next).size <= new Set(part).size) continue; // follows from the dimensions already kept
    part = next;
    const label = c.spec ? c.spec.label : facetName(c.key);
    let key = facetKey(label) || "dimension";
    while (taken.has(key)) key += "-x";
    taken.add(key);
    const values = c.uniq.map((v) => ({ value: v, raw: c.raw[c.vals.indexOf(v)], n: c.vals.filter((x) => x === v).length }));
    facets.push({ key, label, path: c.key, values: values.sort(facetValueOrder(c.spec)), at: c.vals });
  }
  // cells no dimension tells apart share a line label, so the page names those by their cell id
  const groups = new Map();
  part.forEach((p, i) => groups.set(p, [...(groups.get(p) || []), i]));
  return { facets, byId: !facets.length, shared: [...groups.values()].filter((g) => g.length > 1) };
}
// a dimension's values in the order its name asks for: a listed order, by number, by the raw values, else by name
function facetValueOrder(spec) {
  if (spec && spec.order) return (a, b) => spec.order.indexOf(a.value) - spec.order.indexOf(b.value) || a.value.localeCompare(b.value);
  if (spec && spec.num) return (a, b) => Number(a.raw) - Number(b.raw);
  if (spec && spec.cmp) return (a, b) => spec.cmp(a.raw, b.raw);
  return (a, b) => a.value.localeCompare(b.value, "en", { numeric: true });
}

// ---------- matching ----------
// OR within a dimension, AND across them; a dimension with nothing ticked does not filter.
const facetHit = (facets, sel, i) => facets.every((f) => !(sel[f.key] || []).length || sel[f.key].includes(f.at[i]));
// the values a cell differs in, as its line's name: "Uniform · tiering on · 1024 B". A value that does not say
// what it is on its own (On, Off) carries its dimension's name.
const facetValueName = (f, v) => (/^([\d.]+|on|off|yes|no|none)$/i.test(v) ? `${f.label.toLowerCase()} ${v.toLowerCase()}` : v);
const facetLabelOf = (facets, i) => facets.map((f) => facetValueName(f, f.at[i])).join(" \u00b7 ");

// ---------- the URL ----------
// A ticked value is one f.<dimension>=<value>, so a link carries the whole selection.
function parseFacetSel(q) {
  const sel = {};
  for (const [k, v] of q) if (k.startsWith("f.") && k.length > 2) (sel[k.slice(2)] ||= []).push(v);
  for (const k of Object.keys(sel)) sel[k] = [...new Set(sel[k])];
  return sel;
}
const facetSelParams = (sel) => Object.keys(sel).flatMap((k) => sel[k].map((v) => [`f.${k}`, v]));
// the selection with the dimensions and values these cells do not have dropped
function cleanFacetSel(sel, facets) {
  const out = {};
  for (const f of facets) {
    const vs = f.values.filter((v) => (sel[f.key] || []).includes(v.value)).map((v) => v.value);
    if (vs.length) out[f.key] = vs;
  }
  return out;
}
