/* Gzip inflate, for the browsers that cannot do it themselves.

   The site's data files are written gzipped (site.py), and common.js inflates them with the browser's own
   DecompressionStream. Chrome before 80, Firefox before 113 and Safari before 16.4 do not have it, so they
   inflate here instead: the RFC 1951 decoder below, which is shorter than any compression library worth
   vendoring and adds no network dependency. Inflate only -- nothing on the site deflates. */
"use strict";

// RFC 1951 section 3.2.5: the length and distance a code stands for, and the extra bits that follow it.
const INF_LBASE = [3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258];
const INF_LEXTRA = [0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0];
const INF_DBASE = [1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145, 8193, 12289, 16385, 24577];
const INF_DEXTRA = [0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13];
// the order a dynamic block gives its code lengths in (section 3.2.7)
const INF_CLORDER = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15];

// A canonical Huffman table from its code lengths: how many codes of each length, and the symbols in code
// order, which is all inflateDecode needs to walk a code bit by bit.
function inflateTable(lengths) {
  const count = new Array(16).fill(0);
  for (const l of lengths) if (l) count[l]++;
  const offset = new Array(16).fill(0);
  for (let l = 1; l < 15; l++) offset[l + 1] = offset[l] + count[l];
  const symbols = new Array(lengths.length).fill(0);
  for (let s = 0; s < lengths.length; s++) if (lengths[s]) symbols[offset[lengths[s]]++] = s;
  return { count, symbols };
}

// One symbol: take a bit at a time until the code read so far is one of the table's codes of that length.
function inflateDecode(br, t) {
  let code = 0, first = 0, index = 0;
  for (let len = 1; len <= 15; len++) {
    code |= br.bits(1);
    const n = t.count[len];
    if (code - first < n) return t.symbols[index + (code - first)];
    index += n;
    first = (first + n) << 1;
    code <<= 1;
  }
  throw new Error("gzip: a code is longer than 15 bits");
}

// the fixed tables of a block that names no code lengths of its own (section 3.2.6)
let INF_FIXED = null;
function inflateFixed() {
  if (!INF_FIXED) {
    const lit = new Array(288);
    for (let s = 0; s < 288; s++) lit[s] = s < 144 ? 8 : s < 256 ? 9 : s < 280 ? 7 : 8;
    INF_FIXED = { lit: inflateTable(lit), dist: inflateTable(new Array(30).fill(5)) };
  }
  return INF_FIXED;
}

// bits out of the byte stream, least significant first, as deflate packs them
function inflateBits(src, pos) {
  let bit = 0;
  return {
    bits(n) {
      let v = 0;
      for (let i = 0; i < n; i++) {
        if (pos >= src.length) throw new Error("gzip: the data ended inside a block");
        v |= ((src[pos] >> bit) & 1) << i;
        if (++bit === 8) { bit = 0; pos++; }
      }
      return v;
    },
    align() { if (bit) { bit = 0; pos++; } },
    take(n) {
      if (pos + n > src.length) throw new Error("gzip: the data ended inside a stored block");
      const s = src.subarray(pos, pos + n);
      pos += n;
      return s;
    },
  };
}

// The code lengths a dynamic block names for its literal/length and distance tables (section 3.2.7).
function inflateLengths(br) {
  const nlen = br.bits(5) + 257, ndist = br.bits(5) + 1, ncode = br.bits(4) + 4;
  const cl = new Array(19).fill(0);
  for (let i = 0; i < ncode; i++) cl[INF_CLORDER[i]] = br.bits(3);
  const clt = inflateTable(cl);
  const lengths = [];
  while (lengths.length < nlen + ndist) {
    const sym = inflateDecode(br, clt);
    if (sym < 16) { lengths.push(sym); continue; }
    let last = 0, n;
    if (sym === 16) {
      if (!lengths.length) throw new Error("gzip: a repeat with no length before it");
      last = lengths[lengths.length - 1];
      n = 3 + br.bits(2);
    } else n = sym === 17 ? 3 + br.bits(3) : 11 + br.bits(7);
    for (let i = 0; i < n; i++) lengths.push(last);
  }
  if (lengths.length !== nlen + ndist) throw new Error("gzip: too many code lengths");
  return { lit: inflateTable(lengths.slice(0, nlen)), dist: inflateTable(lengths.slice(nlen)) };
}

// Every deflate block of the stream from pos, into a buffer of hint bytes (the gzip trailer's size), grown if
// the stream turns out to hold more.
function inflateRaw(src, pos, hint) {
  const br = inflateBits(src, pos);
  let out = new Uint8Array(Math.max(hint, 64)), n = 0;
  const room = (need) => {
    if (n + need <= out.length) return;
    let size = out.length || 64;
    while (size < n + need) size *= 2;
    const bigger = new Uint8Array(size);
    bigger.set(out.subarray(0, n));
    out = bigger;
  };
  for (;;) {
    const last = br.bits(1), type = br.bits(2);
    if (type === 0) {
      br.align();
      const len = br.bits(16), nlen = br.bits(16);
      if ((len ^ 0xffff) !== nlen) throw new Error("gzip: a stored block's length does not check");
      const bytes = br.take(len);
      room(len);
      out.set(bytes, n);
      n += len;
    } else if (type === 1 || type === 2) {
      const { lit, dist } = type === 1 ? inflateFixed() : inflateLengths(br);
      for (;;) {
        const sym = inflateDecode(br, lit);
        if (sym === 256) break;
        if (sym < 256) { room(1); out[n++] = sym; continue; }
        const i = sym - 257;
        if (i >= INF_LBASE.length) throw new Error(`gzip: ${sym} is no length code`);
        const length = INF_LBASE[i] + br.bits(INF_LEXTRA[i]);
        const d = inflateDecode(br, dist);
        if (d >= INF_DBASE.length) throw new Error(`gzip: ${d} is no distance code`);
        const back = INF_DBASE[d] + br.bits(INF_DEXTRA[d]);
        if (back > n) throw new Error("gzip: a match points before the start of the data");
        room(length);
        for (let k = 0; k < length; k++) out[n + k] = out[n - back + k];
        n += length;
      }
    } else throw new Error("gzip: a block of reserved type 3");
    if (last) break;
  }
  return out.subarray(0, n);
}

// The bytes of a gzip member (RFC 1952), checked against the size its trailer names.
function inflateGzip(src) {
  const b = src instanceof Uint8Array ? src : new Uint8Array(src);
  if (b.length < 18 || b[0] !== 0x1f || b[1] !== 0x8b) throw new Error("gzip: not a gzip file");
  if (b[2] !== 8) throw new Error(`gzip: compression method ${b[2]} is not deflate`);
  const flg = b[3];
  let p = 10;
  if (flg & 4) p += 2 + (b[p] | (b[p + 1] << 8)); // FEXTRA
  if (flg & 8) while (p < b.length && b[p++]); // FNAME
  if (flg & 16) while (p < b.length && b[p++]); // FCOMMENT
  if (flg & 2) p += 2; // FHCRC
  const size = (b[b.length - 4] | (b[b.length - 3] << 8) | (b[b.length - 2] << 16) | (b[b.length - 1] << 24)) >>> 0;
  const out = inflateRaw(b, p, size);
  if (out.length !== size) throw new Error(`gzip: ${out.length} bytes, not the ${size} its trailer names`);
  return out;
}
