"use strict";
/* DiffSheet browser page: everything runs on this device. Files are read with FileReader and never sent anywhere. */
let MAX_ROWS = 200000, MAX_CELLS = 2000000, MAX_COLS = 1000, MAX_INPUT = 50 * 1024 * 1024, MAX_CELL_CHARS = 5000, MAX_REPORT_ROWS = 1000;
function applyCapOverrides() {   // tests shrink the caps via window.DIFFSHEET_CAPS; production never sets it
  if (typeof window === "undefined" || !window.DIFFSHEET_CAPS) return;
  const o = window.DIFFSHEET_CAPS;
  if (Number.isFinite(o.MAX_ROWS)) MAX_ROWS = o.MAX_ROWS;
  if (Number.isFinite(o.MAX_CELLS)) MAX_CELLS = o.MAX_CELLS;
  if (Number.isFinite(o.MAX_COLS)) MAX_COLS = o.MAX_COLS;
  if (Number.isFinite(o.MAX_CELL_CHARS)) MAX_CELL_CHARS = o.MAX_CELL_CHARS;
}

// ---------- CSV ----------
function sampleRows(text, d, maxRows) {
  const rows = []; let row = [""], inQ = false;
  for (let i = 0; i < text.length && rows.length < maxRows; i++) {
    const ch = text[i];
    if (inQ) {
      if (ch === '"') { if (text[i + 1] === '"') { row[row.length - 1] += '"'; i++; } else inQ = false; }
      else row[row.length - 1] += ch;
      continue;
    }
    if (ch === '"') { inQ = true; continue; }
    if (ch === d) { row.push(""); continue; }
    if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      if (row.some(c => c.trim() !== "")) rows.push(row);
      row = [""]; continue;
    }
    row[row.length - 1] += ch;
  }
  if (row.some(c => c.trim() !== "")) rows.push(row);
  return rows;
}
function sniffDelimiter(text) {
  const sample = text.slice(0, 4096);
  let best = ",", bestScore = -1;
  for (const d of [",", ";", "\t", "|"]) {
    const rows = sampleRows(sample, d, 50);
    if (!rows.length) continue;
    const counts = rows.map(r => r.length).sort((a, b) => a - b);
    const mode = counts[Math.floor(counts.length / 2)];
    const score = (mode > 1 ? 1000 : 0) + rows.filter(r => r.length > 1).length - new Set(counts).size;
    if (score > bestScore) { bestScore = score; best = d; }
  }
  if (best === ",") {
    const peek = sampleRows(sample, ",", 50);
    if (peek.length > 1 && peek[0].length === 1 && peek.slice(1).every(r => r.length === 2 && /^[+-]?[\d.]+$/.test(r[0].trim()) && /^[+-]?\d+$/.test(r[1].trim())))
      best = ";";   // the comma is a decimal mark (rate / 0,001 / 0,002), not a delimiter
  }
  return best;
}
function parseCSV(text) {
  applyCapOverrides();
  text = text.replace(/^﻿/, "");
  const d = sniffDelimiter(text.slice(0, 4096));
  const out = []; let seen = 0, width = 0, wide = false, clipped = false;
  function pushRow(row) {
    if (!row.some(c => c.trim() !== "")) return;
    seen++;
    if (row.length > MAX_COLS) { wide = true; row = row.slice(0, MAX_COLS); }
    width = Math.max(width, row.length);   // running max width: a narrow header cannot bypass the cell cap
    if (out.length <= MAX_ROWS && (out.length + 1) * Math.max(width, 1) <= MAX_CELLS) {   // same kept-row rule as the CLI and the xlsx path: a row is kept only when the whole table still fits
      if (row.some(c => c.length > MAX_CELL_CHARS)) { clipped = true; row = row.map(c => c.length > MAX_CELL_CHARS ? c.slice(0, MAX_CELL_CHARS) : c); }
      out.push(row);
    }
  }
  let row = [], cur = "", inQ = false, i = 0;
  while (i < text.length) {
    const ch = text[i];
    if (inQ) {
      if (ch === '"') { if (text[i + 1] === '"') { cur += '"'; i += 2; continue; } inQ = false; i++; continue; }
      cur += ch; i++; continue;
    }
    if (ch === '"') { inQ = true; i++; continue; }
    if (ch === d) { row.push(cur); cur = ""; i++; continue; }
    if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      row.push(cur); cur = "";
      pushRow(row);
      row = []; i++; continue;
    }
    cur += ch; i++;
  }
  row.push(cur);   // final flush: the last cell is still in cur when the file has no trailing newline
  pushRow(row);
  const notes = [];
  if (wide) notes.push(`TRUNCATED: Only the first ${MAX_COLS.toLocaleString()} columns were loaded.`);
  if (out.length < seen) notes.push(`TRUNCATED: Only the first ${(out.length - 1).toLocaleString()} of ${(seen - 1).toLocaleString()} data rows were loaded (limits: ${MAX_ROWS.toLocaleString()} rows, ${MAX_CELLS.toLocaleString()} cells).`);
  if (clipped) notes.push(`TRUNCATED: Cells longer than ${MAX_CELL_CHARS.toLocaleString()} characters were shortened.`);
  return { grid: out, note: notes.join(" ") };
}

// ---------- ZIP + inflate (no libraries) ----------
function inflate(input, outLen) {
  let pos = 0, bitbuf = 0, bitcnt = 0;
  const out = new Uint8Array(outLen); let olen = 0;
  function bits(n) {
    while (bitcnt < n) {
      if (pos >= input.length) throw new Error("truncated deflate stream");
      bitbuf |= input[pos++] << bitcnt; bitcnt += 8;
    }
    const v = bitbuf & ((1 << n) - 1); bitbuf >>>= n; bitcnt -= n; return v;
  }
  function buildTable(lengths) {
    const maxLen = Math.max(1, ...lengths);
    const blCount = new Array(maxLen + 1).fill(0);
    for (const l of lengths) blCount[l]++;
    blCount[0] = 0;
    const nextCode = new Array(maxLen + 1).fill(0);
    let code = 0;
    for (let b = 1; b <= maxLen; b++) { code = (code + blCount[b - 1]) << 1; nextCode[b] = code; }
    const map = new Map();
    for (let s = 0; s < lengths.length; s++) { const l = lengths[s]; if (l) { map.set(l * 100000 + nextCode[l], s); nextCode[l]++; } }
    return { map, maxLen };
  }
  function decodeSym(t) {
    let code = 0, len = 0;
    while (len < t.maxLen) { code = (code << 1) | bits(1); len++; const s = t.map.get(len * 100000 + code); if (s !== undefined) return s; }
    throw new Error("bad deflate stream");
  }
  const LENS = [3,4,5,6,7,8,9,10,11,13,15,17,19,23,27,31,35,43,51,59,67,83,99,115,131,163,195,227,258];
  const LEXT = [0,0,0,0,0,0,0,0,1,1,1,1,2,2,2,2,3,3,3,3,4,4,4,4,5,5,5,5,0];
  const DENS = [1,2,3,4,5,7,9,13,17,25,33,49,65,97,129,193,257,385,513,769,1025,1537,2049,3073,4097,6145,8193,12289,16385,24577];
  const DEXT = [0,0,0,0,1,1,2,2,3,3,4,4,5,5,6,6,7,7,8,8,9,9,10,10,11,11,12,12,13,13];
  let fixedLit = null, fixedDist = null;
  while (true) {
    const bfinal = bits(1), btype = bits(2);
    if (btype === 0) {
      bitbuf = 0; bitcnt = 0;
      if (pos + 4 > input.length) throw new Error("truncated deflate stream");
      const len = input[pos] | (input[pos + 1] << 8); pos += 4;
      if (pos + len > input.length) throw new Error("truncated deflate stream");
      if (olen + len > out.length) throw new Error("deflate output larger than the zip header says");
      out.set(input.subarray(pos, pos + len), olen); olen += len; pos += len;
    } else {
      let litT, distT;
      if (btype === 1) {
        if (!fixedLit) {
          const ll = []; for (let s = 0; s < 288; s++) ll.push(s < 144 ? 8 : s < 256 ? 9 : s < 280 ? 7 : 8);
          fixedLit = buildTable(ll); fixedDist = buildTable(new Array(30).fill(5));
        }
        litT = fixedLit; distT = fixedDist;
      } else if (btype === 2) {
        const hlit = bits(5) + 257, hdist = bits(5) + 1, hclen = bits(4) + 4;
        const ORDER = [16,17,18,0,8,7,9,6,10,5,11,4,12,3,13,2,14,1,15];
        const cl = new Array(19).fill(0);
        for (let k = 0; k < hclen; k++) cl[ORDER[k]] = bits(3);
        const clT = buildTable(cl);
        const lens = [];
        while (lens.length < hlit + hdist) {
          const s = decodeSym(clT);
          if (s < 16) lens.push(s);
          else if (s === 16) { const r = bits(2) + 3, v = lens[lens.length - 1]; for (let k = 0; k < r; k++) lens.push(v); }
          else if (s === 17) { const r = bits(3) + 3; for (let k = 0; k < r; k++) lens.push(0); }
          else { const r = bits(7) + 11; for (let k = 0; k < r; k++) lens.push(0); }
        }
        litT = buildTable(lens.slice(0, hlit)); distT = buildTable(lens.slice(hlit));
      } else throw new Error("bad deflate stream");
      while (true) {
        const s = decodeSym(litT);
        if (s === 256) break;
        if (s < 256) {
          if (olen >= out.length) throw new Error("deflate output larger than the zip header says");
          out[olen++] = s; continue;
        }
        const li = s - 257, len = LENS[li] + bits(LEXT[li]);
        const ds = decodeSym(distT), dist = DENS[ds] + bits(DEXT[ds]);
        if (dist > olen) throw new Error("bad deflate stream");
        if (olen + len > out.length) throw new Error("deflate output larger than the zip header says");
        for (let k = 0; k < len; k++) { out[olen] = out[olen - dist]; olen++; }
      }
    }
    if (bfinal) break;
  }
  return out.subarray(0, olen);
}
function unzip(buf) {
  const dv = new DataView(buf.buffer, buf.byteOffset, buf.byteLength);
  let eocd = -1;
  for (let i = buf.length - 22; i >= Math.max(0, buf.length - 66000); i--) {
    if (dv.getUint32(i, true) === 0x06054b50) { eocd = i; break; }
  }
  if (eocd < 0) throw new Error("not a zip file");
  const count = dv.getUint16(eocd + 10, true); let off = dv.getUint32(eocd + 16, true);
  if (count > 5000) throw new Error("archive has too many parts");
  const files = new Map(), dec = new TextDecoder();
  let total = 0;
  for (let k = 0; k < count; k++) {
    if (dv.getUint32(off, true) !== 0x02014b50) throw new Error("bad zip directory");
    const method = dv.getUint16(off + 10, true), csize = dv.getUint32(off + 20, true), usize = dv.getUint32(off + 24, true);
    const nl = dv.getUint16(off + 28, true), el = dv.getUint16(off + 30, true), cl = dv.getUint16(off + 32, true);
    const lho = dv.getUint32(off + 42, true);
    const name = dec.decode(buf.subarray(off + 46, off + 46 + nl));
    total += usize;
    if (usize > 50 * 1024 * 1024 || total > 200 * 1024 * 1024) throw new Error("archive part is too large");
    if (usize > 1024 * 1024 && usize > 100 * Math.max(csize, 1)) throw new Error("archive looks like a zip bomb (over 100:1 compression)");
    if (dv.getUint16(off + 8, true) & 1) throw new Error(`encrypted zip entries are not supported (${name})`);
    if (method !== 0 && method !== 8) throw new Error(`unsupported compression method ${method} (${name})`);
    const lnl = dv.getUint16(lho + 26, true), lel = dv.getUint16(lho + 28, true);
    const data = buf.subarray(lho + 30 + lnl + lel, lho + 30 + lnl + lel + csize);
    files.set(name, method === 0 ? data.slice() : inflate(data, usize));
    off += 46 + nl + el + cl;
  }
  return files;
}

// ---------- XLSX ----------
const XL_DATE_FMTS = new Set([...Array(9).keys()].map(i => i + 14).concat([...Array(10).keys()].map(i => i + 27), [45,46,47], [...Array(9).keys()].map(i => i + 50)));
function parseXml(text, label) {
  if (/<!DOCTYPE|<!ENTITY/i.test(text)) throw new Error(label + ": XML with DTD/entities is not allowed");
  const doc = new DOMParser().parseFromString(text, "text/xml");
  // Chrome nests its <parsererror> (xhtml namespace) inside a partial root; content elements named parsererror have no namespace.
  if (doc.getElementsByTagNameNS("http://www.w3.org/1999/xhtml", "parsererror").length) throw new Error(label + ": bad XML");
  return doc;
}
function colIndex(ref) {
  const m = (ref || "").match(/^([A-Z]{1,3})\d*$/);
  if (!m) return null;
  let idx = 0;
  for (const ch of m[1]) idx = idx * 26 + ch.charCodeAt(0) - 64;
  if (idx > MAX_COLS) throw new Error(`sheet has more than ${MAX_COLS.toLocaleString()} columns`);
  return idx - 1;
}
function xlSerial(v) {
  const x = parseFloat(v);
  if (!isFinite(x) || !(x > 0 && x < 2958466)) return v;
  const ms = (x - 25569) * 86400000;   // days since 1899-12-30 -> unix epoch
  const d = new Date(Math.round(ms));
  const p = n => String(n).padStart(2, "0");
  const day = `${d.getUTCFullYear()}-${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())}`;
  return x === Math.floor(x) ? day : `${day} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())}`;
}
function tableFromXlsx(buf, sheetName) {
  applyCapOverrides();
  const files = unzip(buf);
  const dec = new TextDecoder();
  const read = n => { if (!files.has(n)) throw new Error(`file is missing the part ${n}`); return dec.decode(files.get(n)); };
  const wb = parseXml(read("xl/workbook.xml"), "workbook");
  const rels = {};
  for (const r of parseXml(read("xl/_rels/workbook.xml.rels"), "rels").querySelectorAll("Relationship")) rels[r.getAttribute("Id")] = r.getAttribute("Target");
  const sheets = [...wb.getElementsByTagName("sheet")].map(sh => ({
    name: sh.getAttribute("name"),
    path: (rels[sh.getAttribute("r:id") || sh.getAttributeNS("http://schemas.openxmlformats.org/officeDocument/2006/relationships", "id")] || "").replace(/^\//, ""),
  })).filter(s => s.path);
  if (!sheets.length) throw new Error("no sheets found");
  const pick = sheetName || sheets[0].name;
  const sheet = sheets.find(s => s.name === pick);
  if (!sheet) throw new Error(`sheet '${pick}' not found (available: ${sheets.map(s => s.name).join(", ")})`);
  const path = sheet.path.startsWith("xl/") ? sheet.path : "xl/" + sheet.path;
  const ss = []; let ssClipped = false;
  if (files.has("xl/sharedStrings.xml")) {
    for (const si of parseXml(read("xl/sharedStrings.xml"), "sharedStrings").getElementsByTagName("si")) {
      const joined = [...si.getElementsByTagName("t")].map(t => t.textContent).join("");
      if (joined.length > MAX_CELL_CHARS) ssClipped = true;   // record the clip like the CLI does: a shortened cell can hide a difference
      ss.push(joined.slice(0, MAX_CELL_CHARS));
      if (ss.length > 1000000) throw new Error("too many shared strings");
    }
  }
  // date styles: cellXfs entries whose number format is a date/time
  const dateStyles = new Set();
  if (files.has("xl/styles.xml")) {
    const st = parseXml(read("xl/styles.xml"), "styles");
    const custom = {};
    const nf = st.getElementsByTagName("numFmts")[0];
    if (nf) for (const x of nf.getElementsByTagName("numFmt")) custom[+x.getAttribute("numFmtId")] = x.getAttribute("formatCode") || "";
    const isDate = i => {
      if (XL_DATE_FMTS.has(i)) return true;
      let code = (custom[i] || "").slice(0, 255).toLowerCase();
      if (!code) return false;
      code = code.replace(/"[^"]*"|\\./g, "").replace(/\[[^\[\]]*\]/g, "");
      return /[yd]/.test(code) || /(^|[^a-z])m{1,5}([^a-z]|$)/.test(code);
    };
    const cx = st.getElementsByTagName("cellXfs")[0];
    if (cx) [...cx.getElementsByTagName("xf")].forEach((xf, idx) => { if (isDate(+xf.getAttribute("numFmtId") || 0)) dateStyles.add(idx); });
  }
  const doc = parseXml(read(path), "sheet");
  let maxWidth = 1;
  const grid = []; let seen = 0, clipped = false;
  for (const row of doc.getElementsByTagName("row")) {
    const cells = {};
    for (const c of row.getElementsByTagName("c")) {
      const idx = colIndex(c.getAttribute("r"));
      if (idx === null) continue;
      let val = "";
      const t = c.getAttribute("t");
      if (t === "inlineStr") val = [...c.getElementsByTagName("t")].map(x => x.textContent).join("");
      else { const v = c.getElementsByTagName("v")[0]; val = v ? v.textContent : ""; }
      if (val.length > MAX_CELL_CHARS) { clipped = true; val = val.slice(0, MAX_CELL_CHARS); }
      if (t === "s") { const n = /^[0-9]+$/.test(val) ? parseInt(val, 10) : -1; val = (n >= 0 && n < ss.length) ? ss[n] : ""; }   // an invalid reference (negative, non-integer, out of range) is empty - identical rule in the CLI (Pally v0.1.16)
      else if ((t === null || t === "n") && val && c.getAttribute("s") !== null && dateStyles.has(+c.getAttribute("s"))) val = xlSerial(val);
      if (val !== "") cells[idx] = val;
    }
    if (Object.keys(cells).length) {
      seen++;
      const width = Math.max(...Object.keys(cells).map(Number)) + 1;
      maxWidth = Math.max(maxWidth, width);   // running max, like the CLI: a wide early row narrows the budget for every later row
      if (grid.length <= MAX_ROWS && (grid.length + 1) * maxWidth <= MAX_CELLS) {
        const arr = new Array(width).fill("");
        for (const k in cells) arr[k] = cells[k];
        grid.push(arr);
      }
    }
  }
  let note = "";   // no sheet-count note here: the page reads one picked sheet, so a big workbook is not truncated
  if (seen > grid.length) note = (note + ` TRUNCATED: Only the first ${(grid.length - 1).toLocaleString()} data rows were loaded (limits: ${MAX_ROWS.toLocaleString()} rows, ${MAX_CELLS.toLocaleString()} cells).`).trim();
  if (clipped || ssClipped) note = (note + ` TRUNCATED: Cells longer than ${MAX_CELL_CHARS.toLocaleString()} characters were shortened.`).trim();
  return { grid, note };
}

// ---------- numbers (same rules as the CLI) ----------
// Keep EXACTLY in step with numparse.py (num/num_eu): same branches, same grouping rules, same verdicts.
// tests/test_js_parity.py fuzzes both copies against each other so this cannot drift.
function num(v, eu) {
  let s = String(v).replace(/\$/g, "").trim();
  if (!s || s.includes("_") || s.length > 40) return null;
  let mant = s, exp = "";
  if (s.toLowerCase().includes("e")) {
    const i = s.toLowerCase().indexOf("e");
    const head = s.slice(0, i), tail = s.slice(i + 1);
    if (!/^[+-]?\d+$/.test(tail)) return null;   // one clean exponent marker or none
    mant = head; exp = "e" + tail;
  }
  if (mant.includes(",")) {
    const dotLast = mant.includes(".") && mant.lastIndexOf(".") > mant.lastIndexOf(",");
    const commaLast = mant.includes(".") && mant.lastIndexOf(",") > mant.lastIndexOf(".");
    if (eu) {
      if (dotLast) {   // a US-shaped value stays US, but only with valid thousands groups
        if (!/^[+-]?[1-9]\d{0,2}(,\d{3})+(\.\d+)?$/.test(mant)) return null;
        mant = mant.replace(/,/g, "");
      } else if (mant.includes(".")) {   // 1.234,56: the dots must be valid 3-digit groups, never stripped blind
        if (!/^[+-]?[1-9]\d{0,2}(\.\d{3})+,\d+$/.test(mant)) return null;
        mant = mant.replace(/\./g, "").replace(/,/g, ".");
      } else {   // 0,001 / 1,25: exactly one comma with digits on both sides is a decimal mark
        if (!/^[+-]?\d+,\d+$/.test(mant)) return null;
        mant = mant.replace(/,/g, ".");
      }
    } else {
      if (commaLast) {   // 1.234,56: the dots must be valid 3-digit groups, never stripped blind
        if (!/^[+-]?[1-9]\d{0,2}(\.\d{3})+,\d+$/.test(mant)) return null;
        mant = mant.replace(/\./g, "").replace(/,/g, ".");
      } else if (/^[+-]?[1-9]\d{0,2}(,\d{3})+(\.\d+)?$/.test(mant)) mant = mant.replace(/,/g, "");   // 1,234 / 1,234.5
      else if (/^[+-]?\d+,\d+$/.test(mant)) mant = mant.replace(/,/g, ".");   // 1,25 / 0,001
      else return null;   // a comma that fits no known pattern ("1,2,3"): refuse, never strip-and-fabricate
    }
  }
  if (!/^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$/.test(mant + exp)) return null;   // interior whitespace and stray markers never reach parseFloat
  const x = parseFloat(mant + exp);
  if (!isFinite(x)) return null;
  if (x === 0 && /[1-9]/.test(mant)) return null;   // underflowed to 0: unrepresentable, not zero
  return x;
}
function columnDecimalComma(vals) {
  for (const v of vals) {
    const s = String(v).trim();
    if (!s.includes(",")) continue;
    if (s.includes(".") && s.lastIndexOf(",") > s.lastIndexOf(".")) return true;
    if (/^[+-]?\d+,\d+$/.test(s) && !/^[+-]?[1-9]\d{0,2},\d{3}$/.test(s)) return true;
  }
  return false;
}

// cleanNum mirrors numparse.clean EXACTLY: the canonical text num()/num_eu() parses. bigInt_ keeps
// integers with more than 15 significant digits exact as BigInt - a double would lie (9007199254740993 reads as ...992).
function cleanNum(v, dc) {
  let s = String(v).replace(/\$/g, "").trim();
  if (!s.includes(",")) return s;
  let mant = s, exp = "";
  if (s.toLowerCase().includes("e")) {
    const i = s.toLowerCase().indexOf("e");
    const head = s.slice(0, i), tail = s.slice(i + 1);
    if (!/^[+-]?\d+$/.test(tail)) return s;   // no clean exponent: leave the text untouched
    mant = head; exp = "e" + tail;
  }
  if (dc) {
    if (mant.includes(".") && mant.lastIndexOf(".") > mant.lastIndexOf(","))
      return /^[+-]?[1-9]\d{0,2}(,\d{3})+(\.\d+)?$/.test(mant) ? mant.replace(/,/g, "") + exp : s;   // a US shape stays US
    if (mant.includes(".") && !/^[+-]?[1-9]\d{0,2}(\.\d{3})+,\d+$/.test(mant)) return s;
    return (mant.includes(".") || /^[+-]?\d+,\d+$/.test(mant)) ? mant.replace(/\./g, "").replace(/,/g, ".") + exp : s;
  }
  if (mant.includes(".") && mant.lastIndexOf(",") > mant.lastIndexOf("."))
    return /^[+-]?[1-9]\d{0,2}(\.\d{3})+,\d+$/.test(mant) ? mant.replace(/\./g, "").replace(/,/g, ".") + exp : s;
  if (/^[+-]?[1-9]\d{0,2}(,\d{3})+(\.\d+)?$/.test(mant)) return mant.replace(/,/g, "") + exp;
  if (/^[+-]?\d+,\d+$/.test(mant)) return mant.replace(/,/g, ".") + exp;
  return s;
}
function bigInt_(raw, dc) {
  const s = String(raw).trim();
  if (!s) return null;
  const t = cleanNum(s, dc);
  if (!/^[+-]?\d+$/.test(t)) return null;
  if ((t.replace(/^[+-]/, "").replace(/^0+/, "") || "0").length <= 15) return null;
  return BigInt(t);
}
function canonDec(t) {   // mirrors _canon_dec in diffsheet.py EXACTLY: equal values canonize equal (1.0 vs 1.00), different ones differ
  const neg = t[0] === "-";
  let s = t.replace(/^[+-]/, ""), e = 0n;   // BigInt: parseInt overflows to Infinity on a 309+ digit exponent, merging distinct values (cyber v0.1.17)
  const ei = s.toLowerCase().indexOf("e");
  if (ei >= 0) { e = BigInt(s.slice(ei + 1)); s = s.slice(0, ei); }
  let ip = s, fp = "";
  const di = s.indexOf(".");
  if (di >= 0) { ip = s.slice(0, di); fp = s.slice(di + 1); }
  let digits = (ip + fp).replace(/^0+/, ""); e -= BigInt(fp.length);
  const stripped = digits.replace(/0+$/, ""); e += BigInt(digits.length - stripped.length);
  if (!stripped) return "0e0";
  return (neg ? "-" : "") + stripped + "e" + e.toString();
}
function bigDec_(raw, dc) {   // a non-integer with more than 15 significant digits: a double rounds it (1.0000000000000001 reads as 1.0)
  const s = String(raw).trim();
  if (!s) return null;
  const t = cleanNum(s, dc);
  if (!/^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/.test(t)) return null;
  const mant = t.toLowerCase().split("e")[0].replace(/^[+-]/, "").replace(".", "");
  if ((mant.replace(/^0+/, "") || "0").length <= 15) return null;
  return canonDec(t);
}
function exactNum_(raw, dc) { const x = bigInt_(raw, dc); return x !== null ? x : bigDec_(raw, dc); }
function canonParts(c) {   // "(-)digitse(-)exp" -> [neg, digits, exponent] - mirrors _canon_parts in diffsheet.py EXACTLY
  const neg = c[0] === "-", s = neg ? c.slice(1) : c, i = s.indexOf("e");
  return [neg, s.slice(0, i), BigInt(s.slice(i + 1))];
}
function exactWithinTol(ea, eb, tolerance) {   // exact |a-b| <= tol, never through a double - mirrors _exact_within_tol EXACTLY (Pally v0.1.17)
  const ca = typeof ea === "string" ? ea : canonDec(String(ea));
  const cb = typeof eb === "string" ? eb : canonDec(String(eb));
  if (ca === cb) return true;   // canonical equality (all that tolerance 0 ever does)
  if (!isFinite(tolerance)) return tolerance > 0;   // +Infinity absorbs everything (the float path's rule); NaN/negative never match
  if (!(tolerance > 0)) return false;
  const [na, da, xa] = canonParts(ca), [nb, db, xb] = canonParts(cb), [, dt, xt] = canonParts(canonDec(String(tolerance)));
  const adjA = xa + BigInt(da.length), adjB = xb + BigInt(db.length);
  const sCap = BigInt(4 * (da.length + db.length) + 4000), cap = sCap > 1000000n ? sCap : 1000000n;   // materialization stays proportional to the input
  if ((xa > xb ? xa - xb : xb - xa) > cap)   // exponent strings 7+ digits: aligning would need 10**(astronomical) - decide by magnitude
    return adjA < -1000n && adjB < -1000n;   // both below 1e-1000 << the smallest float tolerance; otherwise the larger one dwarfs any float tol
  const emax = xa > xb ? (xa > xt ? xa : xt) : (xb > xt ? xb : xt);
  const emin = xa < xb ? (xa < xt ? xa : xt) : (xb < xt ? xb : xt);
  if (emax - emin > cap) {   // a SHARED huge exponent makes the ALIGNMENT scale, not the gap, astronomical (cyber v0.1.18): never materialize 10n ** (xa - emin)
    if (xt - (xa > xb ? xa : xb) > BigInt(da.length + db.length) + 1n) return true;   // the tolerance scale dwarfs both operands
    if ((xa < xb ? xa : xb) - xt > BigInt(dt.length) + 1n) return false;   // both operands dwarf the tolerance
  }
  const va = (na ? -1n : 1n) * BigInt(da) * 10n ** (xa - emin);   // aligned to one integer scale: exact on both engines
  const vb = (nb ? -1n : 1n) * BigInt(db) * 10n ** (xb - emin);
  const vt = BigInt(dt) * 10n ** (xt - emin);
  const dd = va > vb ? va - vb : vb - va;
  return dd <= vt;
}
// ---------- table + diff ----------
function readTable(name, grid, note) {
  if (!grid.length) throw new Error(name + ": empty table");
  const cols = [], used = new Set(), notes = note ? [note] : [];
  grid[0].forEach((h, i) => {
    h = String(h).trim() || `col_${i + 1}`;
    if (used.has(h)) {   // loop until unique: a renamed duplicate must never collide with a real or renamed header
      const base = h; let n = 2;
      while (used.has(`${base}_${n}`)) n++;
      h = `${base}_${n}`;
      notes.push(`Column '${base}' appears more than once; the later one is read as '${h}'.`);
    }
    used.add(h); cols.push(h);
  });
  const widest = grid.slice(1).reduce((m, r) => Math.max(m, r.length), 0);
  if (widest > cols.length) {   // ragged rows: WIDEN with generated names - the extra cells are data, never silently sliced away
    const ragged = grid.slice(1).filter(r => r.length > cols.length).length;
    for (let k = cols.length + 1; k <= widest; k++) {
      let name = `col_${k}`, n = 2;
      while (used.has(name)) { name = `col_${k}_${n}`; n++; }
      used.add(name); cols.push(name);
    }
    notes.push(`${ragged} row(s) had more cells than the header; the table widened to ${cols.length} columns and kept every extra cell (new columns named col_*).`);
  }
  const body = grid.slice(1).map(r => { const row = r.slice(0, cols.length); while (row.length < cols.length) row.push(""); return row; });
  return { cols, body, notes };
}
function parseColumn(vals, decimal) {
  const dc = decimal === "comma" || (decimal !== "dot" && columnDecimalComma(vals.filter(v => String(v).trim() !== "")));
  return { parsed: vals.map(v => String(v).trim() === "" ? null : num(v, dc)), dc };
}
function fmtNum(x) {
  if (x === null || x === undefined) return "";
  if (Number.isInteger(x) && Math.abs(x) < 1e15) return String(x);
  return (+x.toPrecision(10)).toString();
}
function diffTables(oldT, newT, keys, tolerance, ignore, decimal) {
  if (tolerance < 0) throw new Error("tolerance cannot be negative");
  for (const k of keys) for (const [label, t] of [["old", oldT], ["new", newT]])
    if (!t.cols.includes(k)) {
      const shown = t.cols.slice(0, 20).join(", ") + (t.cols.length > 20 ? ` ... and ${(t.cols.length - 20).toLocaleString()} more` : "");
      throw new Error(`key column '${k}' not found in the ${label} file (columns: ${shown})`);
    }
  if (keys.some(k => ignore.includes(k))) throw new Error("key columns cannot be ignored: " + keys.filter(k => ignore.includes(k)).join(", "));
  const oi = Object.create(null), ni = Object.create(null);   // null-prototype: a header named 'constructor' must not hit the Object prototype
  oldT.cols.forEach((c, i) => oi[c] = i); newT.cols.forEach((c, i) => ni[c] = i);
  const addedCols = newT.cols.filter(c => !(c in oi) && !ignore.includes(c));
  const removedCols = oldT.cols.filter(c => !(c in ni) && !ignore.includes(c));
  const common = oldT.cols.filter(c => c in ni && !ignore.includes(c) && !keys.includes(c));
  const keymap = (t, idx, label) => {
    const m = new Map(), dups = [];
    t.body.forEach((r, rn) => {
      const k = JSON.stringify(keys.map(c => r[idx[c]]));   // JSON encoding of the parts array, not a join: no separator can collide with cell text
      if (m.has(k)) { if (dups.length < 10) dups.push(k); } else m.set(k, rn);
    });
    if (dups.length) throw new Error(`duplicate key(s) in the ${label} file: ${dups.slice(0, 5).map(k => JSON.parse(k).join(" / ")).join(", ")}. Keys must be unique; pick more key columns.`);
    return m;
  };
  const om = keymap(oldT, oi, "old"), nm = keymap(newT, ni, "new");
  const added = [...nm.keys()].filter(k => !om.has(k));
  const removed = [...om.keys()].filter(k => !nm.has(k));
  const parsed = Object.create(null), exact = Object.create(null), dcCols = [], precCols = [];   // null-prototype maps: a header named 'constructor' or 'toString' must never hit the Object prototype (crash)
  for (const c of common) {
    const o = parseColumn(oldT.body.map(r => r[oi[c]]), decimal);
    const n = parseColumn(newT.body.map(r => r[ni[c]]), decimal);
    parsed[c] = [o.parsed, n.parsed];
    if (o.dc || n.dc) dcCols.push(c);
    const eov = oldT.body.map(r => exactNum_(r[oi[c]], o.dc)), env = newT.body.map(r => exactNum_(r[ni[c]], n.dc));
    if (eov.some(x => x !== null) || env.some(x => x !== null)) { exact[c] = [eov, env]; precCols.push(c); }   // a >15-significant-digit number: exact comparison
  }
  const changed = [];
  for (const k of nm.keys()) {
    if (!om.has(k)) continue;
    const orow = oldT.body[om.get(k)], nrow = newT.body[nm.get(k)], cells = [];
    for (const c of common) {
      const aRaw = orow[oi[c]], bRaw = nrow[ni[c]];
      const a = parsed[c][0][om.get(k)], b = parsed[c][1][nm.get(k)];
      let ea = null, eb = null;
      if (c in exact) { ea = exact[c][0][om.get(k)]; eb = exact[c][1][nm.get(k)]; }
      if (ea !== null || eb !== null) {   // a >15-significant-digit number: exact comparison, the float would lie
        if (ea !== null && eb !== null) {
          if (typeof ea === "bigint" && typeof eb === "bigint") {
            const dd = ea > eb ? ea - eb : eb - ea;
            if (dd <= BigInt(Math.max(0, Math.floor(tolerance)))) continue;   // integers: a fractional tolerance changes nothing at this scale
            cells.push({ col: c, old: aRaw, new: bRaw, delta: (eb - ea).toString() });   // a string: JSON cannot hold a BigInt, a Number would lose digits
          } else {   // a decimal past 15 significant digits or a mixed pair: exact arithmetic, tolerance honored (v0.1.17), no delta digits at this scale
            if (exactWithinTol(ea, eb, tolerance)) continue;
            cells.push({ col: c, old: aRaw, new: bRaw, delta: null });
          }
        } else {
          if (aRaw === bRaw) continue;
          if (aRaw.trim() === "" && bRaw.trim() === "") continue;
          cells.push({ col: c, old: aRaw, new: bRaw, delta: null });
        }
      } else if (a !== null && b !== null) {
        if (Math.abs(a - b) <= tolerance) continue;
        cells.push({ col: c, old: aRaw, new: bRaw, delta: b - a });
      } else {
        if (aRaw === bRaw) continue;
        if (aRaw.trim() === "" && bRaw.trim() === "") continue;
        cells.push({ col: c, old: aRaw, new: bRaw, delta: null });
      }
    }
    for (const c of removedCols) {   // columns only one side has: the values are still data - show them in the row details
      const v = orow[oi[c]];
      if (v.trim() !== "") cells.push({ col: c, old: v, new: null, delta: null });
    }
    for (const c of addedCols) {
      const v = nrow[ni[c]];
      if (v.trim() !== "") cells.push({ col: c, old: null, new: v, delta: null });
    }
    if (cells.length) changed.push({ key: k, cells });
  }
  return { keys, tolerance, ignore, decimal, oldRows: oldT.body.length, newRows: newT.body.length,
    added: added.map(k => [k, newT.body[nm.get(k)]]), removed: removed.map(k => [k, oldT.body[om.get(k)]]),
    changed, addedCols, removedCols, oldCols: oldT.cols, newCols: newT.cols, dcCols, precisionCols: precCols,
    notes: oldT.notes.concat(newT.notes) };
}
const keyText = k => JSON.parse(k).join(" | ");   // keys are JSON-encoded part arrays (unambiguous; no separator trickery)

const REPORT_CSS = `
:root{--bg:#f6f7f9;--card:#fff;--ink:#1a2230;--mut:#5b6472;--line:#e3e6eb;--acc:#2563eb;--add:#0e7a3d;--addbg:#e6f4ec;--del:#b3261e;--delbg:#fbe9e7;--chg:#8a5a00;--chgbg:#fdf3e0}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif}
.wrap{max-width:1080px;margin:0 auto;padding:28px 18px 60px}h1{font-size:24px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 10px}
.sub{color:var(--mut);font-size:13px;margin-bottom:18px}.sub code{background:#eceff3;border-radius:4px;padding:1px 5px}
.cards{display:flex;flex-wrap:wrap;gap:10px;margin:16px 0}.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 18px;min-width:120px}
.card b{display:block;font-size:22px}.card span{color:var(--mut);font-size:12.5px}
.ok{background:var(--addbg);border:1px solid #bfe3cd;border-radius:10px;padding:14px 18px;color:var(--add);font-weight:600;margin:16px 0}
.warn{background:var(--chgbg);border:1px solid #eed9ae;border-radius:10px;padding:10px 14px;color:var(--chg);font-size:13.5px;margin:8px 0}
table{border-collapse:collapse;width:100%;background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden;font-size:13.5px}
th,td{border-bottom:1px solid var(--line);padding:7px 10px;text-align:left;vertical-align:top;word-break:break-word}
th{background:#eef1f5;font-weight:600;white-space:nowrap}tr:last-child td{border-bottom:none}
td.a{background:var(--addbg)}td.d{background:var(--delbg)}td.c{background:var(--chgbg)}
.delta{color:var(--mut);white-space:nowrap}.delta.pos{color:var(--add)}.delta.neg{color:var(--del)}
.key{font-weight:600;white-space:nowrap}.cap{color:var(--mut);font-size:12.5px;margin-top:6px}
footer{margin-top:34px;color:var(--mut);font-size:12px;text-align:center}
@media(max-width:640px){.wrap{padding:16px 10px 40px}th,td{padding:5px 7px}}
`;

// ---------- report HTML (same look as the CLI report) ----------
function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;"); }
function buildReportBody(d, oldName, newName, forFile) {
  const nCells = d.changed.reduce((n, c) => n + c.cells.length, 0);
  const nSchema = d.addedCols.length + d.removedCols.length;
  const different = d.added.length || d.removed.length || d.changed.length || nSchema;
  const capNote = (shown, total, what) => total > shown ? `<p class="cap">Showing the first ${shown.toLocaleString()} of ${total.toLocaleString()} ${what}. The counts above cover everything.</p>` : "";
  let h = `<h1>Diff report</h1><p class=sub><code>${esc(oldName)}</code> (old) vs <code>${esc(newName)}</code> (new) &middot; key: <code>${esc(d.keys.join(", "))}</code> &middot; tolerance: ${fmtNum(d.tolerance) || "0"}`
    + (d.ignore.length ? ` &middot; ignored: <code>${esc(d.ignore.join(", "))}</code>` : "")
    + (d.decimal !== "auto" ? ` &middot; decimal mark: ${esc(d.decimal)}` : "")
    + `<br>Made ${new Date().toISOString().slice(0, 16).replace("T", " ")} by DiffSheet &middot; ${d.oldRows.toLocaleString()} rows old, ${d.newRows.toLocaleString()} rows new</p>`;
  for (const n of d.notes) h += `<p class="warn">${esc(n)}</p>`;
  if (d.dcCols.length) h += `<p class="warn">These columns were read with a comma as the decimal mark (for example 1,25 = 1.25): ${esc(d.dcCols.join(", "))}. If that is wrong, rerun with the decimal mark set to dot or comma.</p>`;
  if (d.precisionCols.length) h += `<p class="warn">Numbers with more than 15 significant digits were compared exactly (a float would lose digits) in: ${esc(d.precisionCols.join(", "))}.</p>`;
  if (!different) {
    if (d.notes.some(n => n.includes("TRUNCATED:")))   // any cap-driven truncation can hide a difference
      h += `<p class="warn"><b>Unclear:</b> no difference in the loaded data, but the notes above list data that was not loaded - a difference past the loaded part would not be seen. The files may differ.</p>`;
    else h += `<p class="ok">No differences. The two files match on every shared row, column and key.</p>`;
  }
  h += `<div class=cards><div class=card><b>${d.added.length.toLocaleString()}</b><span>added rows</span></div><div class=card><b>${d.removed.length.toLocaleString()}</b><span>removed rows</span></div><div class=card><b>${d.changed.length.toLocaleString()}</b><span>changed rows</span></div><div class=card><b>${nCells.toLocaleString()}</b><span>changed cells</span></div><div class=card><b>${nSchema.toLocaleString()}</b><span>schema changes</span></div></div>`;
  if (nSchema) {
    h += "<h2>Schema changes</h2><table><thead><tr><th>change</th><th>column</th><th>where</th></tr></thead><tbody>"
      + d.addedCols.map(c => `<tr><td class=a>added</td><td>${esc(c)}</td><td>only in the new file</td></tr>`).join("")
      + d.removedCols.map(c => `<tr><td class=d>removed</td><td>${esc(c)}</td><td>only in the old file</td></tr>`).join("") + "</tbody></table>";
  }
  if (d.changed.length) {
    const shown = d.changed.slice(0, MAX_REPORT_ROWS);
    h += "<h2>Changed rows</h2><table><thead><tr><th>key</th><th>column</th><th>old value</th><th>new value</th><th>delta</th></tr></thead><tbody>"
      + shown.map(ch => ch.cells.map(cell => {
          let delta = "";
          if (cell.delta !== null) {
            if (typeof cell.delta === "string") {   // an exact big-int delta: every digit shown, no Number anywhere near it
              const neg = cell.delta.startsWith("-");
              const grouped = (neg ? cell.delta.slice(1) : cell.delta).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
              delta = `<span class="delta ${neg ? "neg" : "pos"}">${neg ? "-" : "+"}${esc(grouped)}</span>`;
            } else {
              const cls = cell.delta > 0 ? "pos" : "neg", sign = cell.delta > 0 ? "+" : "-";
              delta = `<span class="delta ${cls}">${sign}${esc(fmtNum(Math.abs(cell.delta)))}</span>`;
            }
          }
          const noCol = '<span class=mut>(no such column)</span>';   // one-sided column: say so, never blank
          return `<tr><td><span class=key>${esc(keyText(ch.key))}</span></td><td>${esc(cell.col)}</td><td class=c>${cell.old !== null ? esc(cell.old) : noCol}</td><td class=c>${cell.new !== null ? esc(cell.new) : noCol}</td><td>${delta}</td></tr>`;
        }).join("")).join("") + "</tbody></table>" + capNote(shown.length, d.changed.length, "changed rows");
  }
  for (const [label, cls, rowsSrc, cols] of [["Added rows", "a", d.added, d.newCols], ["Removed rows", "d", d.removed, d.oldCols]]) {
    if (!rowsSrc.length) continue;
    const shown = rowsSrc.slice(0, MAX_REPORT_ROWS);
    h += `<h2>${label}</h2><table><thead><tr><th>key</th>${cols.map(c => `<th>${esc(c)}</th>`).join("")}</tr></thead><tbody>`
      + shown.map(([k, r]) => `<tr><td class=${cls}><span class=key>${esc(keyText(k))}</span></td>${r.map(v => `<td class=${cls}>${esc(v)}</td>`).join("")}</tr>`).join("")
      + "</tbody></table>" + capNote(shown.length, rowsSrc.length, label.toLowerCase());
  }
  h += `<footer>DiffSheet &middot; compared locally, nothing was uploaded</footer>`;
  if (forFile) return `<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>DiffSheet: ${esc(oldName)} vs ${esc(newName)}</title><style>${REPORT_CSS}</style></head><body><div class=wrap>${h}</div></body></html>`;
  return h;
}

// ---------- page wiring ----------
const $ = id => document.getElementById(id);
let lastReport = null;
async function readInput(fileInput, sheetInput) {
  const f = $(fileInput).files[0];
  if (!f) throw new Error("pick both files first");
  if (f.size > MAX_INPUT) throw new Error(`${f.name} is larger than ${MAX_INPUT / 1024 / 1024} MB`);
  const buf = new Uint8Array(await f.arrayBuffer());
  if (/\.(xlsx|xlsm)$/i.test(f.name)) {
    const { grid, note } = tableFromXlsx(buf, $(sheetInput).value.trim() || null);
    return readTable(f.name, grid, note);
  }
  const { grid, note } = parseCSV(new TextDecoder().decode(buf));
  return readTable(f.name, grid, note);
}
function runDiff(oldT, newT, oldName, newName) {
  const keys = $("key").value.split(",").map(s => s.trim()).filter(Boolean);
  if (!keys.length) throw new Error("name at least one key column");
  const tolerance = parseFloat($("tol").value || "0");
  if (!isFinite(tolerance)) throw new Error("tolerance is not a number");
  const ignore = $("ignore").value.split(",").map(s => s.trim()).filter(Boolean);
  const d = diffTables(oldT, newT, keys, tolerance, ignore, $("decimal").value);
  d.notes = oldT.notes.map(n => oldName + ": " + n).concat(newT.notes.map(n => newName + ": " + n));
  $("result").innerHTML = buildReportBody(d, oldName, newName, false);
  lastReport = buildReportBody(d, oldName, newName, true);
  $("download").style.display = "";
  $("result").scrollIntoView({ behavior: "smooth" });
}
async function onCompare() {
  $("err").textContent = "";
  try {
    const oldT = await readInput("fileOld", "sheetOld");
    const newT = await readInput("fileNew", "sheetNew");
    runDiff(oldT, newT, $("fileOld").files[0].name, $("fileNew").files[0].name);
  } catch (e) { $("err").textContent = e.message; }
}
function onDownload() {
  if (!lastReport) return;
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([lastReport], { type: "text/html" }));
  a.download = "diff_report.html";
  a.click();
  URL.revokeObjectURL(a.href);
}
const DEMO_OLD = "id,name,price,qty\n1,apple,1.25,10\n2,banana,0.50,20\n3,cherry,3.00,5";
const DEMO_NEW = "id,name,price,qty\n1,apple,1.25,10\n2,banana,0.75,20\n4,date,2.10,3";
function loadDemo() {
  const oldT = readTable("products_2025.csv", parseCSV(DEMO_OLD).grid, "");
  const newT = readTable("products_2026.csv", parseCSV(DEMO_NEW).grid, "");
  $("key").value = "id";
  runDiff(oldT, newT, "products_2025.csv", "products_2026.csv");
}
document.addEventListener("DOMContentLoaded", () => {
  $("compare").addEventListener("click", onCompare);
  $("download").addEventListener("click", onDownload);
  $("demo").addEventListener("click", loadDemo);
  if (new URLSearchParams(location.search).get("demo")) loadDemo();
});
