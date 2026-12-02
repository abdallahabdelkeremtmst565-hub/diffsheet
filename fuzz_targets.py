#!/usr/bin/env python3
"""fuzz_targets.py - DiffSheet fuzz drivers (run by the vendored fuzz.py harness).

Targets: the CSV/TSV reader and the zip+XML xlsx reader through read_table, then the
diff engine itself (diff_tables) on whatever the readers produced. read_table normalizes
every input error to ValueError; anything else - UnicodeDecodeError, BadZipFile,
AttributeError, a hang - is a crash and gets saved.

Campaign: python3 fuzz_targets.py --seconds 60        (per target, deterministic with --seed)
Replay:   python3 fuzz_targets.py --replay fuzz_crashes/<file> --target xlsx
"""
import argparse, io, os, sys, zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fuzz, numparse, diffsheet as d

HERE = os.path.dirname(os.path.abspath(__file__))

CSV_TOKENS = [b'","', b'"', b"\r\n", b"\n", b",", b";", b"\t", b"\xef\xbb\xbf", b"=1+1", b"\x00", b'"a""b"', b"col_3"]
XML_TOKENS = [b"<row>", b"</row>", b'<c r="A1">', b'<c r="ZZZ999">', b"<v>", b"</v>", b"<t>", b"&amp;", b"<!DOCTYPE",
              b"<![CDATA[", b"&#x1f;", b't="inlineStr"', b"<is>", b"r:id", b't="s"', b't="n"', b"sheetData"]


def _xlsx_seed():
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>a</t></is></c><c r="B1"><v>1,234</v></c></row><row r="2"><c r="A2" t="inlineStr"><is><t>b</t></is></c><c r="B2"><v>2.5</v></c></row></sheetData></worksheet>')
        z.writestr("xl/sharedStrings.xml", '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>x</t></si></sst>')
        z.writestr("xl/styles.xml", '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"/>')
    return b.getvalue()


def _check(t):
    cols, body, notes = t
    assert all(isinstance(c, str) for c in cols)
    assert len(cols) == len(set(cols)), cols   # widening/dedup must never emit duplicate names
    for r in body:
        assert len(r) == len(cols)
        for c in r:
            assert isinstance(c, str) and len(c) <= d.MAX_CELL_CHARS, (len(c), "cell over the cap")
    return t


def _run(ext):
    def run(inp):
        old = _check(d.read_table("o." + ext, inp))
        new = _check(d.read_table("n." + ext, inp))   # same bytes, second path: reader must be deterministic
        if old[0] and old[0][0] in new[0]:
            r = d.diff_tables(old, new, [old[0][0]])   # the diff engine eats whatever the readers produced
            assert isinstance(r["changed"], list) and isinstance(r["added"], list) and isinstance(r["removed"], list)
    return run


def targets():
    return {
        "csv": Driver("csv", [b"a,b\n1,2\n3,4\n", b'a;b\n"1,5";2\n', b"\xef\xbb\xbfa,b\n1,2\n", b"a,b\n1,2,9,9,9\n"], CSV_TOKENS,
                      _run("csv"), d.__file__),
        "xlsx": Driver("xlsx", [_xlsx_seed()], XML_TOKENS, _run("xlsx"), d.__file__, zip_aware=True),
    }


class Driver:
    def __init__(self, name, seeds, tokens, run, filename, expected=(ValueError,), zip_aware=False):
        self.name, self.seeds, self.tokens, self.run, self.filename = name, seeds, tokens, run, filename
        self.expected, self.zip_aware = expected, zip_aware


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=30); ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--target", choices=sorted(targets()) + ["all"], default="all")
    ap.add_argument("--replay"); ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    t = targets()
    if a.replay:
        name = a.target if a.target != "all" else os.path.basename(a.replay).split("-")[1]
        e = fuzz.replay(t[name], a.replay)
        print("replays:", repr(e) if e else "no crash")
        return 1 if e else 0
    names = sorted(t) if a.target == "all" else [a.target]
    bad = 0
    for n in names:
        stats, crashes = fuzz.fuzz(t[n], seconds=a.seconds, seed=a.seed, keep=a.keep, out_dir=HERE)
        print("%-8s execs=%d corpus=%d edges=%d crashes=%d" % (n, stats["execs"], stats["corpus"], stats["edges"], stats["crashes"]))
        for c in crashes: print("  crash:", c); bad += 1
    return 1 if bad else 0


if __name__ == "__main__": sys.exit(main())
