# DiffSheet

Key-based diff of two CSV or XLSX files. It matches rows by a key column (or several), and reports added rows, removed rows, changed rows down to the single cell, schema changes (added/removed columns), and numeric deltas. One self-contained HTML report comes out. Everything runs locally; nothing is uploaded.

Two ways to use it, same rules:

- **CLI** (`diffsheet.py`): Python 3.10+, standard library only, no installs.
- **Browser page** (`index.html`): pure JavaScript, no libraries, no server. Open the file, pick two files, compare. Files are read in your browser and never leave the device. It even reads XLSX on its own (a small built-in ZIP/inflate reader), so nothing needs a network.

## CLI

```
python3 diffsheet.py old.csv new.xlsx --key id -o report.html
python3 diffsheet.py a.csv b.csv --key region,sku --tolerance 0.01 --ignore updated_at,notes
python3 diffsheet.py a.csv b.csv --key id --decimal comma      # force 1,25 = 1.25
```

- `--key col1,col2` (required): column(s) that identify a row. Must be unique in each file; duplicates stop the run with the offending keys listed.
- `--tolerance 0.01`: numbers closer than this count as equal (default 0). Deltas are still shown for real changes.
- `--ignore col1,col2`: skip these columns completely.
- `--decimal auto|comma|dot`: how to read `1,234` vs `1,25`. Auto decides per column (a full thousands pattern is thousands; anything else is a decimal comma), and the report names every column read as decimal-comma so you can check.
- `--sheet name`: pick the sheet for XLSX inputs (default: first sheet).
- Exit code: **1** when the files differ, **0** when identical, **2** on errors (missing key, duplicate keys, unreadable file, report path equal to an input file). Input size is checked before reading; the report is written atomically (never a half-written file, never over an input).

The text summary goes to stdout; the HTML report has the details: summary counts, schema changes, changed rows with old/new values and signed deltas, then full added and removed rows.

## What counts as a change

- Rows match by key, in any order. Reordered rows or reordered columns are not changes; columns are matched by name.
- A value present in one file and blank in the other is a change; two different spellings of blank are not.
- Numbers compare as numbers (both locales read), so `1.25` equals `1,25` under auto; other values compare as exact text.
- A column that exists in only one file is a schema change, not one change per row.

## Verdicts and exit codes

The CLI prints one verdict and the report shows the same call: DIFFERENT (exit 1) when a difference was found, IDENTICAL (exit 0) when every loaded row, column and key matched, and UNCLEAR (exit 2) when no difference showed in the loaded data but a safety cap cut something off (rows, columns, cells, cell length, or sheets - the notes say which). A truncation can hide a difference, so a truncated comparison is never called IDENTICAL. Exit 2 also covers usage and file errors.

## Limits

- Inputs are capped at 50 MB per file, 200,000 rows, 2,000,000 cells, 1,000 columns, 5,000 characters per cell. Anything cut is named in the report, never silent.
- Each report section shows at most 1,000 rows and says so; the summary counts always cover everything.
- Duplicate headers are renamed (`price`, `price_2`, and a header already named `price_2` becomes `price_2_2` - suffixes never collide) with a note. Composite keys compare the key cells as a unit, so any cell text (even control characters) can never fake a key collision.
- A 100,000-row diff takes about 2 seconds (Python 3.10, ordinary container).

## Screenshots

![Report](docs/01-light-report.svg)
![Mobile](docs/02-mobile-report.svg)

## Tests

```
python3 test.py                  # 64 unit tests (change types, duplicates, reordering, BOM, locales, timing, escaping, exit codes, xlsx loaders, parity fixtures)
python3 test_hard.py             # 10 hostile-input tests (caps, hostile zips, fuzz findings)
python3 test_numparse.py         # 25 shared number-parser tests (the canonical copy is pinned by sha256)
python3 test_numparse_diff.py    # 5 seeded differential tests against the locale variants
python3 test_js_parity.py        # 7 Python-vs-JS parity tests (needs node; the XLSX cap-verdict ones also drive headless Chrome)
python3 tests/browser_test.py    # drives the JS page in headless Chrome: JS self-test, demo render, real file-picker test, screenshots
python3 fuzz_targets.py --seconds 60 --seed 1234   # coverage-guided fuzzer over the loaders
```

The browser test needs Chrome and `pip install websocket-client`. The JS self-test (`tests/selftest.html`) runs only through `tests/browser_test.py`: its xlsx fixtures are generated fresh there and injected as `window.__B64`, so opening the file directly fails on purpose instead of testing nothing.

## Files

- `diffsheet.py` — CLI + diff engine + HTML report
- `index.html`, `app.js`, `app.css` — the browser page
- `test.py`, `tests/` — tests and fixtures
- `sample/` — two small product files to try

## License

MIT (see LICENSE). Sample data is synthetic.
