#!/usr/bin/env python3
"""DiffSheet tests: python3 test.py"""
import io, time, unittest, zipfile, contextlib
from pathlib import Path
import diffsheet as d


def csv_bytes(text):
    return text.encode("utf-8")


def table(text, name="f.csv"):
    return d.read_table(name, csv_bytes(text))


def xlsx_bytes(rows):
    """XLSX fixture built fresh with openpyxl (shared-strings storage): no binary fixtures in the repo."""
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active
    for row in rows: ws.append(row)
    buf = io.BytesIO(); wb.save(buf)
    return buf.getvalue()


def xlsx_inline_bytes(rows):
    """Minimal XLSX fixture: one sheet, inline strings and numbers (the other storage flavor)."""
    esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    parts = ['<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>']
    for i, row in enumerate(rows):
        parts.append(f'<row r="{i + 1}">')
        for j, v in enumerate(row):
            ref = chr(65 + j) + str(i + 1)
            if isinstance(v, (int, float)):
                parts.append(f'<c r="{ref}"><v>{v}</v></c>')
            else:
                parts.append(f'<c r="{ref}" t="inlineStr"><is><t>{esc(v)}</t></is></c>')
        parts.append("</row>")
    parts.append("</sheetData></worksheet>")
    sheet = "".join(parts).encode()
    M = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    wb = f'<workbook xmlns="{M}" xmlns:r="{R}"><sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'.encode()
    rels = b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="x" Target="worksheets/sheet1.xml"/></Relationships>'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/workbook.xml", wb)
        z.writestr("xl/_rels/workbook.xml.rels", rels)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    return buf.getvalue()


OLD = "id,name,price,qty\n1,apple,1.25,10\n2,banana,0.50,20\n3,cherry,3.00,5\n"


class DiffTests(unittest.TestCase):
    def diff(self, old_text=OLD, new_text=OLD, **kw):
        kw.setdefault("keys", ["id"])
        return d.diff_tables(table(old_text, "old.csv"), table(new_text, "new.csv"), **kw)

    def test_identical(self):
        r = self.diff()
        self.assertFalse(d.is_different(r))
        self.assertEqual((r["added"], r["removed"], r["changed"]), ([], [], []))

    def test_added_rows(self):
        r = self.diff(new_text=OLD + "4,date,2.10,3\n")
        self.assertEqual(len(r["added"]), 1)
        self.assertEqual(d.key_text(r["added"][0][0]), "4")
        self.assertEqual(r["added"][0][1][:2], ["4", "date"])

    def test_removed_rows(self):
        r = self.diff(new_text="id,name,price,qty\n1,apple,1.25,10\n3,cherry,3.00,5\n")
        self.assertEqual(len(r["removed"]), 1)
        self.assertEqual(d.key_text(r["removed"][0][0]), "2")

    def test_changed_cells_and_delta(self):
        r = self.diff(new_text="id,name,price,qty\n1,apple,1.25,10\n2,banana,0.75,20\n3,cherry,3.00,4\n")
        self.assertEqual(len(r["changed"]), 2)
        by_key = {d.key_text(c["key"]): c["cells"] for c in r["changed"]}
        self.assertEqual(by_key["2"][0]["col"], "price")
        self.assertAlmostEqual(by_key["2"][0]["delta"], 0.25)
        self.assertEqual(by_key["3"][0]["delta"], -1)

    def test_schema_added_column(self):
        r = self.diff(new_text="id,name,price,qty,tax\n1,apple,1.25,10,0.1\n2,banana,0.50,20,0.1\n3,cherry,3.00,5,0.2\n")
        self.assertEqual(r["added_cols"], ["tax"])
        self.assertEqual(r["removed_cols"], [])
        self.assertEqual(len(r["changed"]), 3)   # v0.1.10 (Pally): one-sided column values show in row details instead of "0 changed rows"
        self.assertEqual([(c["col"], c["old"], c["new"]) for c in r["changed"][0]["cells"]], [("tax", None, "0.1")])

    def test_schema_removed_column(self):
        r = self.diff(new_text="id,name,price\n1,apple,1.25\n2,banana,0.50\n3,cherry,3.00\n")
        self.assertEqual(r["removed_cols"], ["qty"])

    def test_duplicate_keys_loud(self):
        with self.assertRaisesRegex(ValueError, "duplicate key.*old"):
            self.diff(old_text=OLD + "1,apple2,9.99,1\n")
        with self.assertRaisesRegex(ValueError, "duplicate key.*new"):
            self.diff(new_text=OLD + "2,banana2,9.99,1\n")

    def test_reordered_rows_identical(self):
        r = self.diff(new_text="id,name,price,qty\n3,cherry,3.00,5\n1,apple,1.25,10\n2,banana,0.50,20\n")
        self.assertFalse(d.is_different(r))

    def test_reordered_columns_identical(self):
        r = self.diff(new_text="qty,price,id,name\n10,1.25,1,apple\n20,0.50,2,banana\n5,3.00,3,cherry\n")
        self.assertFalse(d.is_different(r))

    def test_bom_and_encoding(self):
        old = d.read_table("o.csv", b"\xef\xbb\xbf" + OLD.encode())
        new = d.read_table("n.csv", "id,name,price,qty\n1,applé,1.25,10\n2,banana,0.50,20\n3,cherry,3.00,5\n".encode("utf-8"))
        r = d.diff_tables(old, new, ["id"])
        self.assertEqual(len(r["changed"]), 1)   # only the accented name changed; the BOM is not a column
        self.assertEqual(old[0][0], "id")

    def test_decimal_comma_auto(self):
        # decimal-comma file vs dot file: same numbers, no differences
        old = table('id,rate\n1,"0,001"\n2,"1,25"\n', "old.csv")   # comma values quoted so the CSV delimiter survives
        new = table("id,rate\n1,0.001\n2,1.25\n", "new.csv")
        r = d.diff_tables(old, new, ["id"])
        self.assertFalse(d.is_different(r))
        self.assertIn("rate", r["dc_cols"])   # and the report warns about the comma reading

    def test_decimal_thousands_not_confused(self):
        # 1,234 in a thousands-shaped column is one thousand two hundred thirty-four, not 1.234
        old = table("id,total\n1,\"1,234\"\n2,\"2,345\"\n", "old.csv")
        new = table("id,total\n1,1234\n2,2345\n", "new.csv")
        r = d.diff_tables(old, new, ["id"])
        self.assertFalse(d.is_different(r))
        self.assertNotIn("total", r["dc_cols"])

    def test_decimal_forced(self):
        old = table('id,rate\n1,"0,001"\n', "old.csv")
        new = table("id,rate\n1,0.001\n", "new.csv")
        r = d.diff_tables(old, new, ["id"], decimal="comma")
        self.assertFalse(d.is_different(r))
        r = d.diff_tables(old, new, ["id"], decimal="dot")   # forced dot: num() still reads a lone comma as decimal, so equal
        self.assertFalse(d.is_different(r))
        # ...but forced comma flips a thousands-shaped value: "1,234" becomes 1.234
        old2 = table('id,total\n1,"1,234"\n', "old.csv"); new2 = table("id,total\n1,1234\n", "new.csv")
        self.assertFalse(d.is_different(d.diff_tables(old2, new2, ["id"], decimal="dot")))    # 1,234 = 1234
        self.assertTrue(d.is_different(d.diff_tables(old2, new2, ["id"], decimal="comma")))   # 1,234 = 1.234 != 1234

    def test_tolerance(self):
        new_text = "id,name,price,qty\n1,apple,1.254,10\n2,banana,0.50,20\n3,cherry,3.00,5\n"
        r = self.diff(new_text=new_text, tolerance=0.01)
        self.assertFalse(d.is_different(r))
        r = self.diff(new_text=new_text, tolerance=0.001)
        self.assertEqual(len(r["changed"]), 1)
        with self.assertRaisesRegex(ValueError, "negative"):
            self.diff(new_text=new_text, tolerance=-1)

    def test_ignore_columns(self):
        r = self.diff(new_text="id,name,price,qty\n1,apple,1.25,99\n2,banana,0.50,20\n3,cherry,3.00,5\n", ignore=["qty"])
        self.assertFalse(d.is_different(r))
        with self.assertRaisesRegex(ValueError, "cannot be ignored"):
            self.diff(ignore=["id"])

    def test_missing_key_loud(self):
        with self.assertRaisesRegex(ValueError, "key column 'sku' not found"):
            self.diff(keys=["sku"])

    def test_multi_column_key(self):
        old = table("region,sku,price\nN,1,5.00\nS,1,6.00\n", "old.csv")
        new = table("region,sku,price\nN,1,5.00\nS,1,7.50\n", "new.csv")
        r = d.diff_tables(old, new, ["region", "sku"])
        self.assertEqual(len(r["changed"]), 1)
        self.assertEqual(d.key_text(r["changed"][0]["key"]), "S | 1")

    def test_xlsx_inline_strings(self):
        cols, rows, _n = d.read_table("old.xlsx", xlsx_inline_bytes([["id", "name", "price"], ["1", "apple", "1.25"], ["2", "banana", "0.5"]]))
        self.assertEqual((cols, rows[0][:2]), (["id", "name", "price"], ["1", "apple"]))   # inlineStr cells read like shared-string cells

    def test_xlsx_input(self):
        old = d.read_table("old.xlsx", xlsx_bytes([["id", "name", "price"], ["1", "apple", "1.25"], ["2", "banana", "0.5"]]))
        new = d.read_table("new.xlsx", xlsx_bytes([["id", "name", "price"], ["1", "apple", "1.25"], ["2", "banana", "0.75"]]))
        r = d.diff_tables(old, new, ["id"])
        self.assertEqual(len(r["changed"]), 1)
        self.assertAlmostEqual(r["changed"][0]["cells"][0]["delta"], 0.25)

    def test_xlsx_vs_csv_mixed(self):
        old = table(OLD, "old.csv")
        new = d.read_table("new.xlsx", xlsx_bytes([["id", "name", "price", "qty"], ["1", "apple", "1.25", "10"], ["2", "banana", "0.50", "20"], ["3", "cherry", "3.00", "5"], ["4", "date", "2.10", "3"]]))
        r = d.diff_tables(old, new, ["id"])
        self.assertEqual(len(r["added"]), 1)

    def test_100k_rows_timing(self):
        hdr = "id,region,sku,price,qty\n"
        old_lines = [f"{i},R{i % 50},SKU{i % 900},{i % 1000}.{(i * 7) % 100},{i % 500}" for i in range(100000)]
        new_lines = list(old_lines)
        new_lines[50000] = new_lines[50000].replace(",SKU", ",SKX")   # one changed row in the middle
        new_lines.append("100000,R1,SKU1,1.00,1")                      # one added row
        t0 = time.time()
        r = d.diff_tables(table(hdr + "\n".join(old_lines), "old.csv"), table(hdr + "\n".join(new_lines), "new.csv"), ["id"])
        el = time.time() - t0
        self.assertEqual(len(r["changed"]), 1)
        self.assertEqual(len(r["added"]), 1)
        self.assertLess(el, 30, f"100k-row diff took {el:.1f}s")
        print(f"\n100k-row diff: {el:.2f}s")

    def test_html_escaping(self):
        evil = "id,name\n1,<script>alert(1)</script>\n"
        r = self.diff(old_text=evil, new_text="id,name\n1,x</td></tr></table>\n")
        out = d.render_html(r, "old.csv", "new.csv")
        self.assertNotIn("<script>alert(1)</script>", out)
        self.assertIn("&lt;script&gt;", out)
        self.assertIn("x&lt;/td&gt;", out)

    def test_html_report_sections(self):
        new_text = "id,name,price,qty,tax\n1,apple,1.30,10,0.1\n3,cherry,3.00,5,0.2\n4,date,2.10,3,0.2\n"
        r = self.diff(new_text=new_text)
        out = d.render_html(r, "old.csv", "new.csv")
        for s in ("Diff report", "added rows", "removed rows", "changed rows", "schema changes",
                  "Schema changes", "Changed rows", "Added rows", "Removed rows", "banana", "+0.05", "tax"):
            self.assertIn(s, out)

    def test_report_cap_states_itself(self):
        hdr = "id,v\n"
        old_text = hdr + "\n".join(f"{i},a{i}" for i in range(5))
        new_text = hdr + "\n".join(f"{i},b{i}" for i in range(5))
        d.MAX_REPORT_ROWS = 3
        try:
            out = d.render_html(self.diff(old_text=old_text, new_text=new_text), "o", "n")
        finally:
            d.MAX_REPORT_ROWS = 1000
        self.assertIn("Showing the first 3 of 5 changed rows", out)

    def test_tolerance_nonfinite_rejected(self):   # cyber L1
        import tempfile, os
        with tempfile.TemporaryDirectory() as td:
            po, pn = os.path.join(td, "o.csv"), os.path.join(td, "n.csv")
            Path(po).write_text(OLD); Path(pn).write_text(OLD)
            for bad in ("nan", "inf", "-inf", "-1"):
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(d.main([po, pn, "--key", "id", "--tolerance=" + bad, "-o", os.path.join(td, "r.html")]), 2, bad)   # = form: "-1" is not mistaken for a flag

    def test_ragged_csv_cell_cap(self):   # cyber L2: narrow header, wide data rows
        row = ",".join(["x"] * 600) + "\n"
        g = d.rows_from_csv(("a,b\n" + row * 4000).encode())
        self.assertLessEqual(len(g), 2_000_000 // 600 + 2)   # 600 wide rows -> ~3,333 fit the cell cap
        self.assertIn("Only the first", g.note)

    def test_large_field_loads_and_clips(self):   # cyber L3: a 2 MB field is not a hard error
        g = d.rows_from_csv(("a,b\n" + "x" * 2_000_000 + ",1\n").encode())
        self.assertEqual(len(g), 2)
        self.assertEqual(len(g[1][0]), 5000)
        self.assertIn("shortened", g.note)

    def test_cli_exit_codes(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as td:
            po, pn, pr = os.path.join(td, "o.csv"), os.path.join(td, "n.csv"), os.path.join(td, "r.html")
            Path(po).write_text(OLD)
            Path(pn).write_text(OLD)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(d.main([po, pn, "--key", "id", "-o", pr]), 0)
            self.assertIn("IDENTICAL", buf.getvalue())
            Path(pn).write_text(OLD + "4,date,2.10,3\n")
            with contextlib.redirect_stdout(buf := io.StringIO()):
                self.assertEqual(d.main([po, pn, "--key", "id", "-o", pr]), 1)
            self.assertIn("DIFFERENT", buf.getvalue())
            self.assertTrue(os.path.getsize(pr) > 1000)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(d.main([po, pn, "--key", "nope", "-o", pr]), 2)   # unknown key: error, not a diff



class CrEndingsAndKeyError(unittest.TestCase):
    """Lone-\r and mixed endings load; the key-not-found error truncates a long column list."""
    def test_cr_only_and_mixed_csv(self):
        from diffsheet import rows_from_csv
        for blob, n in ((b"a,b\r1,2\r3,4", 2), (b"a,b\r\n1,2\r3,4\n5,6", 3)):
            g = rows_from_csv(blob)
            self.assertEqual(len(g) - 1, n)
    def test_key_error_truncates_columns(self):
        import diffsheet as ds
        cols = [f"c{i}" for i in range(500)]
        t = (cols, [[str(i)] * 500 for i in range(3)], [])
        try: ds.diff_tables(t, t, ["nope"])
        except ValueError as e:
            self.assertIn("and 480 more", str(e)); self.assertLess(len(str(e)), 2000)
        else: self.fail("no error")


class PallyV017(unittest.TestCase):
    """Pally v0.1.6 release blocker: duplicate headers aliased columns (a changed cell reported no difference),
    and composite keys joined with \\x1f collided when a cell contained the separator."""

    def test_duplicate_header_suffix_never_aliases(self):   # the PoC: "id,id,id_2" became "id,id_2,id_2"
        old = d.read_table("o.csv", b"id,id,id_2\n1,a,x\n")
        new = d.read_table("n.csv", b"id,id,id_2\n1,a,y\n")
        self.assertEqual(old[0], ["id", "id_2", "id_2_2"])   # loop-until-unique: every name is taken at most once
        self.assertEqual(len(set(old[0])), 3)
        r = d.diff_tables(old, new, ["id"])
        self.assertEqual(len(r["changed"]), 1, "the change in the third column was silently lost to aliasing")
        self.assertEqual(r["changed"][0]["cells"][0]["col"], "id_2_2")
        self.assertEqual((r["changed"][0]["cells"][0]["old"], r["changed"][0]["cells"][0]["new"]), ("x", "y"))
        old2 = d.read_table("o.csv", b"a,a,a,a\n1,2,3,4\n")
        self.assertEqual(old2[0], ["a", "a_2", "a_3", "a_4"])
        old3 = d.read_table("o.csv", b"a_2,a,a\n1,2,3\n")   # a real header already holds the first suffix
        self.assertEqual(old3[0], ["a_2", "a", "a_3"])

    def test_composite_key_with_unit_separator_no_collision(self):
        k = "\x1f"
        old = d.read_table("o.csv", ("k1,k2,v\n" + "x" + k + "y,z,1\n" + "x,y" + k + "z,2\n").encode())
        new = d.read_table("n.csv", ("k1,k2,v\n" + "x" + k + "y,z,1\n" + "x,y" + k + "z,3\n").encode())
        r = d.diff_tables(old, new, ["k1", "k2"])   # the join would have made both keys "x\\x1fy\\x1fz": a false duplicate
        self.assertEqual((r["old_rows"], r["new_rows"]), (2, 2))
        self.assertEqual(len(r["changed"]), 1)
        self.assertEqual(r["changed"][0]["key"], ("x", "y" + k + "z"))
        self.assertEqual(d.key_text(r["changed"][0]["key"]), "x | y" + k + "z")
        dup = d.read_table("d.csv", ("k1,k2\n" + "x" + k + "y,z\n" + "x" + k + "y,z\n").encode())
        with self.assertRaises(ValueError): d.diff_tables(dup, dup, ["k1", "k2"])   # real duplicates still fail loudly

    def test_cli_output_path_must_not_be_an_input(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as td:
            po, pn = os.path.join(td, "o.csv"), os.path.join(td, "n.csv")
            Path(po).write_text(OLD); Path(pn).write_text(OLD)
            for victim in (po, pn):
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(d.main([po, pn, "--key", "id", "-o", victim]), 2)
                self.assertEqual(Path(po).read_text(), OLD)   # the input survived
            link = os.path.join(td, "link.html"); os.symlink(po, link)   # a symlinked output is the same file
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(d.main([po, pn, "--key", "id", "-o", link]), 2)
            self.assertEqual(Path(po).read_text(), OLD)

    def test_cli_checks_size_before_reading(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as td:
            po, pn, pr = os.path.join(td, "o.csv"), os.path.join(td, "n.csv"), os.path.join(td, "r.html")
            Path(po).write_text(OLD)
            with open(pn, "wb") as f: f.truncate(d.MAX_INPUT + 1)   # sparse: created instantly
            t0 = time.time()
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(d.main([po, pn, "--key", "id", "-o", pr]), 2)
            self.assertLess(time.time() - t0, 5)   # rejected before 50 MB of zeros were parsed
            self.assertFalse(os.path.exists(pr))

    def test_report_write_leaves_no_tmp(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as td:
            po, pn, pr = os.path.join(td, "o.csv"), os.path.join(td, "n.csv"), os.path.join(td, "r.html")
            Path(po).write_text(OLD); Path(pn).write_text(OLD)
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(d.main([po, pn, "--key", "id", "-o", pr]), 0)
            self.assertFalse(os.path.exists(pr + ".tmp")); self.assertTrue(os.path.getsize(pr) > 1000)


class FuzzZipErrors(unittest.TestCase):
    @staticmethod
    def _corrupt_xlsx(kind):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", "<workbook/>"); z.writestr("xl/worksheets/sheet1.xml", "<worksheet>" + "x" * 200 + "</worksheet>")
        raw = bytearray(b.getvalue()); loc = raw.find(b"PK\x03\x04"); cen = raw.find(b"PK\x01\x02")
        if kind == "method": raw[loc + 8] = 99; raw[cen + 10] = 99
        elif kind == "encrypted": raw[loc + 6] |= 1; raw[cen + 8] |= 1
        else:
            hdr_end = loc + 30 + int.from_bytes(raw[loc + 26:loc + 28], "little") + int.from_bytes(raw[loc + 28:loc + 30], "little")
            size = int.from_bytes(raw[loc + 18:loc + 22], "little")
            for i in range(hdr_end, min(hdr_end + size, len(raw))): raw[i] ^= 0xFF
        return bytes(raw)

    def test_hostile_zip_containers_are_clean_value_errors(self):   # fuzz.py find: zip-layer errors escaped read_table
        for kind in ("method", "encrypted", "deflate"):
            with self.assertRaises(ValueError, msg=kind) as cm: d.read_table("f.xlsx", self._corrupt_xlsx(kind))
            self.assertIn("not a supported", str(cm.exception), kind)

    def test_cli_reports_hostile_zip_as_error_not_traceback(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as td:
            po, pn = os.path.join(td, "o.xlsx"), os.path.join(td, "n.csv")
            Path(po).write_bytes(self._corrupt_xlsx("method")); Path(pn).write_text(OLD)
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertEqual(d.main([po, pn, "--key", "id", "-o", os.path.join(td, "r.html")]), 2)
            self.assertIn("error:", err.getvalue())


class PallyV019(unittest.TestCase):
    """Pally v0.1.7 blocker round: exclusive temp files, capped reads, ragged-row widening."""

    def test_temp_file_is_exclusive_and_random(self):
        import tempfile as tf, os
        with tf.TemporaryDirectory() as td:
            po, pn, pr = os.path.join(td, "o.csv"), os.path.join(td, "n.csv"), os.path.join(td, "r.html")
            Path(po).write_text(OLD); Path(pn).write_text(OLD)
            # a planted symlink at the OLD predictable temp path must NOT be followed into an input
            for victim in (po, pn):
                os.symlink(victim, pr + ".tmp")
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(d.main([po, pn, "--key", "id", "-o", pr]), 0)
                self.assertEqual(Path(po).read_text(), OLD); self.assertEqual(Path(pn).read_text(), OLD)   # both inputs intact
                os.unlink(pr + ".tmp"); os.unlink(pr)
            leftovers = [f for f in os.listdir(td) if f.startswith(".diffsheet-")]
            self.assertEqual(leftovers, [])   # temp cleaned up after replace

    def test_read_is_capped_even_when_the_file_grows(self):
        import tempfile as tf, os
        with tf.TemporaryDirectory() as td:
            po, pn = os.path.join(td, "o.csv"), os.path.join(td, "n.csv")
            Path(po).write_text(OLD)
            with open(pn, "wb") as f: f.truncate(d.MAX_INPUT + 1)
            real_getsize = os.path.getsize
            d_os = __import__("diffsheet").os
            d_os.path.getsize = lambda p: 1 if p == pn else real_getsize(p)   # the size check passes; the file is really huge
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(d.main([po, pn, "--key", "id", "-o", os.path.join(td, "r.html")]), 2)
            finally: d_os.path.getsize = real_getsize

    def test_ragged_rows_widen_and_keep_extra_cells(self):
        old = d.read_table("o.csv", b"a,b\n1,2\n3,4,99\n")
        self.assertEqual(old[0], ["a", "b", "col_3"])   # widened, not sliced
        self.assertEqual(old[1][1], ["3", "4", "99"])   # the extra cell survived
        self.assertTrue(any("widened" in n for n in old[2]), old[2])
        old2 = d.read_table("o.csv", b"a,col_3\n1,2,7\n")   # a real col_3 header: the widened name must not collide
        self.assertEqual(old2[0], ["a", "col_3", "col_3_2"])
        new = d.read_table("n.csv", b"a,b\n1,2\n3,4,100\n")
        r = d.diff_tables(old, new, ["a"])
        self.assertEqual(r["changed"][0]["cells"][0]["col"], "col_3")   # the widened column diffs by name
        self.assertEqual((r["changed"][0]["cells"][0]["old"], r["changed"][0]["cells"][0]["new"]), ("99", "100"))


class PallyV019b(unittest.TestCase):
    """Pally v0.1.9 blocker: clipped-cell false IDENTICAL + one-sided ragged cells invisible."""

    def test_clipped_cells_never_claim_identical(self):
        import tempfile, os, contextlib
        with tempfile.TemporaryDirectory() as td:
            big_a, big_b = "x" * 5000 + "A", "x" * 5000 + "B"   # differ only past the 5,000-char clip
            po, pn, pr = os.path.join(td, "o.csv"), os.path.join(td, "n.csv"), os.path.join(td, "r.html")
            Path(po).write_text("id,v\n1," + big_a + "\n"); Path(pn).write_text("id,v\n1," + big_b + "\n")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = d.main([po, pn, "--key", "id", "-o", pr])
            self.assertEqual(rc, 2)   # unclear, never a false IDENTICAL
            self.assertIn("UNCLEAR", out.getvalue()); self.assertNotIn("IDENTICAL", out.getvalue().replace("UNCLEAR", ""))

    def test_one_sided_ragged_cells_show_values(self):
        old = d.read_table("o.csv", b"a,b\n1,2,99\n")   # widened: col_3 only in old
        new = d.read_table("n.csv", b"a,b\n1,2\n")
        r = d.diff_tables(old, new, ["a"])
        self.assertEqual(len(r["changed"]), 1)   # not "0 changed rows"
        cell = [c for c in r["changed"][0]["cells"] if c["col"] == "col_3"]
        self.assertEqual(len(cell), 1); self.assertEqual((cell[0]["old"], cell[0]["new"]), ("99", None))   # the value is in the row details
        new2 = d.read_table("n.csv", b"a,b\n1,2,77\n")   # and the mirror: col_3 only in new
        r2 = d.diff_tables(d.read_table("o.csv", b"a,b\n1,2\n"), new2, ["a"])
        cell2 = [c for c in r2["changed"][0]["cells"] if c["col"] == "col_3"]
        self.assertEqual((cell2[0]["old"], cell2[0]["new"]), (None, "77"))


class CapVerdictTests(unittest.TestCase):
    """Every cap-driven truncation (row, column, cell, sheet) makes the verdict UNCLEAR, never IDENTICAL."""

    def _run(self, old, new, caps, extra_args=()):
        import tempfile, os
        td = tempfile.TemporaryDirectory(); self.addCleanup(td.cleanup)
        po, pn, out = (os.path.join(td.name, x) for x in ("o.csv", "n.csv", "r.html"))
        Path(po).write_text(old); Path(pn).write_text(new)
        for k, v in caps.items():
            self.addCleanup(setattr, d, k, getattr(d, k)); setattr(d, k, v)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf): rc = d.main([po, pn, "--key", "id", "-o", out, *extra_args])
        return rc, buf.getvalue(), Path(out).read_text()

    def _assert_unclear(self, rc, out, html):
        self.assertEqual(rc, 2); self.assertIn("UNCLEAR", out); self.assertNotIn("IDENTICAL", out)
        self.assertIn("Unclear", html); self.assertNotIn("No differences", html)   # the report file agrees with the CLI verdict

    def test_row_cap_means_unclear(self):
        old = "id,v\n" + "".join(f"{i},{i}\n" for i in range(1, 8))
        self._assert_unclear(*self._run(old, old.replace("7,7", "7,99"), {"MAX_ROW_LOAD": 3}))

    def test_column_cap_means_unclear(self):
        old = "id,a,b,c\n1,x,y,z1\n"
        self._assert_unclear(*self._run(old, old.replace("z1", "z2"), {"MAX_COLS": 3}))

    def test_cell_cap_means_unclear(self):
        old = "id,v\n" + "".join(f"{i},{i}\n" for i in range(1, 8))
        self._assert_unclear(*self._run(old, old.replace("7,7", "7,99"), {"MAX_CELLS": 4}))

    def test_cell_length_clip_means_unclear(self):
        big_a, big_b = "x" * 6000 + "A", "x" * 6000 + "B"
        self._assert_unclear(*self._run("id,v\n1," + big_a + "\n", "id,v\n1," + big_b + "\n", {}))

    def test_sheet_cap_means_unclear(self):
        try: import openpyxl
        except ImportError: self.skipTest("openpyxl not installed")
        import tempfile, os
        def wb(path, tag):
            w = openpyxl.Workbook(); w.active.title = "One"; w.active.append(["id", "v"]); w.active.append(["1", "same"])
            s2 = w.create_sheet("Two"); s2.append(["id", "v"]); s2.append(["1", tag]); w.save(path)
        td = tempfile.TemporaryDirectory(); self.addCleanup(td.cleanup)
        po, pn, out = (os.path.join(td.name, x) for x in ("o.xlsx", "n.xlsx", "r.html"))
        wb(po, "old"); wb(pn, "new")   # the difference lives on the second sheet, past the sheet cap
        self.addCleanup(setattr, d, "MAX_SHEETS", d.MAX_SHEETS); d.MAX_SHEETS = 1
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf): rc = d.main([po, pn, "--key", "id", "-o", out])
        self._assert_unclear(rc, buf.getvalue(), Path(out).read_text())

    def test_no_truncation_still_identical(self):
        rc, out, html = self._run("id,v\n1,a\n", "id,v\n1,a\n", {"MAX_ROW_LOAD": 100, "MAX_COLS": 100, "MAX_CELLS": 10000})
        self.assertEqual(rc, 0); self.assertIn("IDENTICAL", out); self.assertIn("No differences", html)

def mixed_width_xlsx():   # the same logical fixture the browser selftest checks via tests/browser_test.py's mixed.xlsx payload
    import io as _io
    esc = lambda v: str(v).replace("&", "&amp;").replace("<", "&lt;")
    col = lambda j: chr(65 + j) if j < 26 else "A" + chr(65 + j - 26)
    parts = []; r = 0
    for width, count in [(10, 3), (2, 30)]:
        for _ in range(count):
            r += 1
            parts.append(f'<row r="{r}">' + "".join(f'<c r="{col(j)}{r}" t="inlineStr"><is><t>x</t></is></c>' for j in range(width)) + "</row>")
    M = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    buf = _io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/workbook.xml", f'<workbook xmlns="{M}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="x" Target="worksheets/sheet1.xml"/></Relationships>')
        z.writestr("xl/worksheets/sheet1.xml", ("<worksheet xmlns=\"%s\"><sheetData>" % M + "".join(parts) + "</sheetData></worksheet>").encode())
    return buf.getvalue()

MIXED_NOTE = "TRUNCATED: Only the first 1 data rows were loaded (limits: 200,000 rows, 20 cells)."

class XlsxRunningWidthTests(unittest.TestCase):
    """Cyber v0.1.11 LOW: the kept-row rule spends the cell budget on a running width max (like _sheet_grid),
    so 2 rows x 10 cols then 30 narrow rows with MAX_CELLS=20 keeps header + 1 row. tests/selftest.html asserts
    the identical fixture and expectations in the browser (shared parity pair)."""

    def test_mixed_width_running_max(self):
        self.addCleanup(setattr, d, "MAX_CELLS", d.MAX_CELLS); d.MAX_CELLS = 20
        g = next(iter(d.tables_from_xlsx(mixed_width_xlsx()).values()))
        self.assertEqual([len(r) for r in g], [10, 10])   # header + one wide row
        self.assertEqual(getattr(g, "note", ""), MIXED_NOTE)

class V0113(unittest.TestCase):
    """Pally v0.1.13 parity fixtures: shared-string clip note, malformed xlsx, ragged rows (JS twins in tests/selftest.html)."""

    def test_shared_string_clip_carries_the_note(self):
        cols, rows, notes = d.read_table("f.xlsx", xlsx_bytes([["id", "v"], ["1", "y" * 6000]]))   # openpyxl stores it in sharedStrings.xml
        self.assertIn("TRUNCATED: Cells longer than 5,000 characters were shortened.", " ".join(notes))
        self.assertEqual(len(rows[0][1]), 5000)

    def test_malformed_xlsx_is_a_clean_value_error(self):   # same corruption as the JS twin's broken_method fixture
        raw = bytearray(xlsx_bytes([["id", "v"], ["1", "x"]]))
        for sig, off in ((b"PK\x03\x04", 8), (b"PK\x01\x02", 10)):   # every entry: whichever part is read first fails cleanly
            i = raw.find(sig)
            while i != -1: raw[i + off] = 99; i = raw.find(sig, i + 4)
        with self.assertRaises(ValueError) as cm: d.read_table("f.xlsx", bytes(raw))
        self.assertIn("not a supported", str(cm.exception))

    def test_ragged_xlsx_padded_like_the_browser(self):   # rows of 3, 1 and 2 cells, same fixture as the JS twin
        cols, rows, notes = d.read_table("f.xlsx", xlsx_inline_bytes([["a", "b", "c"], ["1"], ["2", "x"]]))
        self.assertEqual(cols, ["a", "b", "c"])
        self.assertEqual(rows, [["1", "", ""], ["2", "x", ""]])   # short rows padded to the header width, never sliced


class V0114BigIntPrecision(unittest.TestCase):
    """Pally v0.1.14: an integer with more than 15 digits loses digits as a float (9007199254740993 and
    9007199254740994 both parse to 9007199254740992), so those columns are compared exactly, with a warning."""

    def diff(self, old_rows, new_rows, **kw):
        import csv as _csv, io as _io
        def csv(rows):
            buf = _io.StringIO(); _csv.writer(buf, lineterminator="\n").writerows(rows)
            return buf.getvalue().encode()
        to = d.read_table("o.csv", csv(old_rows))
        tn = d.read_table("n.csv", csv(new_rows))
        return d.diff_tables(to, tn, ["id"], **kw)

    def test_last_digits_difference_is_seen(self):
        # 9007199254740993 vs ...994: floats call them equal; the exact compare must not
        r = self.diff([["id", "acct"], ["1", "9007199254740993"]], [["id", "acct"], ["1", "9007199254740994"]])
        self.assertTrue(d.is_different(r))
        cell = r["changed"][0]["cells"][0]
        self.assertEqual((cell["col"], cell["old"], cell["new"], cell["delta"]), ("acct", "9007199254740993", "9007199254740994", 1))
        self.assertIsInstance(cell["delta"], int)
        self.assertEqual(r["precision_cols"], ["acct"])

    def test_identical_big_ints_are_identical(self):
        r = self.diff([["id", "acct"], ["1", "9007199254740993"]], [["id", "acct"], ["1", "9007199254740993"]])
        self.assertFalse(d.is_different(r))
        self.assertEqual(r["precision_cols"], ["acct"])   # exact comparison still engaged (and disclosed)

    def test_grouped_and_plain_big_ints_match(self):
        r = self.diff([["id", "acct"], ["1", "9007199254740993"]], [["id", "acct"], ["1", "9,007,199,254,740,993"]])
        self.assertFalse(d.is_different(r))

    def test_eu_dot_grouped_integer_stays_text(self):
        # "9.007.199.254.740.993": numparse refuses dot-only groups (no decimal comma) as ambiguous, so the exact
        # path refuses it too and the raw text compare still catches the difference - no float ever gets to lie
        r = self.diff([["id", "acct"], ["1", "9.007.199.254.740.993"]], [["id", "acct"], ["1", "9.007.199.254.740.994"]], decimal="comma")
        self.assertTrue(d.is_different(r))
        self.assertEqual(r["changed"][0]["cells"][0]["delta"], None)
        self.assertEqual(r["precision_cols"], [])

    def test_tolerance_applies_to_big_ints(self):
        old = [["id", "acct"], ["1", "9007199254740993"]]
        new = [["id", "acct"], ["1", "9007199254740995"]]
        self.assertFalse(d.is_different(self.diff(old, new, tolerance=2)))
        self.assertTrue(d.is_different(self.diff(old, new, tolerance=1)))

    def test_fifteen_digits_stay_on_the_float_path(self):
        r = self.diff([["id", "acct"], ["1", "999999999999999"]], [["id", "acct"], ["1", "999999999999998"]])
        self.assertEqual(r["precision_cols"], [])   # exactly representable: no warning, no exact path
        self.assertTrue(d.is_different(r))

    def test_big_int_against_blank_or_text(self):
        # exact path with only one side an integer: same cell-compare rules as the rest - equal raw text is not a
        # change, data against blank is a change (delta None: no exact number on both sides)
        r = self.diff([["id", "acct"], ["1", "9007199254740993"]], [["id", "acct"], ["1", "9007199254740993"]])
        self.assertFalse(d.is_different(r))
        for other in ("", "  ", "pending"):
            r = self.diff([["id", "acct"], ["1", "9007199254740993"]], [["id", "acct"], ["1", other]])
            self.assertTrue(d.is_different(r), other)
            self.assertEqual(r["changed"][0]["cells"][0]["delta"], None)

    def test_html_shows_exact_delta_and_warning(self):
        r = self.diff([["id", "acct"], ["1", "10000000000000000"]], [["id", "acct"], ["1", "9007199254740993"]])
        self.assertEqual(r["changed"][0]["cells"][0]["delta"], -992800745259007)
        html = d.render_html(r, "o.csv", "n.csv")
        self.assertIn("-992,800,745,259,007", html)   # every digit, grouped - no float noise
        self.assertIn("Numbers with more than 15 significant digits were compared exactly", html)
        self.assertIn("acct", html)

    def test_fmt_num_int(self):
        self.assertEqual(d.fmt_num(-992800745259007), "-992,800,745,259,007")
        self.assertEqual(d.fmt_num(1), "1")


class V0115IntCapAndZipEof(unittest.TestCase):
    """Cyber v0.1.15: (1) a 4301-5000 digit integer cell must not hit the CPython int-str cap (exit 2) and must
    stay exact and in parity with the JS BigInt path; (2) a zip part that dies mid-read escapes the reader as a
    raw EOFError - _read_part/stream_xml convert it to the same clean ValueError as every other reader error."""

    def diff(self, old_rows, new_rows):
        import csv as _csv, io as _io
        def b(rows):
            buf = _io.StringIO(); _csv.writer(buf, lineterminator="\n").writerows(rows)
            return buf.getvalue().encode()
        return d.diff_tables(d.read_table("o.csv", b(old_rows)), d.read_table("n.csv", b(new_rows)), ["id"])

    def test_5000_digit_integers_compare_exactly(self):
        # "9"*4999+"3" vs "9"*4999+"4": over the 4300-digit default cap; a float or a crash would both be wrong
        r = self.diff([["id", "a"], ["1", "9" * 4999 + "3"]], [["id", "a"], ["1", "9" * 4999 + "4"]])
        self.assertTrue(d.is_different(r))
        self.assertEqual(r["changed"][0]["cells"][0]["delta"], 1)
        self.assertEqual(r["precision_cols"], ["a"])
        r = self.diff([["id", "a"], ["1", "9" * 5000]], [["id", "a"], ["1", "9" * 5000]])
        self.assertFalse(d.is_different(r))

    def test_int_cap_fallback_is_exact_text(self):
        # force the int-str cap down so int() really fails: the canonical-text fallback must still compare exactly
        import sys
        if not hasattr(sys, "set_int_max_str_digits"): self.skipTest("interpreter has no int-str cap")
        old = sys.get_int_max_str_digits()
        sys.set_int_max_str_digits(640)
        try:
            r = self.diff([["id", "a"], ["1", "9" * 999 + "3"]], [["id", "a"], ["1", "9" * 999 + "3"]])
            self.assertFalse(d.is_different(r))   # equal past the cap: no false difference
            r = self.diff([["id", "a"], ["1", "0" * 100 + "9" * 999]], [["id", "a"], ["1", "9" * 999]])
            self.assertFalse(d.is_different(r))   # leading zeros canonicalize away
            r = self.diff([["id", "a"], ["1", "9" * 999 + "3"]], [["id", "a"], ["1", "9" * 999 + "4"]])
            self.assertTrue(d.is_different(r))
            self.assertIsNone(r["changed"][0]["cells"][0]["delta"])   # no delta digits past the cap
            r = self.diff([["id", "a"], ["1", "9" * 999]], [["id", "a"], ["1", "12345"]])
            self.assertTrue(d.is_different(r))   # mixed canonical-text vs plain int
        finally:
            sys.set_int_max_str_digits(old)

    def test_zip_part_eof_is_a_clean_value_error(self):
        # a seekable archive whose medium dies mid-member: zipfile raises a raw EOFError (the cyber crash class);
        # _read_part and stream_xml must convert it, not leak a traceback
        import io as _io, zipfile as _zf
        class BadSector(_io.BytesIO):
            def __init__(self, data, dead_from, dead_to):
                super().__init__(data); self.dead_from, self.dead_to = dead_from, dead_to
            def read(self, n=-1):
                pos = self.tell()
                if self.dead_from <= pos < self.dead_to: return b""
                if n < 0: n = self.dead_from - pos if pos < self.dead_from else -1
                elif pos < self.dead_from: n = min(n, self.dead_from - pos)
                return super().read(n)
        buf = _io.BytesIO()
        with _zf.ZipFile(buf, "w", _zf.ZIP_DEFLATED) as z:
            z.writestr("a.txt", "x" * 2000)
        data = buf.getvalue()
        info = _zf.ZipFile(_io.BytesIO(data)).infolist()[0]
        ds = info.header_offset + 30 + len(info.filename) + len(info.extra)
        z = _zf.ZipFile(BadSector(data, ds + info.compress_size // 2, ds + info.compress_size))
        try:
            d._read_part(z, "a.txt")
        except ValueError as e:
            self.assertIn("unreadable zip part", str(e))
        else:
            self.fail("a mid-part EOF must surface as ValueError")
        sink = []
        try:
            d.stream_xml(z, "a.txt", lambda n, a: None, lambda n: None, lambda s: sink.append(s))
        except ValueError as e:
            self.assertIn("unreadable zip part", str(e))
        else:
            self.fail("a mid-stream EOF must surface as ValueError")

class V0116(unittest.TestCase):
    """Pally v0.1.16: decimals past 15 significant digits compare exactly (a float rounds them), invalid xlsx
    shared-string references read as empty on both engines, and the zip-bomb caps are pinned by tests."""

    def test_high_precision_decimals_compared_exactly(self):
        old = b"id,price\n1,1.0000000000000001\n2,5\n"; new = b"id,price\n1,1.0000000000000000\n2,5\n"
        r = d.diff_tables(d.read_table("o.csv", old), d.read_table("n.csv", new), ["id"], 0.0)
        self.assertTrue(d.is_different(r))   # the reproduction: through float both read as 1.0 and matched at tolerance 0
        cell = r["changed"][0]["cells"][0]
        self.assertEqual((cell["old"], cell["new"]), ("1.0000000000000001", "1.0000000000000000"))
        self.assertIsNone(cell["delta"])   # no delta digits at this scale
        self.assertEqual(r["precision_cols"], ["price"])
        same = d.diff_tables(d.read_table("o.csv", old), d.read_table("n.csv", old), ["id"], 0.0)
        self.assertFalse(d.is_different(same))
        eq = d.diff_tables(d.read_table("o.csv", b"id,v\n1,1.00000000000000001e5\n"), d.read_table("n.csv", b"id,v\n1,100000.000000000001\n"), ["id"], 0.0)
        self.assertFalse(d.is_different(eq))   # the same value in another notation canonizes equal
        mix = d.diff_tables(d.read_table("o.csv", b"id,v\n1,123456789012345678.5\n"), d.read_table("n.csv", b"id,v\n1,123456789012345678\n"), ["id"], 0.0)
        self.assertTrue(d.is_different(mix))   # decimal vs integer at the same scale: the .5 is real data
        self.assertIsNone(mix["changed"][0]["cells"][0]["delta"])

    def test_fifteen_significant_digits_stay_on_the_float_path(self):
        r = d.diff_tables(d.read_table("o.csv", b"id,v\n1,1.23456789012345\n"), d.read_table("n.csv", b"id,v\n1,1.23456789012346\n"), ["id"], 0.0)
        self.assertEqual(r["precision_cols"], [])   # 15 significant digits: a double still holds these
        self.assertIsNotNone(r["changed"][0]["cells"][0]["delta"])

    def test_precision_warning_names_numbers(self):
        r = d.diff_tables(d.read_table("o.csv", b"id,v\n1,1.0000000000000001\n"), d.read_table("n.csv", b"id,v\n1,2\n"), ["id"], 0.0)
        html = d.render_html(r, "o.csv", "n.csv")
        self.assertIn("Numbers with more than 15 significant digits were compared exactly", html)
        self.assertIn("v", r["precision_cols"])

    def test_invalid_shared_string_indexes_are_empty(self):
        from test_js_parity import _crafted_ss_xlsx   # refs -1, 1.5 and 999 are invalid; 0 and 1 are not
        cols, rows, _ = d.read_table("f.xlsx", _crafted_ss_xlsx())
        self.assertEqual(list(cols), ["col_1", "col_2", "col_3", "beta"])   # -1 no longer wraps to the LAST string (fabricated data)
        self.assertEqual([list(r) for r in rows], [["alpha", "", "", ""]])

    def test_zip_bomb_caps(self):
        import io, zipfile
        def build(entries):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for n, b in entries: z.writestr(n, b)
            return buf.getvalue()
        with self.assertRaises(ValueError) as cm:   # over 100:1 compression on a part over 1 MB
            d.safe_zip(build([("big.xml", b"0" * (2 * 1024 * 1024))]))
        self.assertIn("zip bomb", str(cm.exception))
        with self.assertRaises(ValueError) as cm:   # total uncompressed over 200 MB, each part at exactly 1 MB (under the ratio trigger)
            d.safe_zip(build([("p%03d.xml" % i, b"0" * (1024 * 1024)) for i in range(201)]))
        self.assertIn("too large", str(cm.exception))
        with self.assertRaises(ValueError) as cm:   # over 5000 parts
            d.safe_zip(build([("p%d" % i, b"x") for i in range(5001)]))
        self.assertIn("too many parts", str(cm.exception))
class V0117(unittest.TestCase):
    """Pally v0.1.17: tolerance on the exact-decimal path, and no int-str-cap ValueError at any digit count."""
    def test_canon_dec_oversized_exponents(self):
        self.assertEqual(d._canon_dec("1e" + "9" * 4300), "1e" + "9" * 4300)   # over the default 4300 cap
        self.assertEqual(d._canon_dec("1e" + "9" * 6400), "1e" + "9" * 6400)   # over the raised 6400 cap
        self.assertEqual(d._canon_dec("1.5e" + "9" * 7000), "15e" + d._huge_str(d._huge_int("9" * 7000) - 1))   # exponent arithmetic stays exact at any length
        self.assertEqual(d._canon_dec("2e-" + "9" * 7000), "2e-" + "9" * 7000)   # negative oversized exponent
    def test_huge_int_str_round_trip(self):
        for n in (4300, 6400, 6401, 9000):
            v = d._huge_int("9" * n); self.assertEqual(d._huge_str(v), "9" * n)
            self.assertEqual(d._huge_str(-v), "-" + "9" * n)
        self.assertEqual(d._huge_str(d._huge_int("-0")), "0")
    def test_exact_within_tol(self):
        W = d._exact_within_tol
        self.assertTrue(W("10000000000000001e-16", "1e0", 0.01))   # Pally's case: 1e-16 apart
        self.assertFalse(W("10000000000000001e-16", "1e0", 1e-18))
        self.assertTrue(W("10000000000000001e-16", "10000000000000001e-16", 0.0))   # equality still rules at tol 0
        self.assertFalse(W("10000000000000001e-16", "1e0", 0.0))
        self.assertTrue(W("3141592653589793238462643e-24", "31415926535897932384626435e-25", 1e-24))   # exact diff 5e-25
        self.assertFalse(W("3141592653589793238462643e-24", "31415926535897932384626435e-25", 1e-26))
        self.assertTrue(W("9007199254740993e0", "90071992547409935e-1", 0.5))   # mixed int/decimal pair
        self.assertFalse(W("9007199254740993e0", "90071992547409935e-1", 0.4))
        self.assertTrue(W("-10000000000000001e-16", "-10000000000000002e-16", 0.01))   # negatives
        self.assertTrue(W("10000000000000001e-100016", "20000000000000002e-2000016", 0.01))   # both astronomically tiny
        self.assertFalse(W("10000000000000001e10000000", "10000000000000002e-20000000", 0.01))   # astronomical spread
        self.assertTrue(W("1e0", "2e0", float("inf")))   # +inf absorbs, like the float path
        self.assertFalse(W("1e0", "2e0", float("nan")))   # nan never matches
    def test_shared_huge_exponent_is_instant(self):   # cyber v0.1.18: was an 18s block + RangeError (JS) / 166MB int + MemoryError (py)
        import time as _t
        W = d._exact_within_tol; t0 = _t.monotonic()
        self.assertFalse(W("10000000000000001e399999984", "20000000000000002e399999984", 1))   # the diff dwarfs tol 1
        self.assertTrue(W("10000000000000001e-400000016", "20000000000000002e-400000016", 1))   # both astronomically tiny
        self.assertTrue(W("10000000000000001e399999984", "10000000000000001e399999984", 1))   # identical
        self.assertTrue(W("10000000000000001e399999984", "20000000000000002e399999984", float("inf")))
        self.assertLess(_t.monotonic() - t0, 20)   # the old code needed 90s+ and 166MB here; the margin rules answer without materializing
    def test_indecisive_margin_still_materializes_exactly(self):
        W = d._exact_within_tol   # xt close to the operands' scale: no magnitude shortcut, exact aligned arithmetic decides
        self.assertTrue(W("10000000000000001e-16", "10000000000000002e-16", 1e-16))   # exactly 1e-16 apart, tol == diff
        self.assertFalse(W("10000000000000001e-16", "10000000000000003e-16", 1e-16))
    def test_diff_tables_tolerance_on_exact_path(self):
        old = (["id", "v"], [["1", "1.0000000000000001"]], [])
        new = (["id", "v"], [["1", "1.0000000000000000"]], [])
        self.assertEqual(len(d.diff_tables(old, new, ["id"], 0.01)["changed"]), 0)
        self.assertEqual(len(d.diff_tables(old, new, ["id"], 0.0)["changed"]), 1)

if __name__ == "__main__":
    unittest.main(verbosity=1)
