# Browser test for the pure-JS page (drives Chrome over the debug port). Needs Chrome and `pip install websocket-client`.
# Usage: python3 tests/browser_test.py   (prints PASS/FAIL, writes screenshots to docs/, exits 1 on any FAIL)
import io, json, os, subprocess, sys, tempfile, time, urllib.request, base64, zipfile
import websocket

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
port = 9345
chrome = next((c for c in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser") if __import__("shutil").which(c)), None)
if not chrome: sys.exit("no Chrome/Chromium binary found")
chrome_log = tempfile.NamedTemporaryFile(mode="w+", prefix="ds-chrome-", suffix=".log", delete=False)
profile = tempfile.mkdtemp(prefix="ds-chrome-profile-")
proc = subprocess.Popen([chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--disable-dev-shm-usage",
    "--allow-file-access-from-files",   # the self-test page loads app.js from file://
    f"--remote-debugging-port={port}", f"--user-data-dir={profile}", "--window-size=1280,1000", "about:blank"],
    stdout=subprocess.DEVNULL, stderr=chrome_log)
deadline = time.time() + 15
while True:
    try: tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json")); break
    except Exception:
        if proc.poll() is not None:
            chrome_log.seek(0); sys.exit("Chrome died:\n" + chrome_log.read()[-2000:])
        if time.time() > deadline: sys.exit("Chrome's debug port never opened within 15s.")
        time.sleep(0.25)
ws = websocket.create_connection([t for t in tabs if t["type"] == "page"][0]["webSocketDebuggerUrl"]); ws.settimeout(5)
n = 0
def send(m, p=None):
    global n; n += 1; ws.send(json.dumps({"id": n, "method": m, "params": p or {}}))
    while True:
        try: r = json.loads(ws.recv())
        except websocket.WebSocketTimeoutException: return {}   # page busy (sync XHR on main thread); caller retries
        if r.get("id") == n: return r.get("result", {})
def js(expr):
    r = send("Runtime.evaluate", {"expression": expr, "awaitPromise": True, "returnByValue": True})
    if "exceptionDetails" in r: raise RuntimeError(json.dumps(r["exceptionDetails"])[:600])
    return r.get("result", {}).get("value")
FAILED = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond: FAILED.append(name)
try:
    send("Runtime.enable"); send("Page.enable")
    # The self-test's xlsx payloads are generated fresh here (no binary fixtures in the repo):
    # old/new via openpyxl, old_stored as inline-XML (openpyxl cannot emit inlineStr cells).
    def xlsx_openpyxl(rows):
        import openpyxl
        wb = openpyxl.Workbook(); ws = wb.active
        for row in rows: ws.append(row)
        buf = io.BytesIO(); wb.save(buf)
        return buf.getvalue()
    def xlsx_inline(rows):
        esc = lambda v: str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        parts = ['<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>']
        for i, row in enumerate(rows):
            parts.append(f'<row r="{i + 1}">' + "".join(
                f'<c r="{chr(65 + j)}{i + 1}" t="inlineStr"><is><t>{esc(v)}</t></is></c>' for j, v in enumerate(row)) + "</row>")
        parts.append("</sheetData></worksheet>")
        M = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", f'<workbook xmlns="{M}" xmlns:r="{R}"><sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="x" Target="worksheets/sheet1.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", "".join(parts).encode())
        return buf.getvalue()
    OLD_ROWS = [["id", "name", "price", "qty"], ["1", "apple", "1.25", "10"], ["2", "banana", "0.50", "20"], ["3", "cherry", "3.00", "5"]]
    NEW_ROWS = [["id", "name", "price", "qty"], ["1", "apple", "1.25", "10"], ["2", "banana", "0.75", "20"], ["4", "date", "2.10", "3"]]
    def xlsx_two_sheets():
        esc2 = lambda v: str(v).replace("&", "&amp;").replace("<", "&lt;")
        def sheet_xml(rows):
            return ("<worksheet xmlns=\"http://schemas.openxmlformats.org/spreadsheetml/2006/main\"><sheetData>"
                    + "".join(f'<row r="{i + 1}">' + "".join(f'<c r="{chr(65 + j)}{i + 1}" t="inlineStr"><is><t>{esc2(v)}</t></is></c>' for j, v in enumerate(row)) + "</row>" for i, row in enumerate(rows))
                    + "</sheetData></worksheet>")
        M = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", f'<workbook xmlns="{M}" xmlns:r="{R}"><sheets><sheet name="One" sheetId="1" r:id="rId1"/><sheet name="Two" sheetId="2" r:id="rId2"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="x" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="x" Target="worksheets/sheet2.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", sheet_xml([["id", "v"], ["1", "same"]]).encode())
            z.writestr("xl/worksheets/sheet2.xml", sheet_xml([["id", "v"], ["1", "hidden"]]).encode())
        return buf.getvalue()
    def xlsx_mixed_width():
        esc3 = lambda v: str(v).replace("&", "&amp;").replace("<", "&lt;")
        col = lambda j: chr(65 + j) if j < 26 else "A" + chr(65 + j - 26)
        parts = []; r = 0
        for width, count in [(10, 3), (2, 30)]:
            for _ in range(count):
                r += 1
                parts.append(f'<row r="{r}">' + "".join(f'<c r="{col(j)}{r}" t="inlineStr"><is><t>x</t></is></c>' for j in range(width)) + "</row>")
        M = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", f'<workbook xmlns="{M}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>')
            z.writestr("xl/_rels/workbook.xml.rels", b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="x" Target="worksheets/sheet1.xml"/></Relationships>')
            z.writestr("xl/worksheets/sheet1.xml", ("<worksheet xmlns=\"%s\"><sheetData>" % M + "".join(parts) + "</sheetData></worksheet>").encode())
        return buf.getvalue()
    def xlsx_broken_method():   # the v0.1.13 malformed-xlsx fixture: compression method 99, same corruption as FuzzZipErrors in test.py
        raw = bytearray(xlsx_openpyxl([["id", "v"], ["1", "x"]]))
        loc, cen = raw.find(b"PK\x03\x04"), raw.find(b"PK\x01\x02")
        raw[loc + 8] = 99; raw[cen + 10] = 99
        return bytes(raw)
    def xlsx_ragged():   # rows of 3, 1 and 2 cells: the ragged-row parity fixture (py twin: class V0113 in test.py)
        return xlsx_inline([["a", "b", "c"], ["1"], ["2", "x"]])
    CAP_BASE = [["id", "v"]] + [[str(i), str(i)] for i in range(1, 11)]   # v0.1.14 cap-verdict parity fixtures (py twin: TestJsXlsxVerdictParity)
    cap_past = [list(r) for r in CAP_BASE]; cap_past[9][1] = "changed"   # past a MAX_ROWS=4 cap
    cap_in = [list(r) for r in CAP_BASE]; cap_in[1][1] = "changed"       # inside it
    payloads = {"old.xlsx": xlsx_openpyxl(OLD_ROWS), "new.xlsx": xlsx_openpyxl(NEW_ROWS), "old_stored.xlsx": xlsx_inline(OLD_ROWS), "two_sheets.xlsx": xlsx_two_sheets(), "mixed.xlsx": xlsx_mixed_width(),
                "long_ss.xlsx": xlsx_openpyxl([["id", "v"], ["1", "y" * 6000]]), "broken_method.xlsx": xlsx_broken_method(), "ragged.xlsx": xlsx_ragged(),
                "cap_base.xlsx": xlsx_openpyxl(CAP_BASE), "cap_past.xlsx": xlsx_openpyxl(cap_past), "cap_in.xlsx": xlsx_openpyxl(cap_in)}
    b64 = {k: base64.b64encode(v).decode() for k, v in payloads.items()}
    send("Page.addScriptToEvaluateOnNewDocument", {"source": "window.__B64 = " + json.dumps(b64) + ";"})   # in place before any page script runs
    send("Page.navigate", {"url": "file://" + os.path.join(HERE, "selftest.html")})
    out = ""
    for _ in range(30):
        time.sleep(0.5)
        try: out = js("document.getElementById('out') && document.getElementById('out').textContent || ''") or ""
        except Exception: out = ""
        if "RESULT:" in out: break
    print(out)
    check("js self-test all pass", "RESULT: ALL PASS" in out)

    # screenshots of the demo diff (the same view a user gets)
    os.makedirs(os.path.join(ROOT, "docs"), exist_ok=True)
    send("Emulation.setDeviceMetricsOverride", {"width": 1280, "height": 1000, "deviceScaleFactor": 1, "mobile": False})
    send("Page.navigate", {"url": "file://" + os.path.join(ROOT, "index.html") + "?demo=1"})
    time.sleep(2)
    check("demo renders report", js("!!document.querySelector('#result h1')"))
    txt = js("document.querySelector('#result').textContent") or ""
    check("demo shows banana's price change with delta", "0.75" in txt and "+0.25" in txt)
    check("demo shows removed row cherry", "cherry" in txt)
    check("demo shows added row date", "date" in txt)
    js("window.scrollTo(0,0)"); time.sleep(0.3)
    h = js("document.body.scrollHeight") or 2000
    shot = send("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": True, "clip": {"x": 0, "y": 0, "width": 1280, "height": min(h, 4000), "scale": 1}})
    open(os.path.join(ROOT, "docs", "01-light-report.png"), "wb").write(base64.b64decode(shot["data"]))
    send("Emulation.setDeviceMetricsOverride", {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True})
    time.sleep(1)
    js("window.scrollTo(0,0)"); time.sleep(0.3)
    h = js("document.body.scrollHeight") or 2000
    shot = send("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": True, "clip": {"x": 0, "y": 0, "width": 390, "height": min(h, 4000), "scale": 1}})
    open(os.path.join(ROOT, "docs", "02-mobile-report.png"), "wb").write(base64.b64decode(shot["data"]))
    print("screenshots: docs/01-light-report.png, docs/02-mobile-report.png")

    # v0.1.14: the real file-picker path (readInput -> parseCSV/tableFromXlsx -> runDiff), driven through CDP
    # DOM.setFileInputFiles - headless Chrome's supported way to put files on an <input type=file>.
    old_f = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False); old_f.write("id,acct\n1,9007199254740993\n"); old_f.close()
    new_f = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False); new_f.write("id,acct\n1,9007199254740994\n"); new_f.close()
    send("Page.navigate", {"url": "file://" + os.path.join(ROOT, "index.html")})
    time.sleep(1)
    doc = send("DOM.getDocument", {"depth": 1})
    def node_id(sel):
        return send("DOM.querySelector", {"nodeId": doc["root"]["nodeId"], "selector": sel})["nodeId"]
    send("DOM.setFileInputFiles", {"files": [old_f.name], "nodeId": node_id("#fileOld")})
    send("DOM.setFileInputFiles", {"files": [new_f.name], "nodeId": node_id("#fileNew")})
    js("document.getElementById('compare').click()")
    deadline = time.time() + 10
    txt = ""
    while time.time() < deadline:   # onCompare is async (FileReader): poll for the report
        txt = js("document.querySelector('#result').textContent") or ""
        if "9007199254740994" in txt: break
        time.sleep(0.25)
    check("file picker: big-int difference seen through the real input path", "9007199254740994" in txt and "Numbers with more than 15 significant digits" in txt)
finally:
    proc.terminate()
print("problems:", "none" if not FAILED else FAILED)
sys.exit(1 if FAILED else 0)
