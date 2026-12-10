// The benchmark model for the pages: cell, rundef, result, comparison. dashboards/explorer/model.py holds the
// same functions for the writer, the check and the converter, and tests/test_model.py checks the two agree
// hash for hash and value for value. Nothing here touches the DOM or the network.
//
// cell    a scenario and the values of the identity fields that scenario declares (model-fields.json
//         cell_identity). A setting off that list never splits a cell, so tiering on and tiering off are one
//         cell. Its key is 12 hex of the sha256 of its canonical JSON.
// rundef  a cell, a binary, a host and the declared non-identity inputs; its fingerprint is 64 hex over those.
// result  every rep of one rundef, pooled: per metric the median, min, max, cv and the rep spread.
// comparison  two results of one cell by the medians rule (compareValues).
"use strict";

const MODEL_SPEC_SCHEMA = "vpb-model-fields/1";
const RESULT_SCHEMA = "vpb-result/2";
const KEY_HEX = 12;
// A's own reps more than this far apart and there is no change to read against them
const NOISY_PCT = 5;
// the absolute part of a throughput bar: the lower of ABS_OPS ops/s and this share of A
const ABS_REL = 0.01;
const ABS_OPS = 5000;
// reps carry these; everything else on a rep is a metric value
const MODEL_REP_KEYS = new Set(["rep", "t", "ok", "why", "data_set", "series", "series_match"]);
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
// The medians rule over two sides' pooled rep values, in no metric direction yet. class: "missing" under 2
// reps a side, "noisy" when A's own reps are over NOISY_PCT apart, else "faster", "slower" or "tie" --
// faster meaning B's median rose, whatever the metric makes of that.
function compareValues(av, bv, { relPct = 2, absPart = 5000, absKind = "ops" } = {}) {
  const n = Math.min(av.length, bv.length);
  if (n < 2) return { class: "missing", pairs: n };
  const ma = modelMedian(av), mb = modelMedian(bv), sa = repSpread(av), sb = repSpread(bv);
  const bar = modelRound(Math.max(relPct / 100, sa, Math.min(sb, 2 * sa)), 12);
  const change = ma ? mb / ma - 1 : 0, diff = mb - ma;
  const gap = absKind === "ops" ? Math.min(absPart, ABS_REL * ma) : absPart;
  const out = { change_pct: modelRound(change * 100, 4), change, diff, bar_pct: modelRound(bar * 100, 4),
    bar, gap, spread_pct: modelRound(sa * 100, 4), b_spread_pct: modelRound(sb * 100, 4), pairs: n,
    a: ma, b: mb };
  if (modelRound(sa * 100, 9) > NOISY_PCT) return { ...out, class: "noisy" };
  const over = Math.abs(diff) > gap, c = modelRound(change, 12); // exactly on the bar is inside it
  return { ...out, class: over && c > bar ? "faster" : over && c < -bar ? "slower" : "tie" };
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
// B against A in one metric: the medians rule, read in the metric's direction. ra, rb: {rundef, host, reps}
// -- a result with the reps it pools. operator and unit come from metrics.json (B is better than A when B
// <operator> A). bar is [relative %, absolute part in the metric's own unit]; a metric in ops/s takes
// min(the absolute part, 1% of A) instead, the lineage bar.
function compareResults(ra, rb, metric, operator = ">", bar = [2, 5000], unit = null) {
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
  const read = { a: c.a, b: c.b, na: av.length, nb: bv.length, pct: c.change * 100, diff: c.diff,
    how: `${how}, A rep spread ${c.spread_pct}%, bar ${c.bar_pct}%`, medians: c };
  if (c.class === "noisy")
    return { ...read, status: "noisy",
      why: `noisy: A's reps are ${c.spread_pct}% apart (above ${NOISY_PCT}%); B's are ${c.b_spread_pct}%` };
  const up = c.class === "faster", down = c.class === "slower";
  const worse = operator === ">" ? down : up;
  return { ...read, status: !(up || down) ? "within" : worse ? "worse" : "better" };
}
