"""純 Python 的 xlsx 讀取器（只讀第一個工作表的儲存格內容）。

瀏覽器版（Pyodide）沒有 python-calamine；openpyxl 又無法開啟部分鼎新匯出檔（樣式表不合規格），
因此直接解析 xlsx 內的 XML：共用字串、儲存格值，以及判斷哪些數字是日期。
輸出格式與 calamine 的 to_python() 相同：每列一個 list，空白為 None，日期為 datetime.date／datetime。
"""
import datetime
import io
import re
import zipfile
import xml.etree.ElementTree as ET

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "rel": "http://schemas.openxmlformats.org/package/2006/relationships"}
DATE_FMT_IDS = set(range(14, 23)) | {45, 46, 47}  # Excel 內建的日期時間格式
EPOCH = datetime.datetime(1899, 12, 30)


def _col_index(ref):
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group():
        n = n * 26 + ord(ch) - 64
    return n - 1


def _text(el):
    return "".join(t.text or "" for t in el.iter(f"{{{NS['m']}}}t"))


class _Zip:
    """部分鼎新匯出檔的壓縮檔內路徑用反斜線（xl\\workbook.xml）。Windows 的 zipfile 會自動轉成斜線，
    Linux 與瀏覽器（Pyodide）不會，因此自行建立「斜線路徑 → 原始項目」對照表。"""

    def __init__(self, data):
        self.z = zipfile.ZipFile(io.BytesIO(data))
        self.names = {i.filename.replace("\\", "/"): i for i in self.z.infolist()}

    def read(self, name):
        return self.z.read(self.names[name])

    def __contains__(self, name):
        return name in self.names


def _date_styles(z):
    """回傳屬於日期格式的 cellXfs 索引集合。"""
    try:
        root = ET.fromstring(z.read("xl/styles.xml"))
    except KeyError:
        return set()
    custom = {int(f.get("numFmtId")): f.get("formatCode", "") for f in root.iterfind("m:numFmts/m:numFmt", NS)}
    out = set()
    for i, xf in enumerate(root.iterfind("m:cellXfs/m:xf", NS)):
        fid = int(xf.get("numFmtId", 0))
        code = re.sub(r'"[^"]*"|\[[^\]]*\]', "", custom.get(fid, ""))  # 去掉字面文字與色彩條件後再判斷
        if fid in DATE_FMT_IDS or (fid in custom and re.search(r"[ymd]", code, re.I)):
            out.add(i)
    return out


def _first_sheet_path(z):
    try:
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rid = wb.find("m:sheets/m:sheet", NS).get(f"{{{NS['r']}}}id")
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        target = next(r.get("Target") for r in rels.iterfind("rel:Relationship", NS) if r.get("Id") == rid)
        target = target.lstrip("/")
        return target if target.startswith("xl/") else "xl/" + target
    except (KeyError, StopIteration, AttributeError):
        # 部分鼎新匯出檔缺少 workbook.xml.rels：改取 worksheets 資料夾中的第一個工作表
        sheets = sorted(n for n in z.names if re.fullmatch(r"xl/worksheets/[^/]+\.xml", n))
        if not sheets:
            raise ValueError("xlsx 檔中找不到工作表")
        return sheets[0]


def read_rows(data: bytes):
    z = _Zip(data)
    shared = []
    if "xl/sharedStrings.xml" in z:
        shared = [_text(si) for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iterfind("m:si", NS)]
    dates = _date_styles(z)
    sheet = ET.fromstring(z.read(_first_sheet_path(z)))
    rows = {}
    for row in sheet.iterfind("m:sheetData/m:row", NS):
        r = int(row.get("r")) - 1
        cells = {}
        for c in row.iterfind("m:c", NS):
            t, v = c.get("t"), c.find("m:v", NS)
            if t == "inlineStr":
                val = _text(c)
            elif v is None or v.text is None:
                continue
            elif t == "s":
                val = shared[int(v.text)]
            elif t in ("str", "e"):
                val = v.text
            elif t == "b":
                val = v.text == "1"
            else:
                num = float(v.text)
                if int(c.get("s", 0)) in dates:
                    d = EPOCH + datetime.timedelta(days=num)
                    val = d.date() if num.is_integer() else d
                else:
                    val = num
            cells[_col_index(c.get("r"))] = val
        rows[r] = cells
    if not rows:
        return []
    width = max((max(c) + 1 for c in rows.values() if c), default=0)
    return [[rows.get(i, {}).get(j) for j in range(width)] for i in range(max(rows) + 1)]
