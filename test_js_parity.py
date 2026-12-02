"""Python-vs-JS numparse parity fuzz: the browser page (app.js num()) and the vendored numparse.py
must reach the same verdict on the same bytes. Generates the seeded corpus with Python, evaluates it
in node against app.js, and compares every result. Skips when node is not installed."""
import json, os, shutil, subprocess, tempfile, unittest

from numparse import num, num_eu
from test_numparse_diff import corpus

def _importable(mod):
    try:
        __import__(mod); return True
    except ImportError: return False


def _dep_gate(ok, what):
    """CI must never SILENTLY skip a parity/browser test (Pally v0.1.17): with DS_REQUIRE_BROWSER_TESTS=1 a missing
    dependency raises at decoration time, failing the whole run instead of letting the class skip green."""
    if not ok and os.environ.get("DS_REQUIRE_BROWSER_TESTS") == "1":
        raise RuntimeError("DS_REQUIRE_BROWSER_TESTS=1 but " + what + " - a skipped parity/browser test fails CI")
    return ok


HARNESS = r"""
;(function () {
  const fs = require("fs");
  const corpus = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
  const out = corpus.map(v => [num(v, false), num(v, true)]);
  fs.writeFileSync(process.argv[3], JSON.stringify(out));
})();
"""


def run_js(cases):
    """Evaluate app.js num() over the cases in node. app.js touches the DOM only inside its
    DOMContentLoaded callback, so a document stub is all it needs to load."""
    appjs = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.js")
    with tempfile.TemporaryDirectory() as td:
        corpus_p, out_p, script_p = (os.path.join(td, n) for n in ("corpus.json", "out.json", "harness.js"))
        with open(corpus_p, "w") as f: json.dump(cases, f)
        with open(appjs) as f: src = f.read()
        with open(script_p, "w") as f:
            f.write("global.document = { addEventListener: function () {} };\n" + src + HARNESS)
        subprocess.run(["node", script_p, corpus_p, out_p], check=True, timeout=120)
        with open(out_p) as f: return json.load(f)


@unittest.skipUnless(_dep_gate(bool(shutil.which("node")), "node is not installed"), "node is not installed")
class TestJsParity(unittest.TestCase):
    def test_num_and_num_eu_match_the_browser_copy(self):
        cases = corpus(20261202) + corpus(99)[:2000]   # 22k fuzz cases, deterministic
        js = run_js(cases)
        self.assertEqual(len(js), len(cases))
        bad = []
        for v, (js_num, js_eu) in zip(cases, js):
            # json parses JS integer-formatted doubles (4231607720137562600) as int: float() both sides
            js_num = None if js_num is None else float(js_num)
            js_eu = None if js_eu is None else float(js_eu)
            py_num, py_eu = num(v), num_eu(v)
            if (py_num is None) != (js_num is None) or (py_num is not None and py_num != js_num):
                bad.append(("num", v, py_num, js_num))
            if (py_eu is None) != (js_eu is None) or (py_eu is not None and py_eu != js_eu):
                bad.append(("num_eu", v, py_eu, js_eu))
            if len(bad) >= 10: break
        self.assertEqual(bad, [], "py/JS divergence (fn, input, python, js)")



HARNESS2 = r"""
;(function () {
  const fs = require("fs");
  const req = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
  const t1 = readTable("f.csv", req.headers, "");
  const oldT = readTable("o.csv", req.oldG, ""), newT = readTable("n.csv", req.newG, "");
  const r = diffTables(oldT, newT, req.keys, 0, [], "auto");
  const rag = readTable("g.csv", req.ragged, "");
  const oneS = diffTables(rag, readTable("g2.csv", req.twocol, ""), ["a"], 0, [], "auto");
  fs.writeFileSync(process.argv[3], JSON.stringify({
    cols: t1.cols,
    changed: r.changed.map(c => [keyText(c.key), c.cells.map(x => [x.col, x.old, x.new])]),
    oldRows: r.oldRows, newRows: r.newRows,
    ragCols: rag.cols, ragBody: rag.body, ragNotes: rag.notes,
    oneSided: oneS.changed.map(c => [keyText(c.key), c.cells.map(x => [x.col, x.old, x.new])])
  }));
})();
"""


@unittest.skipUnless(_dep_gate(bool(shutil.which("node")), "node is not installed"), "node is not installed")
class TestJsDedupAndKeys(unittest.TestCase):
    """The header-dedup and composite-key fixes must behave identically in the browser copy (Pally v0.1.6 blocker)."""

    def test_dedup_and_key_parity(self):
        us = "\u001f"
        req = {
            "headers": [["id", "id", "id_2"], ["1", "a", "x"]],
            "oldG": [["k1", "k2", "v"], ["x" + us + "y", "z", "1"], ["x", "y" + us + "z", "2"]],
            "newG": [["k1", "k2", "v"], ["x" + us + "y", "z", "1"], ["x", "y" + us + "z", "3"]],
            "keys": ["k1", "k2"],
            "ragged": [["a", "b"], ["1", "2"], ["3", "4", "99"]],
            "twocol": [["a", "b"], ["1", "2"], ["3", "4"]],
        }
        import diffsheet as d, json as J
        with tempfile.TemporaryDirectory() as td:
            req_p, out_p, script_p = (os.path.join(td, n) for n in ("req.json", "out.json", "h.js"))
            with open(req_p, "w") as f: J.dump(req, f)
            appjs = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.js")
            with open(appjs) as f: src = f.read()
            with open(script_p, "w") as f: f.write("global.document = { addEventListener: function () {} };\n" + src + HARNESS2)
            subprocess.run(["node", script_p, req_p, out_p], check=True, timeout=120)
            with open(out_p) as f: js = J.load(f)
        self.assertEqual(js["cols"], ["id", "id_2", "id_2_2"])   # no aliasing in the browser either
        to = d.read_table("o.csv", ("k1,k2,v\n" + "x" + us + "y,z,1\n" + "x,y" + us + "z,2\n").encode())
        tn = d.read_table("n.csv", ("k1,k2,v\n" + "x" + us + "y,z,1\n" + "x,y" + us + "z,3\n").encode())
        py = d.diff_tables(to, tn, ["k1", "k2"])
        py_changed = [[d.key_text(c["key"]), [[x["col"], x["old"], x["new"]] for x in c["cells"]]] for c in py["changed"]]
        self.assertEqual(js["changed"], py_changed)
        self.assertEqual((js["oldRows"], js["newRows"]), (2, 2))
        pyr = d.read_table("g.csv", b"a,b\n1,2\n3,4,99\n")
        self.assertEqual(js["ragCols"], pyr[0])   # ragged widening identical in the browser copy
        self.assertEqual(js["ragBody"], pyr[1])
        self.assertTrue(any("widened" in n for n in js["ragNotes"]), js["ragNotes"])
        pyo = d.diff_tables(pyr, d.read_table("g2.csv", b"a,b\n1,2\n3,4\n"), ["a"])   # one-sided col_3 cells identical in the browser copy
        self.assertEqual(js["oneSided"], [[d.key_text(c["key"]), [[x["col"], x["old"], x["new"]] for x in c["cells"]]] for c in pyo["changed"]])


@unittest.skipUnless(_dep_gate(bool(shutil.which("node")), "node is not installed"), "node is not installed")
class CapNotesParity(unittest.TestCase):
    """With the caps shrunk, the Python and JS loaders must truncate identically and say so with the same note."""

    CASES = [
        ("row cap", "a,b\n" + "1,2\n" * 10, {"MAX_ROWS": 3}, {"MAX_ROW_LOAD": 3}),
        ("column cap", "a,b,c,d\n1,2,3,4\n5,6,7,8\n", {"MAX_COLS": 2}, {"MAX_COLS": 2}),
        ("cell count cap", "a,b\n" + "1,2\n" * 10, {"MAX_CELLS": 4}, {"MAX_CELLS": 4}),
        ("cell length cap", "a\n" + "x" * 30 + "\n", {"MAX_CELL_CHARS": 10}, {"MAX_CELL_CHARS": 10}),
        ("no truncation", "a,b\n1,2\n", {"MAX_ROWS": 50}, {"MAX_ROW_LOAD": 50}),
    ]

    def test_cap_grids_and_notes_match(self):
        import json, subprocess, tempfile, os
        import diffsheet as d
        for name, text, js_caps, py_caps in self.CASES:
            with self.subTest(case=name):
                saved = {k: getattr(d, k) for k in py_caps}
                for k, v in py_caps.items(): setattr(d, k, v)
                try: g = d.rows_from_csv(text.encode())
                finally:
                    for k, v in saved.items(): setattr(d, k, v)
                py = {"grid": [list(r) for r in g], "note": getattr(g, "note", "")}
                here = os.path.dirname(os.path.abspath(__file__))
                with open(os.path.join(here, "app.js")) as f: src = f.read()
                driver = ("global.window = {DIFFSHEET_CAPS: " + json.dumps(js_caps) + "};\n"
                          "global.document = { addEventListener: function () {} };\n"   # app.js touches the DOM only inside its DOMContentLoaded callback
                          + src +
                          ";const fs = require('fs');"
                          "const g = parseCSV(fs.readFileSync(process.argv[2], 'utf8'));"
                          "console.log(JSON.stringify({grid: g.grid, note: g.note}));")
                with tempfile.TemporaryDirectory() as td:
                    sp, cp = os.path.join(td, "d.js"), os.path.join(td, "in.csv")
                    open(sp, "w").write(driver); open(cp, "w").write(text)
                    out = subprocess.run(["node", sp, cp], check=True, capture_output=True, text=True, timeout=60)
                js = json.loads(out.stdout)
                self.assertEqual(py["grid"], js["grid"], "grids diverge")
                self.assertEqual(py["note"], js["note"], "notes diverge")
                if name != "no truncation": self.assertTrue(js["note"].startswith("TRUNCATED:"), js["note"])


HARNESS_BIGINT = r"""
;(function () {
  const fs = require("fs");
  const req = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
  const out = req.cases.map(c => {
    const oldT = readTable("o.csv", c.oldG, ""), newT = readTable("n.csv", c.newG, "");
    const r = diffTables(oldT, newT, ["id"], c.tolerance || 0, [], c.decimal || "auto");
    return {
      changed: r.changed.map(ch => [keyText(ch.key), ch.cells.map(x => [x.col, x.old, x.new, x.delta === null ? null : String(x.delta)])]),
      precisionCols: r.precisionCols
    };
  });
  fs.writeFileSync(process.argv[3], JSON.stringify(out));
})();
"""


@unittest.skipUnless(_dep_gate(bool(shutil.which("node")), "node is not installed"), "node is not installed")
class TestJsBigIntParity(unittest.TestCase):
    """Pally v0.1.14: >15-digit integers are compared exactly on BOTH copies (int in Python, BigInt in JS) -
    a float would call 9007199254740993 and 9007199254740994 equal. The exact delta must agree digit for digit."""

    CASES = [
        {"oldG": [["id", "acct"], ["1", "9007199254740993"]], "newG": [["id", "acct"], ["1", "9007199254740994"]]},
        {"oldG": [["id", "acct"], ["1", "9007199254740993"]], "newG": [["id", "acct"], ["1", "9007199254740993"]]},
        {"oldG": [["id", "acct"], ["1", "9007199254740993"]], "newG": [["id", "acct"], ["1", "9,007,199,254,740,993"]]},
        {"oldG": [["id", "acct"], ["1", "10000000000000000"]], "newG": [["id", "acct"], ["1", "9007199254740993"]]},
        {"oldG": [["id", "acct"], ["1", "9007199254740993"]], "newG": [["id", "acct"], ["1", "9007199254740995"]], "tolerance": 2},
        {"oldG": [["id", "acct"], ["1", "9007199254740993"]], "newG": [["id", "acct"], ["1", "9007199254740995"]], "tolerance": 1},
        {"oldG": [["id", "acct"], ["1", "9007199254740993"]], "newG": [["id", "acct"], ["1", "pending"]]},
        {"oldG": [["id", "acct"], ["1", "999999999999999"]], "newG": [["id", "acct"], ["1", "999999999999998"]]},   # 15 digits: float path both sides
        # a header named 'constructor' must not hit the Object prototype in JS (was a crash): py dicts never had the bug
        {"oldG": [["id", "constructor"], ["1", "9007199254740993"]], "newG": [["id", "constructor"], ["1", "9007199254740994"]]},
        # v0.1.15: 5000-digit integers - over the CPython int-str cap; BigInt has no such cap, both must stay exact
        {"oldG": [["id", "acct"], ["1", "9" * 4999 + "3"]], "newG": [["id", "acct"], ["1", "9" * 4999 + "4"]]},
        {"oldG": [["id", "acct"], ["1", "9" * 5000]], "newG": [["id", "acct"], ["1", "9" * 5000]]},
        {"oldG": [["id", "acct"], ["1", "0" * 100 + "9" * 4900]], "newG": [["id", "acct"], ["1", "9" * 4900]]},   # leading zeros canonicalize away
        # v0.1.16: decimals past 15 significant digits - a float reads 1.0000000000000001 and 1.0000000000000000 as the same 1.0
        {"oldG": [["id", "v"], ["1", "1.0000000000000001"]], "newG": [["id", "v"], ["1", "1.0000000000000000"]]},
        {"oldG": [["id", "v"], ["1", "1.0000000000000001"]], "newG": [["id", "v"], ["1", "1.0000000000000001"]]},
        {"oldG": [["id", "v"], ["1", "3.141592653589793238462643"]], "newG": [["id", "v"], ["1", "3.141592653589793238462644"]]},
        {"oldG": [["id", "v"], ["1", "1.00000000000000001e5"]], "newG": [["id", "v"], ["1", "100000.000000000001"]]},   # same value, other notation
        {"oldG": [["id", "v"], ["1", "123456789012345678.5"]], "newG": [["id", "v"], ["1", "123456789012345678"]]},   # decimal vs integer at the same scale
        {"oldG": [["id", "v"], ["1", "0.30000000000000004"]], "newG": [["id", "v"], ["1", "0.30000000000000004"]]},
        # v0.1.17: tolerance applies to the exact-decimal path too (was equality-only: Pally)
        {"oldG": [["id", "v"], ["1", "1.0000000000000001"]], "newG": [["id", "v"], ["1", "1.0000000000000000"]], "tolerance": 0.01},
        {"oldG": [["id", "v"], ["1", "1.0000000000000001"]], "newG": [["id", "v"], ["1", "1.0000000000000000"]], "tolerance": 1e-18},
        {"oldG": [["id", "v"], ["1", "3.141592653589793238462643"]], "newG": [["id", "v"], ["1", "3.1415926535897932384626435"]], "tolerance": 1e-24},   # exact diff 5e-25
        {"oldG": [["id", "v"], ["1", "3.141592653589793238462643"]], "newG": [["id", "v"], ["1", "3.1415926535897932384626435"]], "tolerance": 1e-26},
        {"oldG": [["id", "v"], ["1", "9007199254740993"]], "newG": [["id", "v"], ["1", "9007199254740993.5"]], "tolerance": 0.5},   # mixed int/decimal pair
        {"oldG": [["id", "v"], ["1", "9007199254740993"]], "newG": [["id", "v"], ["1", "9007199254740993.5"]], "tolerance": 0.4},
        {"oldG": [["id", "v"], ["1", "-1.0000000000000001"]], "newG": [["id", "v"], ["1", "-1.0000000000000002"]], "tolerance": 0.01},
        {"oldG": [["id", "v"], ["1", "1.0000000000000001e-99999"]], "newG": [["id", "v"], ["1", "2.0000000000000002e-99999"]], "tolerance": 0.01},   # both tiny: within any float tol
        {"oldG": [["id", "v"], ["1", "1.0000000000000001e99999"]], "newG": [["id", "v"], ["1", "2.0000000000000002e99999"]], "tolerance": 0.01},   # huge: the diff dwarfs any float tol
        {"oldG": [["id", "v"], ["1", "1.0000000000000001e10000000"]], "newG": [["id", "v"], ["1", "1.0000000000000002e-20000000"]], "tolerance": 0.01},   # astronomical spread: magnitude rule
        {"oldG": [["id", "v"], ["1", "1.0000000000000001e-10000000"]], "newG": [["id", "v"], ["1", "2.0000000000000002e-20000000"]], "tolerance": 0.01},   # both astronomically tiny
        # v0.1.18: a shared huge exponent must not materialize 10**exponent (cyber: 18s JS block + RangeError / 166MB int + MemoryError in py)
        {"oldG": [["id", "v"], ["1", "1.0000000000000001e400000000"]], "newG": [["id", "v"], ["1", "2.0000000000000002e400000000"]], "tolerance": 1},   # huge, diff dwarfs tol
        {"oldG": [["id", "v"], ["1", "1.0000000000000001e-400000000"]], "newG": [["id", "v"], ["1", "2.0000000000000002e-400000000"]], "tolerance": 1},   # both tiny: tol 1 absorbs them
        {"oldG": [["id", "v"], ["1", "1.0000000000000001e400000000"]], "newG": [["id", "v"], ["1", "1.0000000000000001e400000000"]], "tolerance": 1},   # same huge value: equal
        # v0.1.17: a 309+ digit exponent overflows parseInt to Infinity in JS - distinct huge exponents must stay distinct
        {"oldG": [["id", "v"], ["1", "1.0000000000000001e" + "9" * 400]], "newG": [["id", "v"], ["1", "1.0000000000000001e" + "8" * 400]]},
        {"oldG": [["id", "v"], ["1", "1.0000000000000001e" + "9" * 400]], "newG": [["id", "v"], ["1", "1.0000000000000001e" + "9" * 400]]},
        {"oldG": [["id", "v"], ["1", "1.0000000000000001e" + "0" * 100 + "5"]], "newG": [["id", "v"], ["1", "1.0000000000000001e5"]]},   # leading zeros in the exponent canonize away
    ]

    def test_big_int_parity(self):
        import diffsheet as d, json as J
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "app.js")) as f: src = f.read()
        with tempfile.TemporaryDirectory() as td:
            req_p, out_p, script_p = (os.path.join(td, n) for n in ("req.json", "out.json", "h.js"))
            with open(req_p, "w") as f: J.dump({"cases": self.CASES}, f)
            with open(script_p, "w") as f:
                f.write("global.document = { addEventListener: function () {} };\n" + src + HARNESS_BIGINT)
            subprocess.run(["node", script_p, req_p, out_p], check=True, timeout=120)
            with open(out_p) as f: js = J.load(f)
        import csv as _csv, io as _io
        def grid_bytes(g):
            buf = _io.StringIO(); _csv.writer(buf, lineterminator="\n").writerows(g)
            return buf.getvalue().encode()
        for case, j in zip(self.CASES, js):
            with self.subTest(case=case["oldG"][1][-1]):
                to = d.read_table("o.csv", grid_bytes(case["oldG"]))
                tn = d.read_table("n.csv", grid_bytes(case["newG"]))
                r = d.diff_tables(to, tn, ["id"], tolerance=case.get("tolerance", 0), decimal=case.get("decimal", "auto"))
                py_changed = [[d.key_text(c["key"]), [[x["col"], x["old"], x["new"], x["delta"]] for x in c["cells"]]] for c in r["changed"]]
                self.assertEqual(len(j["changed"]), len(py_changed), "changed row sets diverge")
                for (jk, jcells), (pk, pcells) in zip(j["changed"], py_changed):
                    self.assertEqual(jk, pk)
                    for (jc, jo, jn, jd), (pc, po, pn, pd) in zip(jcells, pcells):
                        self.assertEqual((jc, jo, jn), (pc, po, pn), "changed cell identity diverges")
                        if pd is None: self.assertIsNone(jd)
                        elif isinstance(pd, int): self.assertEqual(jd, str(pd), "an exact big-int delta must agree digit for digit")
                        else: self.assertEqual(float(jd), pd)   # the ordinary float path: compare numerically (-1 == -1.0)
                self.assertEqual(j["precisionCols"], r["precision_cols"])


def _xlsx_bytes(rows):
    """A workbook built in the test (openpyxl) - no binary fixtures in the repo."""
    from openpyxl import Workbook
    import io as _io
    wb = Workbook(); ws = wb.active
    for r in rows: ws.append(r)
    buf = _io.BytesIO(); wb.save(buf)
    return buf.getvalue()


def _crafted_ss_xlsx():
    """A workbook with shared-string references no writer would emit: -1, 1.5 and out-of-range 999, plus valid 0 and 1.
    Built as plain zip parts in the test - no binary fixtures in the repo."""
    import io as _io, zipfile as _zf
    M = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    parts = {
        "xl/workbook.xml": '<?xml version="1.0"?><workbook xmlns="%s" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>' % M,
        "xl/_rels/workbook.xml.rels": '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="t" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/sharedStrings.xml": '<?xml version="1.0"?><sst xmlns="%s"><si><t>alpha</t></si><si><t>beta</t></si></sst>' % M,
        "xl/worksheets/sheet1.xml": ('<?xml version="1.0"?><worksheet xmlns="%s"><sheetData>' % M)
            + '<row r="1"><c r="A1" t="s"><v>-1</v></c><c r="B1" t="s"><v>1.5</v></c><c r="C1" t="s"><v>999</v></c><c r="D1" t="s"><v>1</v></c></row>'
            + '<row r="2"><c r="A2" t="s"><v>0</v></c></row>'
            + '</sheetData></worksheet>',
    }
    buf = _io.BytesIO()
    with _zf.ZipFile(buf, "w", _zf.ZIP_DEFLATED) as z:
        for name, text in parts.items(): z.writestr(name, text)
    return buf.getvalue()


def _py_xlsx_verdict(xo, xn, caps):
    import diffsheet as d
    saved = {k: getattr(d, k) for k in ("MAX_ROW_LOAD",)}
    d.MAX_ROW_LOAD = caps["MAX_ROWS"]
    try:
        r = d.diff_tables(d.read_table("o.xlsx", xo), d.read_table("n.xlsx", xn), ["id"])
    finally:
        for k, v in saved.items(): setattr(d, k, v)
    return (("different" if d.is_different(r) else "unclear" if any("TRUNCATED:" in n for n in r["notes"]) else "identical"), r["notes"])


def _chrome():
    import shutil as _sh
    return next((c for c in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser") if _sh.which(c)), None)


def _browser_deps_ready():
    ok = bool(_chrome()) and _importable("websocket") and _importable("openpyxl")
    return _dep_gate(ok, "the Chrome-gated parity tests cannot run: Chrome, websocket-client or openpyxl is missing")

@unittest.skipUnless(_dep_gate(bool(shutil.which("node")), "node is not installed"), "node is not installed")
@unittest.skipUnless(_browser_deps_ready(), "needs Chrome + websocket-client + openpyxl (CI browser job)")
class TestJsXlsxVerdictParity(unittest.TestCase):
    """Pally v0.1.14: with the caps shrunk, the final verdict on XLSX inputs must match between the CLI and the
    browser page: a difference past the loaded part is UNCLEAR on both, inside it DIFFERENT on both, otherwise
    IDENTICAL. The browser side runs in real headless Chrome (tableFromXlsx needs DOMParser; a stubbed XML parser
    would test the stub, not the page)."""

    @classmethod
    def setUpClass(cls):
        import subprocess as sp, tempfile as tf, time as t, urllib.request as ur, json as J
        import websocket
        cls._chrome_log = tf.NamedTemporaryFile(mode="w+", prefix="dsv-chrome-", suffix=".log", delete=False)
        cls._profile = tf.mkdtemp(prefix="dsv-chrome-profile-")
        cls._proc = sp.Popen([_chrome(), "--headless=new", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
                              "--remote-debugging-port=0", f"--user-data-dir={cls._profile}", "about:blank"],
                             stdout=sp.DEVNULL, stderr=cls._chrome_log)
        # with port 0 Chrome picks a free port and writes it to DevToolsActivePort in the profile
        port = None
        for _ in range(60):
            try:
                port = int(open(os.path.join(cls._profile, "DevToolsActivePort")).readline().strip()); break
            except Exception:
                if cls._proc.poll() is not None:
                    cls._chrome_log.seek(0); raise RuntimeError("Chrome died: " + cls._chrome_log.read()[-1500:])
                t.sleep(0.25)
        tabs = J.load(ur.urlopen(f"http://127.0.0.1:{port}/json"))
        cls._ws = websocket.create_connection([x for x in tabs if x["type"] == "page"][0]["webSocketDebuggerUrl"]); cls._ws.settimeout(30)
        cls._n = 0
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.js")) as f:
            cls._appjs = f.read()
        cls._eval("(function(){ return 1; })()")
        cls._eval(cls._appjs)   # about:blank: DOMContentLoaded wiring never runs, the pure functions are all we need

    @classmethod
    def tearDownClass(cls):
        try: cls._ws.close()
        except Exception: pass
        cls._proc.terminate()

    @classmethod
    def _eval(cls, expr):
        import json as J
        cls._n += 1
        cls._ws.send(J.dumps({"id": cls._n, "method": "Runtime.evaluate",
                              "params": {"expression": expr, "awaitPromise": True, "returnByValue": True}}))
        while True:
            r = J.loads(cls._ws.recv())
            if r.get("id") == cls._n:
                if "exceptionDetails" in r.get("result", {}): raise RuntimeError(J.dumps(r["result"]["exceptionDetails"])[:600])
                return r.get("result", {}).get("result", {}).get("value")

    def _js_verdict(self, xo, xn, caps):
        import base64, json as J
        expr = """
(function () {
  window.DIFFSHEET_CAPS = %s;
  const load = b64 => {
    const raw = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
    const t = tableFromXlsx(raw, null);
    return readTable("f.xlsx", t.grid, t.note);
  };
  const oldT = load(%s), newT = load(%s);
  const r = diffTables(oldT, newT, ["id"], 0, [], "auto");
  const different = !!(r.added.length || r.removed.length || r.changed.length || r.addedCols.length || r.removedCols.length);
  return { verdict: different ? "different" : (r.notes.some(n => n.includes("TRUNCATED:")) ? "unclear" : "identical"), notes: r.notes };
})()""" % (J.dumps(caps), J.dumps(base64.b64encode(xo).decode()), J.dumps(base64.b64encode(xn).decode()))
        return self._eval(expr)

    def _run(self, rows_old, rows_new, caps):
        xo, xn = _xlsx_bytes(rows_old), _xlsx_bytes(rows_new)
        pv, pn = _py_xlsx_verdict(xo, xn, caps)
        js = self._js_verdict(xo, xn, caps)
        return pv, js["verdict"], pn, js["notes"]

    def test_difference_past_the_cap_is_unclear_on_both(self):
        rows_o = [["id", "v"]] + [[str(i), str(i)] for i in range(1, 11)]
        rows_n = [list(r) for r in rows_o]; rows_n[9][1] = "changed"   # past the shrunk cap
        pv, jv, pn, jn = self._run(rows_o, rows_n, {"MAX_ROWS": 4})
        self.assertEqual((pv, jv), ("unclear", "unclear"))
        self.assertEqual(pn, jn, "truncation note text diverges")

    def test_difference_inside_the_cap_is_different_on_both(self):
        rows_o = [["id", "v"]] + [[str(i), str(i)] for i in range(1, 11)]
        rows_n = [list(r) for r in rows_o]; rows_n[1][1] = "changed"
        pv, jv, _, _ = self._run(rows_o, rows_n, {"MAX_ROWS": 4})
        self.assertEqual((pv, jv), ("different", "different"))

    def test_uncapped_identical_is_identical_on_both(self):
        rows = [["id", "v"]] + [[str(i), str(i)] for i in range(1, 11)]
        pv, jv, _, _ = self._run(rows, rows, {"MAX_ROWS": 50})
        self.assertEqual((pv, jv), ("identical", "identical"))

    def test_invalid_shared_string_indexes_match(self):
        # v0.1.16: a negative index used to wrap Python's list and FABRICATE the last string; a non-integer index
        # (1.5) was accepted by JS parseInt but rejected by the CLI. Both engines now read every invalid reference as empty.
        import base64, json as J, diffsheet as d
        x = _crafted_ss_xlsx()
        py_cols, py_rows, _ = d.read_table("f.xlsx", x)
        expr = """
(function () {
  const raw = Uint8Array.from(atob(%s), c => c.charCodeAt(0));
  const t = tableFromXlsx(raw, null);
  const rt = readTable("f.xlsx", t.grid, t.note);
  return { cols: rt.cols, body: rt.body };
})()""" % J.dumps(base64.b64encode(x).decode())
        js = self._eval(expr)
        self.assertEqual(list(py_cols), js["cols"])
        self.assertEqual([list(r) for r in py_rows], js["body"])
        self.assertEqual(js["body"][0], ["alpha", "", "", ""])   # row 2: the one valid reference resolves
        self.assertEqual(js["cols"][:3], ["col_1", "col_2", "col_3"])   # row 1: -1, 1.5 and 999 all read as empty, "beta" at D1


if __name__ == "__main__":
    unittest.main(verbosity=1)


class TestCiGate(unittest.TestCase):
    """Pally v0.1.17: with DS_REQUIRE_BROWSER_TESTS=1 a missing dependency must FAIL the run, not skip it green
    (a Node-absent CI run passed with all browser/parity tests skipped)."""
    def _run(self, extra):
        import sys as _sys
        env = dict(os.environ, PATH="/nonexistent-ds-gate", DS_GATE_TEST_INNER="1")   # no node/Chrome; the inner flag stops recursion
        env.pop("DS_REQUIRE_BROWSER_TESTS", None)   # the child decides the gate itself via extra; never inherit it from an outer CI run (CI v0.1.19: the no-gate probe failed because the child inherited DS_REQUIRE_BROWSER_TESTS=1)
        env.update(extra)
        return subprocess.run([_sys.executable, "-m", "unittest", "test_js_parity"],
                              capture_output=True, text=True, env=env,
                              cwd=os.path.dirname(os.path.abspath(__file__)), timeout=180)

    @unittest.skipIf(os.environ.get("DS_GATE_TEST_INNER"), "inner CI-gate probe run")
    def test_gate_fails_the_run_when_deps_are_missing(self):
        r = self._run({"DS_REQUIRE_BROWSER_TESTS": "1"})
        self.assertNotEqual(r.returncode, 0, "the gate must fail the run, not skip green")
        self.assertIn("DS_REQUIRE_BROWSER_TESTS", r.stdout + r.stderr)

    @unittest.skipIf(os.environ.get("DS_GATE_TEST_INNER"), "inner CI-gate probe run")
    def test_without_the_gate_missing_deps_still_skip_quietly(self):
        r = self._run({})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr[-2000:])
