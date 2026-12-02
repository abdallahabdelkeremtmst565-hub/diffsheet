"""DiffSheet harder tier: diff invariants from property-based random tables, plus a large-input
performance budget. Seeded and deterministic, stdlib only.

Invariants under test:
  * a table diffed against itself is empty
  * added/removed are symmetric (diff(A,B).added == diff(B,A).removed)
  * row order never changes the diff (keys define identity)
  * tolerance bounds: a change of exactly --tolerance is silent, one epsilon more is reported
  * schema changes (added/removed/ignored columns) are detected faithfully
"""
import random, time, unittest

from diffsheet import diff_tables, is_different
import diffsheet as d

SEED = 20261202
COLS = ["id", "name", "price", "qty"]


def table(rows, cols=COLS):
    return (list(cols), [list(r) for r in rows], [])


def keyset(pairs):
    return {k for k, _row in pairs}


def changed_map(d):
    return {c["key"]: {(cell["col"], cell["old"], cell["new"]) for cell in c["cells"]} for c in d["changed"]}


class TestInvariants(unittest.TestCase):
    def test_fuzz_nul_csv_and_bad_part_read(self):
        with self.assertRaises(ValueError): d.read_table("o.csv", b"\x00")   # NUL hit the dialect peek, not the guarded main loop
        import io as _io, zipfile as _zf
        b = _io.BytesIO()
        with _zf.ZipFile(b, "w") as z: z.writestr("xl/sharedStrings.xml", "<sst/>")
        raw = bytearray(b.getvalue()); i = raw.find(b"xl/sharedStrings.xml")
        raw[i:i+4] = b"xl/x"   # local header name differs from the central directory
        with self.assertRaises(ValueError): d.read_table("o.xlsx", bytes(raw))   # BadZipFile from the part READ, normalized
        b = _io.BytesIO()
        with _zf.ZipFile(b, "w", _zf.ZIP_BZIP2) as z: z.writestr("xl/sharedStrings.xml", "<sst/>" * 20)
        raw = bytearray(b.getvalue()); raw[70] ^= 0xFF   # smash the compressed payload: the decompressor fails mid-part
        with self.assertRaises(ValueError): d.read_table("o.xlsx", bytes(raw))   # OSError from the decompressor, normalized
    def setUp(self):
        rng = random.Random(SEED)
        self.rows = [[str(i), f"item{i}", f"{i}.50", str(i % 7)] for i in range(500)]

    def test_self_diff_is_empty(self):
        t = table(self.rows)
        self.assertFalse(is_different(diff_tables(t, table(self.rows), ["id"])))

    def test_added_removed_symmetry(self):
        old, new = self.rows[:400], self.rows[100:]
        d1 = diff_tables(table(old), table(new), ["id"])
        d2 = diff_tables(table(new), table(old), ["id"])
        self.assertEqual(keyset(d1["added"]), keyset(d2["removed"]))
        self.assertEqual(keyset(d1["removed"]), keyset(d2["added"]))

    def test_changed_symmetry_with_sides_swapped(self):
        new = [r[:] for r in self.rows]
        for i in range(0, 500, 25): new[i][2] = f"{i}.75"   # change every 25th price
        d1 = diff_tables(table(self.rows), table(new), ["id"])
        d2 = diff_tables(table(new), table(self.rows), ["id"])
        swapped = {k: {(c, n, o) for (c, o, n) in cells} for k, cells in changed_map(d2).items()}
        self.assertEqual(changed_map(d1), swapped)

    def test_row_order_is_irrelevant(self):
        rng = random.Random(SEED + 1)
        new = [r[:] for r in self.rows]
        for i in range(0, 500, 40): new[i][1] = f"renamed{i}"
        shuffled = new[:]
        rng.shuffle(shuffled)
        d1 = diff_tables(table(self.rows), table(new), ["id"])
        d2 = diff_tables(table(self.rows), table(shuffled), ["id"])
        self.assertEqual(keyset(d1["added"]), keyset(d2["added"]))
        self.assertEqual(keyset(d1["removed"]), keyset(d2["removed"]))
        self.assertEqual(changed_map(d1), changed_map(d2))

    def test_tolerance_bounds(self):
        old = [["1", "a", "5.00", "1"]]
        for delta, expect_change in (("5.05", False), ("5.050000001", True), ("4.95", False), ("4.949999999", True)):
            d = diff_tables(table(old), table([["1", "a", delta, "1"]]), ["id"], tolerance=0.05)
            self.assertEqual(bool(d["changed"]), expect_change, f"delta {delta} at tolerance 0.05")
        exact = diff_tables(table(old), table([["1", "a", "5.05", "1"]]), ["id"], tolerance=0.05)
        self.assertFalse(is_different(exact))

    def test_tolerance_applies_per_cell_not_globally(self):
        old = [["1", "a", "5.00", "1"], ["2", "b", "9.00", "1"]]
        new = [["1", "a", "5.05", "1"], ["2", "b", "9.20", "1"]]
        d = diff_tables(table(old), table(new), ["id"], tolerance=0.05)
        self.assertEqual([c["key"] for c in d["changed"]], [("2",)])   # only the row past tolerance (keys are tuples)

    def test_schema_changes_detected_and_ignorable(self):
        old = table(self.rows[:10])
        new_cols = COLS + ["discount"]
        new_rows = [r + ["0"] for r in self.rows[:10]]
        d = diff_tables(old, (new_cols, new_rows, []), ["id"])
        self.assertEqual(d["added_cols"], ["discount"])
        d2 = diff_tables(old, (new_cols, new_rows, []), ["id"], ignore=("discount",))
        self.assertFalse(is_different(d2))
        d3 = diff_tables((new_cols, new_rows, []), old, ["id"])
        self.assertEqual(d3["removed_cols"], ["discount"])

    def test_random_tables_never_fabricate_rows(self):
        rng = random.Random(SEED + 2)
        for _ in range(100):
            n = rng.randrange(0, 60)
            rows = [[str(i), f"n{i}", f"{rng.randrange(1000)}.{rng.randrange(100):02d}"] for i in range(n)]
            cols = ["id", "name", "price"]
            keep = [r for r in rows if rng.random() > 0.2]
            d = diff_tables((cols, rows, []), (cols, keep, []), ["id"])
            self.assertEqual(keyset(d["removed"]), {(r[0],) for r in rows if r not in keep})
            self.assertFalse(d["added"])
            self.assertFalse(d["changed"])
            self.assertEqual(d["old_rows"], n)
            self.assertEqual(d["new_rows"], len(keep))


class TestPerformance(unittest.TestCase):
    def test_100k_multi_column_diff_budget(self):
        rng = random.Random(SEED + 3)
        cols = ["id", "sku", "price", "qty", "weight", "flag"]
        old = [[str(i), f"s{i}", f"{i % 500}.{i % 100:02d}", str(i % 50), f"{i % 1000}g", "y"] for i in range(100000)]
        new = [r[:] for r in old]
        for i in range(0, 100000, 100):   # 1% changed, spread across columns
            new[i][2] = f"{i % 500}.{i % 100:02d}5"
        t0 = time.monotonic()
        d = diff_tables((cols, old, []), (cols, new, []), ["id"])
        el = time.monotonic() - t0
        self.assertEqual(len(d["changed"]), 1000)
        self.assertLess(el, 30, f"100k-row 6-column diff took {el:.1f}s (budget 30s)")
        print(f"\n100k-row 6-column diff: {el:.2f}s")


if __name__ == "__main__":
    unittest.main(verbosity=1)
