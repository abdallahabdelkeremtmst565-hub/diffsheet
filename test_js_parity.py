"""Python-vs-JS numparse parity fuzz: the browser page (app.js num()) and the vendored numparse.py
must reach the same verdict on the same bytes. Generates the seeded corpus with Python, evaluates it
in node against app.js, and compares every result. Skips when node is not installed."""
import json, os, shutil, subprocess, tempfile, unittest

from numparse import num, num_eu
from test_numparse_diff import corpus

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


@unittest.skipUnless(shutil.which("node"), "node is not installed")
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


@unittest.skipUnless(shutil.which("node"), "node is not installed")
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


@unittest.skipUnless(shutil.which("node"), "node is not installed")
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

if __name__ == "__main__":
    unittest.main(verbosity=1)
