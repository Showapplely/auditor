"""讀取鼎新報表（CSV／xlsx／xls）並整理成乾淨的表格。

鼎新匯出檔的特性：
- 「建立作業」類前兩列是標題，第 3 列才是欄位名稱；「明細表」類第 1 列即欄位名稱。
- 欄位名稱常夾空白對齊，例如「品    號」「簡   稱」。
- 報表中夾有小計、合計、期初餘額等彙總列。
- 部分 xlsx 的樣式表不合規格，openpyxl 無法開啟，因此改用 calamine 只讀儲存格內容。
"""
import csv
import datetime
import io
import re
from pathlib import Path

import pandas as pd

try:
    from python_calamine import CalamineWorkbook
except ImportError:  # 瀏覽器版（Pyodide）沒有 calamine，改用純 Python 讀取器
    CalamineWorkbook = None
    from .xlsx_lite import read_rows as _xlsx_lite_rows

HEADER_SCAN_ROWS = 10
SUMMARY = re.compile(r"^\s*(小計|合計|總計|期初|本期|共\d+(筆|品號))|^\S+\s+期初\s|^(已交|未交)$")


def clean_col(name):
    return re.sub(r"\s+", "", str(name))


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, (datetime.date, datetime.datetime)):
        return v.strftime("%Y/%m/%d")  # 與鼎新 CSV 及規則引擎一致
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _rows_from_csv(data: bytes):
    for enc in ("utf-8-sig", "cp950", "big5hkscs"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ValueError("無法辨識 CSV 編碼（支援 UTF-8 與 Big5）")
    return [[c.strip() for c in r] for r in csv.reader(io.StringIO(text))]


def _rows_from_xls_lite(data: bytes):
    """瀏覽器版讀舊版 Excel（.xls，BIFF 格式）：Pyodide 內建 xlrd（純 Python）。
    日期儲存格依活頁簿的日期系統轉成 datetime，空白格為 None，與 calamine 的讀法一致。"""
    import xlrd
    book = xlrd.open_workbook(file_contents=data)
    sh = book.sheet_by_index(0)
    rows = []
    for r in range(sh.nrows):
        row = []
        for c in range(sh.ncols):
            cell = sh.cell(r, c)
            if cell.ctype == xlrd.XL_CELL_DATE:
                v = xlrd.xldate_as_datetime(cell.value, book.datemode)
            elif cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                v = None
            elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                v = bool(cell.value)
            else:
                v = cell.value
            row.append(_cell(v))
        rows.append(row)
    return rows


def _rows_from_xlsx(data: bytes, ext: str = ".xlsx"):
    if CalamineWorkbook is None:
        if ext == ".xls":
            return _rows_from_xls_lite(data)
        return [[_cell(v) for v in r] for r in _xlsx_lite_rows(data)]
    wb = CalamineWorkbook.from_filelike(io.BytesIO(data))
    return [[_cell(v) for v in r] for r in wb.get_sheet_by_index(0).to_python()]


def _header_index(rows):
    """前幾列中非空白儲存格最多的一列視為欄位名稱列（同數取最前面）。"""
    head = rows[:HEADER_SCAN_ROWS]
    counts = [sum(bool(c) for c in r) for r in head]
    return counts.index(max(counts)) if counts else 0


def _unique(cols):
    seen, out = {}, []
    for c in cols:
        n = seen.get(c, 0)
        seen[c] = n + 1
        out.append(c if n == 0 else f"{c}_{n + 1}")
    return out


def read_table(data: bytes, filename: str):
    """回傳 (DataFrame, 資訊 dict)。所有欄位以字串讀入，數值轉換由各檢測自行處理。"""
    ext = Path(filename).suffix.lower()
    if ext == ".csv":
        rows = _rows_from_csv(data)
    elif ext in (".xlsx", ".xlsm", ".xls"):
        rows = _rows_from_xlsx(data, ext)
    else:
        raise ValueError(f"不支援的檔案格式：{ext}")
    rows = [r for r in rows if any(r)]
    if not rows:
        raise ValueError("檔案沒有資料")
    hi = _header_index(rows)
    title = " ".join(c for r in rows[:hi] for c in r if c)
    width = max(i + 1 for i, c in enumerate(rows[hi]) if c)
    cols = _unique([clean_col(c) or f"欄{i + 1}" for i, c in enumerate(rows[hi][:width])])
    body, dropped = [], 0
    for r in rows[hi + 1:]:
        r = (r + [""] * width)[:width]
        if any(SUMMARY.match(c) for c in r if c):
            dropped += 1
            continue
        body.append(r)
    df = pd.DataFrame(body, columns=cols)
    return df, {"標題": title, "欄位列": hi + 1, "資料筆數": len(df), "略過彙總列": dropped}


def read_path(path):
    path = Path(path)
    return read_table(path.read_bytes(), path.name)


# ---------- 日期欄統一格式（2026-12-07 第五輪） ----------
# 規則引擎與完整性核對都以「2025/08/07」比對日期；使用者自行整理的 CSV 常見 2025-08-07、20250807、
# 民國 114/08/07、2025/8/7、後面帶時間等寫法，原本會讓全部檢查項目出錯。這裡統一轉成 YYYY/MM/DD；
# 無法辨識或不存在的日期（如 2025/13/45、2025/02/29）清為空白：資料完整性核對仍列為「日期空白或格式不符」，
# 規則對空白日期本來就略過，不會讓整批檢查中斷。
DATE_COL = re.compile(r"日(期)?$")
_SEP = re.compile(r"(\d{2,4})[/\-.](\d{1,2})[/\-.](\d{1,2})")
_CJK = re.compile(r"(?:民國)?\s*(\d{2,4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?")


def norm_date(v):
    """把常見日期寫法轉成 YYYY/MM/DD；無法辨識回傳 None。"""
    s = str(v).strip()
    s = re.split(r"[ T]", s, maxsplit=1)[0] if not _CJK.match(s) else s
    m = _SEP.fullmatch(s) or _CJK.fullmatch(s)
    if m:
        y, mo, d = (int(x) for x in m.groups())
    elif re.fullmatch(r"\d{8}", s):
        y, mo, d = int(s[:4]), int(s[4:6]), int(s[6:])
    elif re.fullmatch(r"\d{7}", s):  # 民國 1140807
        y, mo, d = int(s[:3]), int(s[3:5]), int(s[5:])
    else:
        return None
    if y < 1000:  # 民國年
        y += 1911
    try:
        return datetime.date(y, mo, d).strftime("%Y/%m/%d")
    except ValueError:
        return None


def normalize_dates(df):
    """欄名以「日」或「日期」結尾的欄位統一日期格式；回傳轉換過的欄位數。"""
    n = 0
    for col in df.columns:
        if not DATE_COL.search(str(col)):
            continue
        s = df[col].astype(str)
        todo = s[s.str.strip() != ""]
        if todo.empty:
            continue
        fixed = todo.map(norm_date)
        changed = fixed.fillna("") != todo
        if changed.any():
            df.loc[changed[changed].index, col] = fixed[changed].fillna("")
            n += 1
    return n
