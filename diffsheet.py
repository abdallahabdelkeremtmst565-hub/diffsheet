#!/usr/bin/env python3
"""DiffSheet - key-based diff of two CSV/XLSX files.

Compares two tables by a key column (or several): added and removed rows,
changed rows down to the cell, schema changes (added/removed columns) and
numeric deltas. Writes one self-contained HTML report. Everything runs
locally; nothing is uploaded. Standard library only.

  python3 diffsheet.py old.csv new.xlsx --key id -o report.html
  python3 diffsheet.py a.csv b.csv --key region,sku --tolerance 0.01 --ignore updated_at
Exit code 1 when the files differ, 0 when they are identical, 2 on errors.
"""
import argparse, csv, datetime, html, io, math, os, re, sys, tempfile, zipfile, zlib
from xml.etree import ElementTree as ET

__version__ = "0.1.18"

MAX_COLS, MAX_SHEETS = 1000, 50
MAX_ROW_LOAD, MAX_CELLS, PART_CAP, MAX_SHARED = 200000, 2_000_000, 50 * 1024 * 1024, 1_000_000
MAX_INPUT = 50 * 1024 * 1024          # bytes accepted for any single input file
MAX_CELL_CHARS = 5000
MAX_REPORT_ROWS = 1000                # rows shown per report section (counts always cover everything)

# ---------- loaders (kept in sync with the shared loader code) ----------
class Grid(list):
    """Rows of cells plus an optional human-readable note about truncation."""
    note = ""

def rows_from_csv(data):
    if len(data) > MAX_INPUT: raise ValueError(f"file is larger than {MAX_INPUT // 1024 // 1024} MB")
    text = data.decode("utf-8-sig", "replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")   # lone-\r and mixed endings: csv.reader only handles \n
    if "\x00" in text: raise ValueError("could not read CSV: NUL bytes - this looks like a binary file, not CSV")   # 3.13's csv accepts NUL, 3.10 rejects it: one contract on every version
    try: dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error: dialect = csv.excel
    if dialect.delimiter == ",":
        try: peek = [r for r in csv.reader(io.StringIO(text[:4096]), dialect) if any(_trim(c) for c in r)][:50]
        except csv.Error as e: raise ValueError("could not read CSV: " + str(e)[:100])   # NUL bytes and friends fail here, before the main loop
        if len(peek) > 1 and len(peek[0]) == 1 and all(len(r) == 2 and re.fullmatch(r"[+-]?[\d.]+", _trim(r[0])) and re.fullmatch(r"[+-]?\d+", _trim(r[1])) for r in peek[1:]):
            dialect = csv.excel(); dialect.delimiter = ";"   # the comma is a decimal mark (rate / 0,001 / 0,002), not a delimiter
    old = csv.field_size_limit(MAX_INPUT)   # a field can be as big as the file; the 5,000-char clip shortens it
    out = Grid(); seen = 0; width = None; wide = False; clipped = False
    try:
        for r in csv.reader(io.StringIO(text), dialect):
            if not any(_trim(c) for c in r): continue
            seen += 1
            if len(r) > MAX_COLS: wide = True; r = r[:MAX_COLS]
            width = max(width or 1, min(len(r), MAX_COLS))   # running max width: a narrow header cannot bypass the cell cap
            if len(out) <= MAX_ROW_LOAD and (len(out) + 1) * width <= MAX_CELLS:   # same kept-row rule as app.js: a row is kept only when the whole table still fits
                if max(map(len, r), default=0) > MAX_CELL_CHARS:
                    clipped = True; r = [c[:MAX_CELL_CHARS] for c in r]
                out.append(r)
    except csv.Error as e: raise ValueError("could not read CSV: " + str(e)[:100])
    finally: csv.field_size_limit(old)
    nn = []
    if wide: nn.append(f"TRUNCATED: Only the first {MAX_COLS:,} columns were loaded.")
    if len(out) < seen: nn.append(f"TRUNCATED: Only the first {len(out) - 1:,} of {seen - 1:,} data rows were loaded (limits: {MAX_ROW_LOAD:,} rows, {MAX_CELLS:,} cells).")
    if clipped: nn.append(f"TRUNCATED: Cells longer than {MAX_CELL_CHARS:,} characters were shortened.")
    out.note = " ".join(nn)
    return out

def safe_zip(data):
    if len(data) > MAX_INPUT: raise ValueError(f"file is larger than {MAX_INPUT // 1024 // 1024} MB")
    try: z = zipfile.ZipFile(io.BytesIO(data)); infos = z.infolist()
    except zipfile.BadZipFile as e: raise ValueError("bad zip file: " + str(e)[:100])   # same clean contract as every other reader error
    if len(infos) > 5000: raise ValueError("archive has too many parts")
    if sum(i.file_size for i in infos) > 200 * 1024 * 1024 or any(i.file_size > PART_CAP for i in infos): raise ValueError("archive part is too large (limit 50 MB per part)")
    if any(i.file_size > 1024 * 1024 and i.file_size > 100 * max(i.compress_size, 1) for i in infos): raise ValueError("archive looks like a zip bomb (over 100:1 compression)")
    return z

def _no_dtd(*a): raise ValueError("XML with DTD/entities is not allowed")
def _read_part(z, name, cap=PART_CAP):
    try: raw = z.open(name).read(cap + 1)
    except KeyError: raise ValueError(f"file is missing the part {name}")
    except (EOFError, zipfile.BadZipFile) as e:   # a corrupt part escapes the reader as these: one clean contract (cyber v0.1.15)
        raise ValueError("unreadable zip part: " + (str(e)[:100] or "the data ended mid-part"))
    if len(raw) > cap: raise ValueError("part too large")
    return raw

def safe_xml(raw):
    """Parse small XML but refuse any DOCTYPE/entity, in any encoding."""
    if not (raw.startswith(b"<") or raw.startswith(b"\xef\xbb\xbf<")): raise ValueError("unsupported XML encoding")
    from xml.parsers import expat
    p = expat.ParserCreate(); p.StartDoctypeDeclHandler = _no_dtd; p.EntityDeclHandler = _no_dtd
    try: p.Parse(raw, True); return ET.fromstring(raw)
    except (expat.ExpatError, ET.ParseError) as e: raise ValueError("bad XML: " + str(e)[:100])

class _Stop(Exception): pass
def stream_xml(z, name, start, end, chars):
    """Feed a zip part to expat in chunks (no tree in memory); DOCTYPE/entities refused; byte-capped."""
    from xml.parsers import expat
    p = expat.ParserCreate(namespace_separator="}"); p.StartDoctypeDeclHandler = _no_dtd; p.EntityDeclHandler = _no_dtd
    loc = lambda n: n.rsplit("}", 1)[-1]
    p.StartElementHandler = lambda n, a: start(loc(n), a); p.EndElementHandler = lambda n: end(loc(n)); p.CharacterDataHandler = chars
    try: f = z.open(name)
    except KeyError: raise ValueError(f"file is missing the part {name}")
    except (EOFError, zipfile.BadZipFile) as e:
        raise ValueError("unreadable zip part: " + (str(e)[:100] or "the data ended mid-part"))
    fed = 0; first = True
    try:
        while True:
            chunk = f.read(65536)
            if not chunk: break
            if first:
                if not (chunk.startswith(b"<") or chunk.startswith(b"\xef\xbb\xbf<")): raise ValueError("unsupported XML encoding")
                first = False
            fed += len(chunk)
            if fed > PART_CAP: raise ValueError("part too large")
            p.Parse(chunk, False)
        p.Parse(b"", True)
    except _Stop: pass
    except expat.ExpatError as e: raise ValueError("bad XML: " + str(e)[:100])
    except (EOFError, zipfile.BadZipFile) as e:   # the part can die mid-stream, not only at open (cyber v0.1.15)
        raise ValueError("unreadable zip part: " + (str(e)[:100] or "the data ended mid-part"))

def _col_index(ref):
    m = re.match(r"([A-Z]{1,3})\d*$", ref or "")
    if not m: return None
    idx = 0
    for ch in m.group(1): idx = idx * 26 + ord(ch) - 64
    if idx > MAX_COLS: raise ValueError(f"sheet has more than {MAX_COLS} columns")
    return idx - 1

def _shared_strings(z):
    out = []; st = {"in_t": False, "cur": [], "clen": 0, "clipped": False}
    def start(n, a):
        if n == "t": st["in_t"] = True
        elif n == "si": st["cur"], st["clen"] = [], 0
    def end(n):
        if n == "t": st["in_t"] = False
        elif n == "si":
            out.append("".join(st["cur"])[:5000])
            if len(out) > MAX_SHARED: raise ValueError("too many shared strings")
    def chars(d):
        if st["in_t"]:
            if st["clen"] + len(d) > 5000: st["clipped"] = True
            if st["clen"] < 5000: st["cur"].append(d); st["clen"] += len(d)
    stream_xml(z, "xl/sharedStrings.xml", start, end, chars)
    res = Grid(out); res.clipped = st["clipped"]; return res

XL_DATE_FMTS = set(range(14, 23)) | set(range(27, 37)) | {45, 46, 47} | set(range(50, 59))   # built-in date/time number formats
def _date_style_ids(z):
    """Style indexes whose number format is a date or time, so serial numbers can become ISO dates."""
    if "xl/styles.xml" not in z.namelist(): return set()
    M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    root = safe_xml(_read_part(z, "xl/styles.xml", 5_000_000))
    custom = {}
    nf = root.find(M + "numFmts")
    if nf is not None:
        for x in nf.iter(M + "numFmt"):
            try: custom[int(x.get("numFmtId"))] = x.get("formatCode", "")
            except (TypeError, ValueError): pass
    cache = {}
    def is_date(i):
        if i in cache: return cache[i]
        r = False
        if i in XL_DATE_FMTS: r = True
        else:
            code = (custom.get(i) or "")[:255].lower()   # Excel caps format codes at 255 chars: regexes below stay trivial
            if code:
                code = re.sub(r'"[^"]*"|\\.', "", code)         # quoted literals and escaped chars
                code = re.sub(r"\[[^\[\]]*\]", "", code)      # [Red], [$-409], [h] sections (linear: stops at the next "[")
                r = bool(re.search(r"[yd]", code) or re.search(r"(^|[^a-z])m{1,5}([^a-z]|$)", code))
        cache[i] = r
        return r
    out = set(); cx = root.find(M + "cellXfs")
    if cx is not None:
        xfs = list(cx.iter(M + "xf"))
        used = set()   # only formats an xf actually references are ever evaluated
        for xf in xfs:
            try: used.add(int(xf.get("numFmtId", "0")))
            except (TypeError, ValueError): pass
        for idx, xf in enumerate(xfs):
            try:
                n = int(xf.get("numFmtId", "0"))
                if n in used and is_date(n): out.add(idx)
            except (TypeError, ValueError): pass
    return out

def _xl_serial(v):
    """An Excel day serial becomes an ISO date (with time when it has a fraction); anything else is unchanged."""
    try: x = float(v)
    except ValueError: return v
    if not (0 < x < 2958466): return v   # 2958465 = 9999-12-31
    d = datetime.datetime(1899, 12, 30) + datetime.timedelta(days=x)
    return d.date().isoformat() if x == int(x) else d.strftime("%Y-%m-%d %H:%M")

def _sheet_grid(z, path, ss, date_styles=frozenset()):
    grid = Grid(); st = {"cells": None, "ref": None, "t": None, "s": None, "buf": None, "blen": 0, "tag": None, "seen": 0, "width": 0, "clipped": False}
    def start(n, a):
        if n == "row": st["cells"] = {}
        elif n == "c": st["ref"], st["t"], st["s"], st["buf"], st["blen"] = a.get("r"), a.get("t"), a.get("s"), None, 0
        elif n in ("v", "t") and st["cells"] is not None: st["tag"] = n; st["buf"] = (st["buf"] or []) if n == "t" else []; st["blen"] = st["blen"] if n == "t" else 0
    def chars(d):
        if st["tag"] and st["buf"] is not None:
            if st["blen"] + len(d) > 5000: st["clipped"] = True
            if st["blen"] < 5000: st["buf"].append(d); st["blen"] += len(d)
    def end(n):
        if n in ("v", "t"): st["tag"] = None if n == "v" else st["tag"]
        if n == "c" and st["cells"] is not None and st["buf"] is not None:
            i = _col_index(st["ref"])
            if i is not None:
                val = "".join(st["buf"])[:5000]
                if st["t"] == "s":
                    val = ss[int(val)] if re.fullmatch(r"[0-9]+", val) and int(val) < len(ss) else ""   # an invalid reference (negative, non-integer, out of range) is empty - never Python's wrapped negative index, which FABRICATES the last string (Pally v0.1.16); identical rule in app.js
                elif st["t"] in (None, "n") and val and st["s"] is not None:
                    try:
                        if int(st["s"]) in date_styles: val = _xl_serial(val)
                    except ValueError: pass
                if val != "": st["cells"][i] = val
        elif n == "row" and st["cells"]:
            st["seen"] += 1; width = max(st["cells"]) + 1; st["width"] = max(st["width"], width)
            if len(grid) <= MAX_ROW_LOAD and (len(grid) + 1) * max(st["width"], 1) <= MAX_CELLS: grid.append([st["cells"].get(k, "") for k in range(width)])
            elif st["seen"] > MAX_ROW_LOAD + 50: raise _Stop()
            st["cells"] = None
    stream_xml(z, path, start, end, chars)
    if st["seen"] > len(grid): grid.note = f"TRUNCATED: Only the first {len(grid) - 1:,} data rows were loaded (limits: {MAX_ROW_LOAD:,} rows, {MAX_CELLS:,} cells)."
    if st["clipped"]: grid.clipped = True
    return grid

def tables_from_xlsx(data):
    z = safe_zip(data); out = {}
    ss = _shared_strings(z) if "xl/sharedStrings.xml" in z.namelist() else []
    ds = _date_style_ids(z)
    wb = safe_xml(_read_part(z, "xl/workbook.xml", 5_000_000))
    rel = {r.get("Id"): r.get("Target") for r in safe_xml(_read_part(z, "xl/_rels/workbook.xml.rels", 5_000_000))}
    rid = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    skipped = 0
    for n_sheet, sh in enumerate(wb.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}sheet")):
        if n_sheet >= MAX_SHEETS: skipped += 1; continue
        target = (rel.get(sh.get(rid)) or "").lstrip("/")
        if not target: continue
        out[sh.get("name") or f"sheet{n_sheet + 1}"] = _sheet_grid(z, target if target.startswith("xl/") else "xl/" + target, ss, ds)
    if skipped and out: g = next(iter(out.values())); g.note = (g.note + f" TRUNCATED: {skipped} more sheet(s) were not read (limit {MAX_SHEETS}).").strip()
    if getattr(ss, "clipped", False) or any(getattr(g, "clipped", False) for g in out.values()):
        for g in out.values(): g.note = (g.note + f" TRUNCATED: Cells longer than {MAX_CELL_CHARS:,} characters were shortened.").strip()
    return out

# Number parsing is vendored from the shared numparse module (identical copy in DataLens, ReportKit, DiffSheet).
from numparse import num, num_eu, column_decimal_comma, parse_column, _trim, clean as npclean   # _trim = JS trim: str.strip() also strips \x1c-\x1f, trim() does not
if hasattr(sys, "set_int_max_str_digits"):   # 3.10.7+/3.11+: the default 4300-digit int-str cap is below the 5000-char cell cap (cyber v0.1.15)
    sys.set_int_max_str_digits(max(6400, sys.get_int_max_str_digits()))
BIGINT_RE = re.compile(r"^[+-]?\d+$")
def _big_int(raw, dc):
    """An integer with more than 15 significant digits: a double cannot hold it exactly (9007199254740993 and ...994 both read as ...992),
    so it is compared exactly as an int, never through float (Pally)."""
    s = _trim(str(raw))
    if not s: return None
    s = npclean(s, dc)
    if not BIGINT_RE.fullmatch(s): return None
    if len(s.lstrip("+-").lstrip("0") or "0") <= 15: return None
    try: return int(s)
    except ValueError:   # an interpreter where the int-str cap still rejects this many digits: fall back to canonical
        neg = s.startswith("-")   # text (sign + digits, no leading zeros) - exact equality without any int at all
        digits = s.lstrip("+-").lstrip("0") or "0"
        return ("-" + digits) if neg and digits != "0" else digits

def _huge_int(ds):
    """Sign+digits text as an int, chunked under the int-str cap: an exponent or mantissa of ANY length parses exactly
    (a 6401-digit exponent must not raise ValueError - Pally v0.1.17). Mirrors BigInt(text) in app.js, which has no cap."""
    neg = ds.startswith("-"); ds = ds.lstrip("+-").lstrip("0") or "0"
    v = 0
    for i in range(0, len(ds), 4000): v = v * 10 ** min(4000, len(ds) - i) + int(ds[i:i + 4000])   # each chunk is under the cap
    return -v if neg else v

def _huge_str(v):
    """str() for ints of any length (the int-str cap applies to OUTPUT too). Mirrors BigInt.toString() in app.js."""
    if -10 ** 4000 < v < 10 ** 4000: return str(v)
    neg = v < 0; v = abs(v); parts = []
    while v: v, r = divmod(v, 10 ** 4000); parts.append(str(r).zfill(4000))
    return ("-" if neg else "") + ("".join(reversed(parts)).lstrip("0") or "0")

BIGDEC_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")
def _canon_dec(s):
    """A number as canonical sign+digits+exponent text: equal values canonize equal however they were written
    (1.0 and 1.00 agree; 1.0000000000000001 and 1.0000000000000000 differ). Mirrors canonDec in app.js EXACTLY (Pally v0.1.16)."""
    neg = s.startswith("-"); s = s.lstrip("+-")
    mant, _, exp = s.lower().partition("e")
    e = _huge_int(exp) if exp else 0   # chunked: a >6400-digit exponent must not raise (Pally v0.1.17); JS uses BigInt
    ip, _, fp = mant.partition(".")
    digits = (ip + fp).lstrip("0"); e -= len(fp)
    stripped = digits.rstrip("0"); e += len(digits) - len(stripped)
    if not stripped: return "0e0"
    return ("-" if neg else "") + stripped + "e" + _huge_str(e)

def _big_dec(raw, dc):
    """A non-integer with more than 15 significant digits: a double rounds it (1.0000000000000001 and 1.0000000000000000
    both read as 1.0), so it is compared exactly as canonical decimal text, never through float (Pally v0.1.16)."""
    s = _trim(str(raw))
    if not s: return None
    s = npclean(s, dc)
    if not BIGDEC_RE.fullmatch(s): return None
    mant = s.lower().split("e")[0].lstrip("+-").replace(".", "")
    if len(mant.lstrip("0") or "0") <= 15: return None
    return _canon_dec(s)

def _exact_num(raw, dc):
    x = _big_int(raw, dc)
    return x if x is not None else _big_dec(raw, dc)

def _canon_parts(c):
    neg = c.startswith("-"); s = c[1:] if neg else c
    ds, _, es = s.partition("e")
    return neg, ds, _huge_int(es)

def _exact_within_tol(ea, eb, tolerance):
    """Exact |a-b| <= tol for exact-path values (canonical decimal text or ints), never through float (Pally v0.1.17:
    the exact path used to be equality-only, so 1.0000000000000001 vs 1.0000000000000000 differed even with --tolerance 0.01).
    Mirrors exactWithinTol in app.js EXACTLY."""
    ca = ea if type(ea) is str else _canon_dec(str(ea))
    cb = eb if type(eb) is str else _canon_dec(str(eb))
    if ca == cb: return True   # canonical equality (all that tolerance 0 ever does)
    if not math.isfinite(tolerance): return tolerance > 0   # +inf absorbs everything (the float path's rule); nan/negative never match
    if tolerance <= 0: return False
    (na, da, xa), (nb, db, xb), (_, dt, xt) = _canon_parts(ca), _canon_parts(cb), _canon_parts(_canon_dec(str(tolerance)))
    adjA, adjB = xa + len(da), xb + len(db)   # adjusted exponents: |a| is about 10^(adjA-1)
    cap = max(1000000, 4 * (len(da) + len(db)) + 4000)   # materialization stays proportional to the input
    if abs(xa - xb) > cap:   # exponent strings 7+ digits: aligning would need 10**(astronomical) - decide by magnitude
        return adjA < -1000 and adjB < -1000   # both below 1e-1000 << the smallest float tolerance; otherwise the larger one dwarfs any float tol
    if max(xa, xb, xt) - min(xa, xb, xt) > cap:   # a SHARED huge exponent makes the ALIGNMENT scale, not the gap, astronomical (cyber v0.1.18): never materialize 10**(xa-emin)
        if xt - max(xa, xb) > len(da) + len(db) + 1: return True   # the tolerance scale dwarfs both operands: |a-b| < 10**(max(adjA,adjB)+1) <= 10**xt <= tol
        if min(xa, xb) - xt > len(dt) + 1: return False   # both operands dwarf the tolerance: aligned, their difference is a nonzero integer >= 10**(min(xa,xb)-xt) >> dt
        # otherwise the margins are indecisive only because the operand gap is ~cap: every shift below is <= cap + digits + 18, so aligning stays bounded
    emin = min(xa, xb, xt)
    va = (-1 if na else 1) * _huge_int(da) * 10 ** (xa - emin)   # aligned to one integer scale: exact on both engines
    vb = (-1 if nb else 1) * _huge_int(db) * 10 ** (xb - emin)
    vt = _huge_int(dt) * 10 ** (xt - emin)
    return abs(va - vb) <= vt

# ---------- table reading ----------
def read_table(filename, data, sheet=None):
    """Returns (columns, rows, notes list). Headers keep their original text; duplicates get a suffix and a note."""
    if filename.lower().endswith((".xlsx", ".xlsm")):
        try: tabs = tables_from_xlsx(data)
        except (NotImplementedError, RuntimeError, OSError, zlib.error, zipfile.BadZipFile) as e:   # zipfile/zlib reject a hostile container with these; BadZipFile escapes part OPEN (name/CRC mismatch), OSError escapes the decompressor mid-part ("Invalid data stream")
            raise ValueError(f"{filename}: not a supported xlsx file: {str(e)[:120]}") from None
        if not tabs: raise ValueError(f"{filename}: no sheets found")
        name = sheet or next(iter(tabs))
        if name not in tabs: raise ValueError(f"{filename}: sheet {name!r} not found (available: {', '.join(tabs)})")
        g = tabs[name]
    else:
        if sheet: raise ValueError("--sheet only applies to XLSX files")
        g = rows_from_csv(data)
    if len(g) < 1: raise ValueError(f"{filename}: empty table")
    notes = [n for n in [getattr(g, "note", "")] if n]
    cols = []; used = set()
    for i, h in enumerate(g[0]):
        h = _trim(str(h)) or f"col_{i + 1}"
        if h in used:   # loop until unique: a renamed duplicate must never collide with a real or renamed header
            base, n = h, 2
            while f"{base}_{n}" in used: n += 1
            h = f"{base}_{n}"
            notes.append(f"Column {base!r} appears more than once; the later one is read as {h!r}.")
        used.add(h); cols.append(h)
    widest = max((len(r) for r in g[1:]), default=0)
    if widest > len(cols):   # ragged rows: WIDEN with generated names - the extra cells are data, never silently sliced away
        ragged = sum(1 for r in g[1:] if len(r) > len(cols))
        for k in range(len(cols) + 1, widest + 1):
            name, n = f"col_{k}", 2
            while name in used: name = f"col_{k}_{n}"; n += 1
            used.add(name); cols.append(name)
        notes.append(f"{ragged} row(s) had more cells than the header; the table widened to {len(cols)} columns and kept every extra cell (new columns named col_*).")
    body = [(r + [""] * (len(cols) - len(r)))[:len(cols)] for r in g[1:]]
    return cols, body, notes

# ---------- diff ----------
def fmt_num(x):
    """Compact number text without float noise: 3.0 -> '3', 0.30000000000000004 -> '0.3' when exact."""
    if x is None: return ""
    if isinstance(x, int): return f"{x:,}"   # an exact big-int delta: every digit shown
    if x == int(x) and abs(x) < 1e15: return str(int(x))
    return f"{x:.10g}"

def diff_tables(old, new, keys, tolerance=0.0, ignore=(), decimal="auto"):
    oc, orows, onotes = old; nc, nrows, nnotes = new
    if tolerance < 0: raise ValueError("--tolerance cannot be negative")
    ignore = set(ignore)
    for k in keys:
        for label, cols in (("old", oc), ("new", nc)):
            if k not in cols:
                shown = ", ".join(cols[:20]) + (f" ... and {len(cols) - 20:,} more" if len(cols) > 20 else "")
                raise ValueError(f"key column {k!r} not found in the {label} file (columns: {shown})")
    oi = {c: i for i, c in enumerate(oc)}; ni = {c: i for i, c in enumerate(nc)}
    keys_ig = [k for k in keys if k in ignore]
    if keys_ig: raise ValueError("key columns cannot be ignored: " + ", ".join(keys_ig))
    added_cols = [c for c in nc if c not in oi and c not in ignore]
    removed_cols = [c for c in oc if c not in ni and c not in ignore]
    common = [c for c in oc if c in ni and c not in ignore and c not in keys]

    def keymap(cols, rows, idx, label):
        m = {}; dups = []
        for rn, r in enumerate(rows):
            k = tuple(r[idx[c]] for c in keys)   # a tuple, not a joined string: no separator can collide with cell text
            if k in m:
                if len(dups) < 10: dups.append(k)
            else: m[k] = rn
        if dups:
            shown = ", ".join(" / ".join(repr(x) for x in k) for k in dups[:5])
            raise ValueError(f"duplicate key(s) in the {label} file: {shown}{' ...' if len(dups) > 5 else ''}. Keys must be unique; pick more key columns.")
        return m
    om = keymap(oc, orows, oi, "old"); nm = keymap(nc, nrows, ni, "new")

    added = [k for k in nm if k not in om]
    removed = [k for k in om if k not in nm]
    both = [k for k in nm if k in om]

    parsed = {}; dc_notes = []; exact = {}; prec_notes = []
    for c in common:
        ov, od = parse_column([r[oi[c]] for r in orows], decimal)
        nv, nd = parse_column([r[ni[c]] for r in nrows], decimal)
        parsed[c] = (ov, nv)
        if od or nd: dc_notes.append(c)
        eov = [_exact_num(v, od) for v in (r[oi[c]] for r in orows)]
        env = [_exact_num(v, nd) for v in (r[ni[c]] for r in nrows)]
        if any(x is not None for x in eov) or any(x is not None for x in env):
            exact[c] = (eov, env); prec_notes.append(c)   # at least one >15-significant-digit number: this column gets exact comparison

    changed = []
    for k in both:
        orow = orows[om[k]]; nrow = nrows[nm[k]]; cells = []
        for c in common:
            a_raw = orow[oi[c]]; b_raw = nrow[ni[c]]
            a = parsed[c][0][om[k]]; b = parsed[c][1][nm[k]]
            ea = eb = None
            if c in exact: ea, eb = exact[c][0][om[k]], exact[c][1][nm[k]]
            if ea is not None or eb is not None:   # a >15-digit integer: exact comparison, the float would lie (Pally)
                if ea is not None and eb is not None:
                    if type(ea) is int and type(eb) is int:
                        if abs(ea - eb) <= int(tolerance): continue   # integers: a fractional tolerance changes nothing at this scale
                        cells.append({"col": c, "old": a_raw, "new": b_raw, "delta": eb - ea})
                    else:   # a decimal past 15 significant digits, a mixed pair, or canonical text past the int-str cap:
                        if _exact_within_tol(ea, eb, tolerance): continue   # exact arithmetic, tolerance honored (v0.1.17), no delta digits at this scale
                        cells.append({"col": c, "old": a_raw, "new": b_raw, "delta": None})
                else:
                    if a_raw == b_raw: continue
                    if _trim(a_raw) == "" and _trim(b_raw) == "": continue   # None and "" are both empty
                    cells.append({"col": c, "old": a_raw, "new": b_raw, "delta": None})
            elif a is not None and b is not None:
                if abs(a - b) <= tolerance: continue
                cells.append({"col": c, "old": a_raw, "new": b_raw, "delta": b - a})
            else:
                if a_raw == b_raw: continue
                if _trim(a_raw) == "" and _trim(b_raw) == "": continue   # None and "" are both empty
                cells.append({"col": c, "old": a_raw, "new": b_raw, "delta": None})
        for c in removed_cols:   # columns only one side has: the values are still data - show them in the row details
            v = orow[oi[c]]
            if _trim(v) != "": cells.append({"col": c, "old": v, "new": None, "delta": None})
        for c in added_cols:
            v = nrow[ni[c]]
            if _trim(v) != "": cells.append({"col": c, "old": None, "new": v, "delta": None})
        if cells: changed.append({"key": k, "cells": cells})

    return {
        "keys": keys, "tolerance": tolerance, "ignore": sorted(ignore), "decimal": decimal,
        "old_rows": len(orows), "new_rows": len(nrows),
        "added": [(k, nrows[nm[k]]) for k in added], "removed": [(k, orows[om[k]]) for k in removed],
        "changed": changed, "added_cols": added_cols, "removed_cols": removed_cols,
        "old_cols": oc, "new_cols": nc,
        "dc_cols": dc_notes, "notes": onotes + nnotes, "precision_cols": prec_notes,
    }

def is_different(d):
    return bool(d["added"] or d["removed"] or d["changed"] or d["added_cols"] or d["removed_cols"])

def key_text(k): return " | ".join(k)   # keys are tuples of the key cells (unambiguous; no separator trickery)

# ---------- HTML report ----------
CSS = """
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
"""

def _table(headers, rows, cell_class=None):
    """HTML table; cell_class(r, c) gives a td class. Everything escaped."""
    out = ["<table><thead><tr>" + "".join(f"<th>{html.escape(h)}</th>" for h in headers) + "</tr></thead><tbody>"]
    for r in rows:
        out.append("<tr>")
        for c, v in enumerate(r):
            cls = cell_class(r, c) if cell_class else None
            out.append(f'<td class="{cls}">{v}</td>' if cls else f"<td>{v}</td>")
        out.append("</tr>")
    out.append("</tbody></table>")
    return "".join(out)

def _cap_note(shown, total, what):
    return f'<p class="cap">Showing the first {shown:,} of {total:,} {what}. The counts above cover everything.</p>' if total > shown else ""

def render_html(d, old_name, new_name):
    e = html.escape
    parts = ["<!doctype html><html lang=en><head><meta charset=utf-8>",
             '<meta name=viewport content="width=device-width,initial-scale=1">',
             f"<title>DiffSheet: {e(old_name)} vs {e(new_name)}</title><style>{CSS}</style></head><body><div class=wrap>",
             f"<h1>Diff report</h1><p class=sub><code>{e(old_name)}</code> (old) vs <code>{e(new_name)}</code> (new) &middot; key: <code>{e(', '.join(d['keys']))}</code>"
             f" &middot; tolerance: {fmt_num(d['tolerance']) or '0'}"
             + (f" &middot; ignored: <code>{e(', '.join(d['ignore']))}</code>" if d["ignore"] else "")
             + (f" &middot; decimal mark: {e(d['decimal'])}" if d["decimal"] != "auto" else "")
             + f"<br>Made {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')} by DiffSheet {__version__} &middot; {d['old_rows']:,} rows old, {d['new_rows']:,} rows new</p>"]
    for n in d["notes"]: parts.append(f'<p class="warn">{e(n)}</p>')
    if d["dc_cols"]:
        parts.append(f'<p class="warn">These columns were read with a comma as the decimal mark (for example 1,25 = 1.25): {e(", ".join(d["dc_cols"]))}. If that is wrong, rerun with --decimal dot or --decimal comma.</p>')
    if d["precision_cols"]:
        parts.append(f'<p class="warn">Numbers with more than 15 significant digits were compared exactly (a float would lose digits) in: {e(", ".join(d["precision_cols"]))}.</p>')
    n_cells = sum(len(c["cells"]) for c in d["changed"])
    n_schema = len(d["added_cols"]) + len(d["removed_cols"])
    if not is_different(d):
        if any("TRUNCATED:" in n for n in d["notes"]):   # same rule as the CLI verdict: any cap-driven truncation means Unclear, never "No differences"
            parts.append('<p class="warn"><b>Unclear:</b> no difference in the loaded data, but the notes above list data that was not loaded - a difference past the loaded part would not be seen. The files may differ.</p>')
        else:
            parts.append('<p class="ok">No differences. The two files match on every shared row, column and key.</p>')
    parts.append('<div class=cards>'
        f'<div class=card><b>{len(d["added"]):,}</b><span>added rows</span></div>'
        f'<div class=card><b>{len(d["removed"]):,}</b><span>removed rows</span></div>'
        f'<div class=card><b>{len(d["changed"]):,}</b><span>changed rows</span></div>'
        f'<div class=card><b>{n_cells:,}</b><span>changed cells</span></div>'
        f'<div class=card><b>{n_schema:,}</b><span>schema changes</span></div></div>')
    if n_schema:
        body = "".join(f'<tr><td class=a>added</td><td>{e(c)}</td><td>only in the new file</td></tr>' for c in d["added_cols"])
        body += "".join(f'<tr><td class=d>removed</td><td>{e(c)}</td><td>only in the old file</td></tr>' for c in d["removed_cols"])
        parts.append(f"<h2>Schema changes</h2><table><thead><tr><th>change</th><th>column</th><th>where</th></tr></thead><tbody>{body}</tbody></table>")
    if d["changed"]:
        rows = []
        for ch in d["changed"][:MAX_REPORT_ROWS]:
            for cell in ch["cells"]:
                delta = ""
                if cell["delta"] is not None:
                    s = fmt_num(abs(cell["delta"])); sign = "+" if cell["delta"] > 0 else "-"
                    cls = "pos" if cell["delta"] > 0 else "neg"
                    delta = f'<span class="delta {cls}">{sign}{e(s)}</span>'
                no_old = '<span class=mut>(no such column)</span>'   # one-sided column: say so, never blank
                no_new = no_old
                rows.append([f'<span class=key>{e(key_text(ch["key"]))}</span>', e(cell["col"]), e(cell["old"]) if cell["old"] is not None else no_old, e(cell["new"]) if cell["new"] is not None else no_new, delta])
        parts.append("<h2>Changed rows</h2>" + _table(["key", "column", "old value", "new value", "delta"], rows, lambda r, c: "c" if c in (2, 3) else None))
        parts.append(_cap_note(len(d["changed"][:MAX_REPORT_ROWS]), len(d["changed"]), "changed rows"))
    for label, cls, rows_src, cols in (("Added rows", "a", d["added"], d["new_cols"]), ("Removed rows", "d", d["removed"], d["old_cols"])):
        if not rows_src: continue
        shown = rows_src[:MAX_REPORT_ROWS]
        rows = [[f'<span class=key>{e(key_text(k))}</span>'] + [e(v) for v in r] for k, r in shown]
        parts.append(f"<h2>{label}</h2>" + _table(["key"] + cols, rows, lambda r, c, cls=cls: cls if c else None))
        parts.append(_cap_note(len(shown), len(rows_src), label.lower()))
    parts.append(f'<footer>DiffSheet {__version__} &middot; compared locally, nothing was uploaded</footer></div></body></html>')
    return "".join(parts)

# ---------- CLI ----------
def main(argv=None):
    p = argparse.ArgumentParser(prog="diffsheet", description="Key-based diff of two CSV/XLSX files into one HTML report. Local only, nothing uploaded.")
    p.add_argument("old", help="old file (CSV or XLSX)")
    p.add_argument("new", help="new file (CSV or XLSX)")
    p.add_argument("--key", required=True, help="key column(s), comma-separated, unique per row")
    p.add_argument("--tolerance", type=float, default=0.0, help="numbers closer than this count as equal (default 0)")
    p.add_argument("--ignore", default="", help="comma-separated columns to skip")
    p.add_argument("--decimal", choices=["auto", "comma", "dot"], default="auto", help="decimal mark: auto per column (default), force comma, or force dot")
    p.add_argument("--sheet", help="sheet name for XLSX inputs (default: first sheet)")
    p.add_argument("-o", "--output", default="diff_report.html", help="report path (default diff_report.html)")
    p.add_argument("--version", action="version", version=f"DiffSheet {__version__}")
    a = p.parse_args(argv)
    try:
        keys = [_trim(k) for k in a.key.split(",") if _trim(k)]
        if not keys: raise ValueError("--key names no columns")
        if not math.isfinite(a.tolerance) or a.tolerance < 0: raise ValueError("--tolerance must be a finite number >= 0")
        ignore = [_trim(c) for c in a.ignore.split(",") if _trim(c)]
        out_real = os.path.realpath(a.output)
        if out_real in (os.path.realpath(a.old), os.path.realpath(a.new)):
            raise ValueError("the report path is one of the input files; writing it would destroy the input: " + a.output)
        for path in (a.old, a.new):   # check the size BEFORE reading: a huge file never enters memory
            if os.path.getsize(path) > MAX_INPUT: raise ValueError(f"{path}: larger than {MAX_INPUT // 1024 // 1024} MB")
        def read_capped(path):
            with open(path, "rb") as f: d = f.read(MAX_INPUT + 1)   # cap the bytes read: a file that grows after the size check is still refused
            if len(d) > MAX_INPUT: raise ValueError(f"{path}: larger than {MAX_INPUT // 1024 // 1024} MB")
            return d
        old_data = read_capped(a.old); new_data = read_capped(a.new)
        old = read_table(a.old, old_data, a.sheet)
        new = read_table(a.new, new_data, a.sheet)
        d = diff_tables(old, new, keys, a.tolerance, ignore, a.decimal)
        d["notes"] = [f"{a.old}: {n}" for n in old[2]] + [f"{a.new}: {n}" for n in new[2]]   # say which file each note belongs to
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(a.output)), prefix=".diffsheet-", suffix=".tmp")   # exclusive, random, same dir: no predictable path for a symlink attack
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f: f.write(render_html(d, a.old, a.new))
            os.replace(tmp, a.output)   # a crash mid-write never leaves a half-written report
        except BaseException:
            try: os.unlink(tmp)
            except OSError: pass
            raise
    except (ValueError, OSError, zipfile.BadZipFile) as e:
        print("error: " + str(e), file=sys.stderr); return 2
    n_cells = sum(len(c["cells"]) for c in d["changed"])
    print(f"old: {d['old_rows']:,} rows, new: {d['new_rows']:,} rows")
    print(f"added {len(d['added']):,}, removed {len(d['removed']):,}, changed {len(d['changed']):,} rows ({n_cells:,} cells)")
    if d["added_cols"]: print("columns added: " + ", ".join(d["added_cols"]))
    if d["removed_cols"]: print("columns removed: " + ", ".join(d["removed_cols"]))
    print("report: " + a.output)
    if d["precision_cols"]: print("note: numbers with more than 15 significant digits were compared exactly (a float would lose digits) in: " + ", ".join(d["precision_cols"]))
    if is_different(d): print("DIFFERENT"); return 1
    trunc = [n for n in d["notes"] if "TRUNCATED:" in n]   # any cap-driven truncation can hide a difference, so IDENTICAL would be a lie
    if trunc:
        print("UNCLEAR: no difference in the loaded data, but " + " ".join(trunc) + " A difference past the loaded part would not be seen. The files may differ.")
        return 2
    print("IDENTICAL"); return 0

if __name__ == "__main__":
    sys.exit(main())
