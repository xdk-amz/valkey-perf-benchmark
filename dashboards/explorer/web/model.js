// The benchmark model for the pages: cell, rundef, result, comparison. dashboards/explorer/model.py holds the
// same functions for the writer, the check and the converter, and tests/test_model.py checks the two agree
// hash for hash and value for value. Nothing here touches the DOM or the network.
//
// cell    a scenario and the values of the identity fields that scenario declares (model-fields.json
//         cell_identity). A setting off that list never splits a cell, so tiering on and tiering off are one
//         cell. Its key is 12 hex of the sha256 of its canonical JSON.
// rundef  a cell, a binary, a host and the declared non-identity inputs; its fingerprint is 64 hex over those.
// result  every rep of one rundef, pooled: per metric the median, min, max, cv and the rep spread.
// comparison  two results of one cell: the change and the bar from compareValues and modelBarBand, the 95%
//         interval around the change from modelInterval, and the class from modelClassify, the only thing
//         that says faster, slower, within or unclear.
"use strict";

const MODEL_SPEC_SCHEMA = "vpb-model-fields/1";
const RESULT_SCHEMA = "vpb-result/2";
const KEY_HEX = 12;
// the absolute part of a throughput bar: the lower of ABS_OPS ops/s and this share of A
const ABS_REL = 0.01;
const ABS_OPS = 5000;
// every class a comparison can read as. There is no fifth and no alias: a comparison whose interval crosses a
// bar edge is "unclear".
const MODEL_CLASSES = ["faster", "slower", "within", "unclear"];
// the rep field the session units are grouped by, and the one it falls back to for a rep with no unit
const SESSION_FIELD = "unit";
const SESSION_FALLBACK = "data_set";
const CI_LEVEL = 0.95;
const CI_NU0 = 3;
// The session floor F per operating point, in per cent: the median per-cell between-session SD measured from
// the stored single-build results. Keys "p<pipeline>-iot<io threads>", the operating point a cell names.
const CI_FLOORS = {
  "p1-iot1": 0.3, "p1-iot2": 0.79, "p1-iot4": 0.79, "p1-iot8": 2.12,
  "p1-iot16": 1.68, "p1-iot32": 1.68, "p1-iot64": 1.68,
  "p16-iot1": 0.1, "p16-iot2": 0.14, "p16-iot4": 0.14, "p16-iot8": 0.14,
  "p16-iot16": 0.14, "p16-iot32": 0.14, "p16-iot64": 0.14,
  "p64-iot1": 0.05, "p64-iot2": 0.05, "p64-iot4": 0.05, "p64-iot8": 0.05,
  "p64-iot16": 0.05, "p64-iot32": 0.05, "p64-iot64": 0.05,
};
// the family whose spread differs: 16 KiB and 128 KiB values at pipeline 1 with 8 or more io-threads
const CI_LARGE_VALUE = ["size16384", "size131072"];
const CI_MIN_FLOOR = 0.05; // no floor below this
const CI_DEFAULT_FLOOR = 2.12; // an operating point the table lacks takes the largest floor
// the 0.975 quantile of the standard normal, which an infinite df falls back to
const CI_NORMAL_975 = 1.959963984540054;
// reps carry these; everything else on a rep is a metric value
const MODEL_REP_KEYS = new Set(["rep", "t", "ok", "why", "data_set", "unit", "pair", "series", "series_match"]);
// the rep field that ties a rep to the other build's rep of the same block, in the same session unit
const PAIR_FIELD = "pair";
// session units a side needs before its class is read off the interval against the bar itself (SPEC.md
// section 1); with fewer, the bar is widened by the rep spreads
const CI_MIN_SESSIONS = 2;
// shortcut: a float is hashed as its shortest decimal, which Python and JS spell alike only below 1e16; a
// larger or non-finite identity value is refused rather than hashed two ways.
const FLOAT_MAX = 1e16;

// ---------- sha256, so a key is the same hex here and in Python ----------
// Synchronous and dependency-free: crypto.subtle is a promise and a key is read inside rendering.
const K256 = [
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];
function sha256Hex(text) {
  const bytes = new TextEncoder().encode(text);
  const len = bytes.length;
  const withPad = ((len + 9 + 63) >> 6) << 6;
  const m = new Uint8Array(withPad);
  m.set(bytes);
  m[len] = 0x80;
  const bits = len * 8;
  new DataView(m.buffer).setUint32(withPad - 4, bits >>> 0);
  new DataView(m.buffer).setUint32(withPad - 8, Math.floor(bits / 2 ** 32));
  const h = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
  const w = new Uint32Array(64);
  const rot = (x, n) => (x >>> n) | (x << (32 - n));
  for (let i = 0; i < withPad; i += 64) {
    const v = new DataView(m.buffer, i, 64);
    for (let t = 0; t < 16; t++) w[t] = v.getUint32(t * 4);
    for (let t = 16; t < 64; t++) {
      const s0 = rot(w[t - 15], 7) ^ rot(w[t - 15], 18) ^ (w[t - 15] >>> 3);
      const s1 = rot(w[t - 2], 17) ^ rot(w[t - 2], 19) ^ (w[t - 2] >>> 10);
      w[t] = (w[t - 16] + s0 + w[t - 7] + s1) >>> 0;
    }
    let [a, b, c, d, e, f, g, hh] = h;
    for (let t = 0; t < 64; t++) {
      const S1 = rot(e, 6) ^ rot(e, 11) ^ rot(e, 25);
      const ch = (e & f) ^ (~e & g);
      const t1 = (hh + S1 + ch + K256[t] + w[t]) >>> 0;
      const S0 = rot(a, 2) ^ rot(a, 13) ^ rot(a, 22);
      const mj = (a & b) ^ (a & c) ^ (b & c);
      const t2 = (S0 + mj) >>> 0;
      hh = g; g = f; f = e; e = (d + t1) >>> 0;
      d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    const n = [a, b, c, d, e, f, g, hh];
    for (let t = 0; t < 8; t++) h[t] = (h[t] + n[t]) >>> 0;
  }
  return h.map((x) => x.toString(16).padStart(8, "0")).join("");
}

// ---------- canonical JSON and keys ----------
// A value as it is hashed: a float becomes its shortest decimal string, so Python and JS hash one spelling.
function modelScalar(v) {
  if (v === null || typeof v === "string" || typeof v === "boolean") return v;
  if (typeof v === "number") {
    if (!Number.isFinite(v) || Math.abs(v) >= FLOAT_MAX)
      throw new Error(`${v} cannot be hashed the same way in Python and JS`);
    return Number.isInteger(v) ? v : String(v);
  }
  throw new Error(`${typeof v} is not a value the model hashes`);
}
function modelNorm(v) {
  if (Array.isArray(v)) return v.map(modelNorm);
  if (v && typeof v === "object") {
    const out = {};
    for (const k of Object.keys(v)) out[String(k)] = modelNorm(v[k]);
    return out;
  }
  return modelScalar(v);
}
// keys sorted, no whitespace, UTF-8; floats as their shortest decimal string
function canonical(value) {
  const walk = (v) => {
    if (Array.isArray(v)) return `[${v.map(walk).join(",")}]`;
    if (v && typeof v === "object") {
      return `{${Object.keys(v).sort().map((k) => `${JSON.stringify(k)}:${walk(v[k])}`).join(",")}}`;
    }
    return JSON.stringify(v);
  };
  return walk(modelNorm(value));
}
// sha256 of the canonical JSON of value, the first hexDigits of it (0: all of it)
const modelKey = (value, hexDigits = KEY_HEX) => {
  const h = sha256Hex(canonical(value));
  return hexDigits ? h.slice(0, hexDigits) : h;
};

// ---------- cell ----------
// the identity fields a scenario declares; the default list for a scenario that declares none
function fieldsFor(scenario, spec) {
  const rows = spec.cell_identity;
  return (rows[scenario] || rows.default).fields.slice();
}
const atPath = (src, path) => path.split(".").reduce((v, k) => (v && typeof v === "object" ? v[k] : undefined), src);
// The scenario's identity fields, each the first of its paths that a source answers, else null. sources is
// {source name: object} -- the names the paths are rooted at (cell, config, setup, server_config,
// fingerprint). fields narrows the list, which is how a converted scenario drops a field its data records
// for only some of its cells.
function identity(scenario, sources, spec, fields) {
  const paths = {};
  for (const f of spec.identity_fields) paths[f.field] = f.paths;
  const want = fields || fieldsFor(scenario, spec);
  const out = {};
  for (const f of want) {
    if (!paths[f]) throw new Error(`${f} is not an identity field of ${MODEL_SPEC_SCHEMA}`);
    let v = null;
    for (const p of paths[f]) {
      const i = p.indexOf(".");
      const got = atPath(sources[p.slice(0, i)], p.slice(i + 1));
      if (got !== undefined && got !== null) { v = got; break; }
    }
    out[f] = v;
  }
  return out;
}
const cellKey = (scenario, ident) => modelKey({ scenario, identity: ident });
const makeCell = (scenario, ident) => ({ scenario, identity: ident, key: cellKey(scenario, ident) });

// ---------- binary ----------
// What makes a binary the binary it is: the commit it was built from and the build config it was built with
// (model-fields.json binary_identity). The rest of a binary file is recorded data -- when the build was made,
// what it hashed to, the version it reports -- and never splits one build into two.
function binaryIdentity(binary, spec) {
  const out = {};
  for (const f of spec.binary_identity) out[f] = binary[f] === undefined ? null : binary[f];
  return out;
}
const binaryKey = (binary, spec) => modelKey(binaryIdentity(binary, spec));
const blobKey = (kind, value, spec) => (kind === "binary" ? binaryKey(value, spec) : modelKey(value));

// ---------- rundef ----------
const fingerprintOf = (cell, binary, host, inputs, spec) =>
  modelKey({ cell, binary: binaryKey(binary, spec), host: modelKey(host), inputs }, 0);
const makeRundef = (cell, binary, host, inputs, spec) => ({
  cell, binary: binaryKey(binary, spec), host: modelKey(host), inputs,
  fingerprint: fingerprintOf(cell, binary, host, inputs, spec),
});
// the one thing a comparison is split by: the server's and the client's instance type
const hostShape = (host) => [(host.server || {}).instance_type, (host.client || {}).instance_type];

// ---------- result ----------
const modelNum = (v) => (v == null ? null : Number(Number(v).toPrecision(6)));
const modelRepMetrics = (rep) => {
  const out = {};
  for (const k of Object.keys(rep)) if (!MODEL_REP_KEYS.has(k)) out[k] = rep[k];
  return out;
};
// a rep that measured something: it did not fail and it carries a metric value
const modelValid = (rep) =>
  rep.ok !== false && Object.values(modelRepMetrics(rep)).some((v) => v != null);
function modelMedian(values) {
  const vs = values.slice().sort((x, y) => x - y);
  if (!vs.length) return null;
  const n = vs.length;
  return n % 2 ? vs[(n - 1) / 2] : (vs[n / 2 - 1] + vs[n / 2]) / 2;
}
// a side's rep-to-rep spread in one metric: (max - min) / median
function repSpread(values) {
  const m = modelMedian(values);
  return m ? (Math.max(...values) - Math.min(...values)) / m : 0;
}
function modelStats(values) {
  const m = modelMedian(values);
  const lo = Math.min(...values), hi = Math.max(...values);
  const mean = values.reduce((a, b) => a + b, 0) / values.length;
  // reps that all read the same are not 1e-16 apart: a mean carries a rounding residue, and squaring it turns
  // no variation into a cv of 2e-16, which is neither true nor what model.py stores
  const varr = lo === hi ? 0 : values.reduce((a, b) => a + (b - mean) * (b - mean), 0) / values.length;
  const cv = values.length > 1 && mean ? Math.sqrt(varr) / mean : null;
  return { n: values.length, median: modelNum(m), min: modelNum(lo),
    max: modelNum(hi), cv: modelNum(cv), spread_pct: modelNum(repSpread(values) * 100) };
}
// Every rep of one rundef, pooled: per metric the pooled stats over the reps that measured it. Nothing here
// splits the reps: a rerun's reps join the ones they re-measured, and the data set each rep was published in
// is the rep's own field, not a grouping.
function modelResult(reps, missing) {
  const good = reps.filter(modelValid);
  const names = [];
  for (const r of good)
    for (const [k, v] of Object.entries(modelRepMetrics(r))) if (v != null && !names.includes(k)) names.push(k);
  const metrics = {};
  for (const m of names) {
    const vs = good.filter((r) => r[m] != null).map((r) => r[m]);
    if (vs.length) metrics[m] = modelStats(vs);
  }
  const why = (reps.find((r) => r.why) || {}).why || null;
  return { reps: reps.length, valid: good.length, metrics,
    missing: Object.keys(metrics).length ? null : missing || why || "no valid rep",
    data_sets: [...new Set(reps.map((r) => r.data_set).filter(Boolean))].sort() };
}
// one metric's values over the reps that measured it, which the comparison reads
const modelValues = (reps, metric) =>
  reps.filter((r) => modelValid(r) && r[metric] != null).map((r) => r[metric]);

// ---------- comparison ----------
const modelRound = (x, d) => Math.round(x * 10 ** d) / 10 ** d;
// Two sides' pooled rep values: each median, the change between them and the bar to read it against.
// "missing" under 2 reps a side. The bar is unchanged from the medians rule -- the relative part widened by
// each side's rep spread, plus the absolute part -- and no class is decided here: that is modelClassify over
// modelBarBand and modelInterval.
function compareValues(av, bv, { relPct = 2, absPart = 5000, absKind = "ops" } = {}) {
  const n = Math.min(av.length, bv.length);
  if (n < 2) return { class: "missing", pairs: n };
  const ma = modelMedian(av), mb = modelMedian(bv), sa = repSpread(av), sb = repSpread(bv);
  const bar = modelRound(Math.max(relPct / 100, sa, Math.min(sb, 2 * sa)), 12);
  const change = ma ? mb / ma - 1 : 0, diff = mb - ma;
  const gap = absKind === "ops" ? Math.min(absPart, ABS_REL * ma) : absPart;
  return { change_pct: modelRound(change * 100, 4), change, diff, bar_pct: modelRound(bar * 100, 4),
    bar, gap, spread_pct: modelRound(sa * 100, 4), b_spread_pct: modelRound(sb * 100, 4), pairs: n,
    a: ma, b: mb };
}
// One compareValues reading's bar as a band on the change scale, in per cent: [-b, +b]. The band is the whole
// bar: the relative part the medians rule already computed, raised to the absolute part where that is the
// wider of the two, so a change inside the band is a change the bar does not read. The bar's own size does
// not change here.
// relPct replaces the relative part with the bar's own, not widened by the rep spreads: the bar a comparison
// over session units reads (SPEC.md section 1).
function modelBarBand(c, relPct = null) {
  const rel = relPct == null ? c.bar * 100 : Number(relPct);
  const absRel = c.a ? (100 * c.gap) / Math.abs(c.a) : 0;
  const b = modelRound(Math.max(rel, absRel), 12);
  return [-b, b];
}
// One side's values in one metric, grouped by the session unit each rep was measured in. The CI the class
// reads needs between-session variance, so a side is its session units, not one pool. SESSION_FIELD is the
// only place the grouping is named: a rep carries no pod or launch id of its own, and data_set -- one
// published launch -- is the finest grouping a stored result has.
function modelSessions(reps, metric) {
  const out = new Map();
  for (const r of reps)
    if (modelValid(r) && r[metric] != null) {
      const k = String(r[SESSION_FIELD] || r[SESSION_FALLBACK] || "");
      out.set(k, (out.get(k) || []).concat(r[metric]));
    }
  return out;
}
// B over A in one metric, block by block, grouped by session unit: a Map unit -> [b / a, ...]. A block is the
// pair id two reps of one session unit share, one on each side (PAIR_FIELD). Empty unless both sides record
// pairs, and empty when a pair names two reps on one side. Blocks are taken in (unit, pair) order.
function modelPairs(aReps, bReps, metric) {
  const by = (reps) => {
    const out = new Map();
    for (const r of reps) {
      if (!modelValid(r) || r[metric] == null || r[PAIR_FIELD] == null) continue;
      const u = String(r[SESSION_FIELD] || r[SESSION_FALLBACK] || ""), p = String(r[PAIR_FIELD]);
      const k = JSON.stringify([u, p]);
      if (out.has(k)) return null;
      out.set(k, { u, p, v: r[metric] });
    }
    return out;
  };
  const a = by(aReps), b = by(bReps);
  const out = new Map();
  if (!a || !b || !a.size || !b.size) return out;
  const keys = [...a.keys()].filter((k) => b.has(k)).map((k) => a.get(k))
    .sort((x, y) => (x.u < y.u ? -1 : x.u > y.u ? 1 : x.p < y.p ? -1 : x.p > y.p ? 1 : 0));
  for (const { u, p } of keys) {
    const k = JSON.stringify([u, p]), av = a.get(k).v, bv = b.get(k).v;
    if (av > 0 && bv > 0) out.set(u, (out.get(u) || []).concat(bv / av));
  }
  return out;
}
// ---------- the interval ----------
// The confidence interval of one cell, ported from the measurement-confidence spec's own reference module.
// Every sum is taken left to right here and in model.py, so the two languages read one value.

// continued fraction of the regularized incomplete beta (Lentz)
function ciBetacf(a, b, x) {
  const tiny = 1e-300, qab = a + b, qap = a + 1, qam = a - 1;
  let c = 1, d = 1 - (qab * x) / qap;
  d = 1 / (Math.abs(d) > tiny ? d : tiny);
  let h = d;
  for (let m = 1; m < 300; m++) {
    const m2 = 2 * m;
    let aa = (m * (b - m) * x) / ((qam + m2) * (a + m2));
    d = 1 + aa * d;
    d = 1 / (Math.abs(d) > tiny ? d : tiny);
    c = 1 + aa / c;
    c = Math.abs(c) > tiny ? c : tiny;
    h *= d * c;
    aa = (-(a + m) * (qab + m) * x) / ((a + m2) * (qap + m2));
    d = 1 + aa * d;
    d = 1 / (Math.abs(d) > tiny ? d : tiny);
    c = 1 + aa / c;
    c = Math.abs(c) > tiny ? c : tiny;
    const de = d * c;
    h *= de;
    if (Math.abs(de - 1) < 1e-14) break;
  }
  return h;
}
// log of the gamma function (Lanczos), to the same precision Python's math.lgamma gives here
function ciLgamma(z) {
  const g = [676.5203681218851, -1259.1392167224028, 771.32342877765313, -176.61502916214059,
    12.507343278686905, -0.13857109526572012, 9.9843695780195716e-6, 1.5056327351493116e-7];
  if (z < 0.5) return Math.log(Math.PI / Math.sin(Math.PI * z)) - ciLgamma(1 - z);
  z -= 1;
  let x = 0.99999999999980993;
  for (let i = 0; i < g.length; i++) x += g[i] / (z + i + 1);
  const t = z + g.length - 0.5;
  return 0.5 * Math.log(2 * Math.PI) + (z + 0.5) * Math.log(t) - t + Math.log(x);
}
function ciIbeta(a, b, x) {
  if (x <= 0) return 0;
  if (x >= 1) return 1;
  const lb = ciLgamma(a + b) - ciLgamma(a) - ciLgamma(b) + a * Math.log(x) + b * Math.log1p(-x);
  if (x < (a + 1) / (a + b + 2)) return (Math.exp(lb) * ciBetacf(a, b, x)) / a;
  return 1 - (Math.exp(lb) * ciBetacf(b, a, 1 - x)) / b;
}
// P(T <= t) for Student's t with df > 0 degrees of freedom; df need not be an integer
function tCdf(t, df) {
  const tail = 0.5 * ciIbeta(df / 2, 0.5, df / (df + t * t));
  return t > 0 ? 1 - tail : tail;
}
// the p quantile of Student's t, p in (0.5, 1), by bisection on tCdf
function tQuantile(p, df) {
  if (!(p > 0.5 && p < 1) || !(df > 0)) throw new Error("tQuantile needs 0.5 < p < 1 and df > 0");
  let lo = 0, hi = 1;
  while (tCdf(hi, df) < p) hi *= 2;
  for (let i = 0; i < 200; i++) {
    const mid = (lo + hi) / 2;
    if (tCdf(mid, df) < p) lo = mid;
    else hi = mid;
    if (hi - lo < 1e-12) break;
  }
  return (lo + hi) / 2;
}
// The session floor F, in per cent, of the operating point op names ("p<N>-iot<M>", or a cell id ending in
// it, with the value size in front for the large-value family).
function floorFor(op) {
  op = op || "";
  let k = op;
  const i = k.lastIndexOf("-p");
  if (i >= 0 && !k.startsWith("p")) k = k.slice(i + 1);
  if (k.startsWith("p1-") && k !== "p1-iot1" && k !== "p1-iot2" && k !== "p1-iot4"
    && CI_LARGE_VALUE.some((f) => op.includes(f))) return CI_MIN_FLOOR;
  return Math.max(CI_MIN_FLOOR, CI_FLOORS[k] === undefined ? CI_DEFAULT_FLOOR : CI_FLOORS[k]);
}
// The operating point a cell's identity names, as floorFor reads it: its pipeline and its io-threads, with
// its value size in front, so the large-value family is told from the rest. A cell that names neither
// pipeline nor io-threads has no operating point and takes the largest floor.
function operatingPoint(ident) {
  const i = ident || {};
  if (typeof i.pipeline !== "number" || typeof i.io_threads !== "number") return "";
  const head = typeof i.data_size === "number" ? `size${Math.trunc(i.data_size)}-` : "";
  return `${head}p${Math.trunc(i.pipeline)}-iot${Math.trunc(i.io_threads)}`;
}
// one side's units as arrays of values, from a Map (modelSessions) or a plain object
const ciUnits = (units) =>
  (units instanceof Map ? [...units.values()] : Object.values(units || {}));
// One side of one cell as the interval reads it, on y = ln(value): its estimate M, the variance V of that
// estimate and its degrees of freedom, over the units and reps that carry a positive value.
function ciSide(units, floorPct, nu0) {
  const ys = ciUnits(units)
    .map((vs) => vs.filter((v) => v != null && v > 0).map((v) => Math.log(v)))
    .filter((y) => y.length);
  if (!ys.length) return null;
  const J = ys.length;
  const total = (xs) => xs.reduce((a, b) => a + b, 0);
  const means = ys.map((y) => total(y) / y.length);
  const dfw = total(ys.map((y) => y.length - 1));
  // a side with one rep per unit has no within-unit estimate: its unit means then carry sigma inside tau_hat,
  // and sigma2 = 0 adds nothing twice
  const sigma2 = dfw
    ? total(ys.map((y, j) => total(y.map((x) => (x - means[j]) * (x - means[j]))))) / dfw : 0;
  const f2 = (floorPct / 100) ** 2;
  let tau2 = f2;
  if (J >= 2) {
    const mbar = total(means) / J;
    const varMeans = total(means.map((m) => (m - mbar) * (m - mbar))) / (J - 1);
    const tau2Hat = Math.max(0, varMeans - total(ys.map((y) => sigma2 / y.length)) / J);
    tau2 = Math.max(f2, (nu0 * f2 + (J - 1) * tau2Hat) / (nu0 + J - 1));
  }
  return { M: total(means) / J, V: total(ys.map((y) => tau2 + sigma2 / y.length)) / J ** 2, df: nu0 + J - 1 };
}
// The confidence interval of B's change against A, in per cent: {lo, hi, delta_pct, df}. aSessions, bSessions:
// one side's values grouped by session unit (modelSessions). floorPct: the operating point's session floor, in
// per cent; op names the operating point when the floor is to be looked up from it. level: the confidence
// level. nu0: the prior weight of the floor, in session units.
// Each side is read on y = ln(value), as a unit mean per session unit: M is the mean of those, sigma squared
// the pooled within-unit variance, and the session variance the floor raised by what this cell's own units
// disagree by, with nu0 units' worth of weight on the floor. The interval is the difference of the two Ms,
// Welch's degrees of freedom over the two sides, and the level's t quantile, turned back into per cent. A
// metric a fall is better for is read the same way: the direction is modelClassify's, from the operator.
function modelInterval(aSessions, bSessions, { floorPct = null, op = null, level = CI_LEVEL, nu0 = CI_NU0 } = {}) {
  const f = floorPct == null ? floorFor(op || "") : floorPct;
  const a = ciSide(aSessions, f, nu0), b = ciSide(bSessions, f, nu0);
  if (!a || !b) throw new Error("interval needs a positive value on each side");
  const d = b.M - a.M, vd = a.V + b.V;
  const df = vd > 0 ? (vd * vd) / (b.V ** 2 / b.df + a.V ** 2 / a.df) : Infinity;
  const h = (Number.isFinite(df) ? tQuantile(0.5 + level / 2, df) : CI_NORMAL_975) * Math.sqrt(vd);
  return { lo: (Math.exp(d - h) - 1) * 100, hi: (Math.exp(d + h) - 1) * 100,
    delta_pct: (Math.exp(d) - 1) * 100, df };
}
// The confidence interval of B's change against A from blocks that ran both builds, in per cent: {lo, hi,
// delta_pct, df} (SPEC.md section 5). ratios: B over A per block by session unit (modelPairs), read as one
// side on y = ln(ratio), with nu0 + J - 1 degrees of freedom.
function modelPairedInterval(ratios, { floorPct = null, op = null, level = CI_LEVEL, nu0 = CI_NU0 } = {}) {
  const f = floorPct == null ? floorFor(op || "") : floorPct;
  const s = ciSide(ratios, f, nu0);
  if (!s) throw new Error("the paired interval needs a positive value in a block");
  const h = tQuantile(0.5 + level / 2, s.df) * Math.sqrt(s.V);
  return { lo: (Math.exp(s.M - h) - 1) * 100, hi: (Math.exp(s.M + h) - 1) * 100,
    delta_pct: (Math.exp(s.M) - 1) * 100, df: s.df };
}
// One comparison's class, from its interval against its bar: faster, slower, within or unclear. lo, hi: the
// interval's ends around the change (modelInterval). barLo, barHi: the bar as a band on that same scale
// (modelBarBand). operator: the metric's own direction, from metrics.json -- ">" when a rise is the better
// reading, "<" when a fall is.
//   faster   the interval lies entirely beyond the bar on the metric's better side
//   slower   entirely beyond it on the worse side
//   within   entirely inside the bar, its edges included
//   unclear  anything else, which is an interval that crosses a bar edge
function modelClassify(lo, hi, barLo, barHi, operator = ">") {
  if (lo == null || hi == null) throw new Error("modelClassify needs both ends of the interval");
  if (operator !== ">" && operator !== "<") throw new Error(`modelClassify: operator ${operator} is not > or <`);
  if (hi < lo) [lo, hi] = [hi, lo];
  const above = lo > barHi, below = hi < barLo;
  if (above || below) return (operator === ">" ? above : below) ? "faster" : "slower";
  return lo >= barLo && hi <= barHi ? "within" : "unclear";
}
// null when two results may be compared, else the first thing that stops it. Two results are comparable when
// they are of the same cell and were measured on the same host shape. A non-identity input differing is what
// a comparison is FOR -- tiering on against tiering off is two rundefs of one cell -- so it never makes two
// results incomparable.
function comparable(ra, rb) {
  if (ra.rundef.cell !== rb.rundef.cell)
    return { field: "cell", a: ra.rundef.cell, b: rb.rundef.cell };
  const sa = hostShape(ra.host), sb = hostShape(rb.host);
  if (sa.join("\u0001") !== sb.join("\u0001"))
    return { field: "host shape", a: sa.join(" + "), b: sb.join(" + ") };
  return null;
}
// B against A in one metric: the interval against the bar, read in the metric's direction. ra, rb: {rundef,
// host, reps} -- a result with the reps it pools; with cell as well, the cell's identity names the operating
// point whose session floor the interval takes. operator and unit come from metrics.json (B is better than A
// when B <operator> A). bar is [relative %, absolute part in the metric's own unit]; a metric in ops/s takes
// min(the absolute part, 1% of A) instead, the lineage bar. op names the operating point outright, for a
// caller that has it to hand. With CI_MIN_SESSIONS session units a side or more, the class is the interval
// against the bar itself (SPEC.md section 1), and the paired interval when both sides record block pairs over
// that many units; with fewer, the bar is the medians rule's. method says which: "paired", "unpaired" or
// "spread bar". status: faster, slower, within or unclear, plus invalid and not comparable.
function compareResults(ra, rb, metric, operator = ">", bar = [2, 5000], unit = null, op = null) {
  const no = comparable(ra, rb);
  if (no)
    return { status: "not comparable", pct: null,
      why: `not comparable: different ${no.field} ${no.a} vs ${no.b}` };
  const av = modelValues(ra.reps, metric), bv = modelValues(rb.reps, metric);
  if (!av.length || !bv.length)
    return { status: "invalid", pct: null,
      why: `no data on ${av.length ? "B" : "A"}: ${metric} was not measured` };
  // A throughput metric takes the lineage absolute part, min(ABS_OPS, 1% of A), in ops/s; the bar's own
  // absolute part for such a metric is in ns per call, which is what a page SHOWS, not what it judges on.
  const ops = unit === "ops/s";
  const c = compareValues(av, bv,
    { relPct: bar[0], absPart: ops ? ABS_OPS : bar[1], absKind: ops ? "ops" : "unit" });
  const how = `medians of ${av.length} and ${bv.length} reps`;
  if (c.class === "missing")
    return { status: "invalid", pct: null, how,
      why: `too few reps to read: ${av.length} and ${bv.length} reps, the medians rule needs 2 a side` };
  const sa = modelSessions(ra.reps, metric), sb = modelSessions(rb.reps, metric);
  const bySessions = sa.size >= CI_MIN_SESSIONS && sb.size >= CI_MIN_SESSIONS;
  const blocks = bySessions ? modelPairs(ra.reps, rb.reps, metric) : new Map();
  const method = blocks.size >= CI_MIN_SESSIONS ? "paired" : bySessions ? "unpaired" : "spread bar";
  const band = modelBarBand(c, bySessions ? bar[0] : null);
  const barText = bySessions ? modelRound(band[1], 4) : c.bar_pct;
  const pairedText = method === "paired"
    ? `, paired over ${[...blocks.values()].reduce((n, v) => n + v.length, 0)} blocks` : "";
  const read = { a: c.a, b: c.b, na: av.length, nb: bv.length, sessions_a: sa.size, sessions_b: sb.size,
    pct: c.change * 100, diff: c.diff, bar_lo: band[0], bar_hi: band[1],
    how: `${how} over ${sa.size} and ${sb.size} sessions, bar ${barText}%${pairedText}`, medians: c, method };
  const point = op == null ? operatingPoint((ra.cell || {}).identity || {}) : op;
  let iv;
  try {
    iv = method === "paired" ? modelPairedInterval(blocks, { op: point }) : modelInterval(sa, sb, { op: point });
  } catch (e) {
    return { ...read, ci: null, status: "invalid", why: e.message };
  }
  return { ...read, ci: iv, status: modelClassify(iv.lo, iv.hi, band[0], band[1], operator),
    how: `${read.how}, floor ${floorFor(point)}%` };
}
