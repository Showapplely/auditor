"""讀取任意報表與內控規則文件，整理成送給 AI 的內容。

報表：CSV、Excel 不限種類與欄位；每個檔案（第一個工作表）成為一張資料表，名稱取檔名。
所有欄位一律是字串；欄名以「日」或「日期」結尾的欄位統一為 YYYY/MM/DD（與本機版相同）。
"""
import csv
import io
import re
from pathlib import Path

from ingest.reader import normalize_dates, read_table
from regulation.convert import to_text

REPORT_EXT = {".csv", ".xlsx", ".xlsm", ".xls"}
DOC_EXT = {".pdf", ".docx", ".md", ".txt"}
SAMPLE_VALUES = 5
CELL_PREVIEW = 40

TABLES = {}   # 資料表名稱 → DataFrame
INFO = {}     # 資料表名稱 → 讀取資訊


def _name(filename):
    base = Path(filename).stem.strip() or "報表"
    name, n = base, 2
    while name in TABLES:
        name, n = f"{base}_{n}", n + 1
    return name


def load_reports(files):
    """files：[(檔名, bytes)]。回傳每張資料表的摘要與讀取失敗的檔案。"""
    TABLES.clear()
    INFO.clear()
    errors = []
    for filename, data in files:
        if Path(filename).suffix.lower() not in REPORT_EXT:
            errors.append({"檔名": filename, "錯誤": "不支援的格式（報表限 CSV、Excel）"})
            continue
        try:
            df, info = read_table(data, filename)
            normalize_dates(df)
        except Exception as e:  # noqa: BLE001  單一檔案讀不到不影響其他檔案
            errors.append({"檔名": filename, "錯誤": str(e)})
            continue
        t = _name(filename)
        TABLES[t] = df
        INFO[t] = {"檔名": filename, **info}
    return {"資料表": [summary(t) for t in TABLES], "錯誤": errors}


def summary(t):
    df = TABLES[t]
    cols = []
    for c in df.columns:
        s = df[c].astype(str)
        filled = s[s.str.strip() != ""]
        cols.append({"名稱": str(c), "非空白": int(len(filled)), "不同值": int(filled.nunique()),
                     "範例": [v[:CELL_PREVIEW] for v in filled.drop_duplicates().head(SAMPLE_VALUES)]})
    return {"名稱": t, "檔名": INFO[t]["檔名"], "筆數": int(len(df)), "欄位": cols,
            "標題": INFO[t].get("標題", ""), "略過彙總列": INFO[t].get("略過彙總列", 0)}


def schema_text():
    """所有資料表的欄位說明（每次請 AI 寫程式時都附上）。"""
    out = []
    for t in TABLES:
        s = summary(t)
        out.append(f"## 資料表 tables[{t!r}]（{s['筆數']} 筆；來源檔 {s['檔名']}）")
        for c in s["欄位"]:
            ex = "、".join(c["範例"]) if c["範例"] else "（全部空白）"
            out.append(f"- {c['名稱']}：非空白 {c['非空白']} 筆，不同值 {c['不同值']} 種；例：{ex}")
    return "\n".join(out)


def _csv(df):
    buf = io.StringIO()
    df.to_csv(buf, index=False, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    return buf.getvalue()


def plan_batches(max_chars):
    """把全部資料切成每批不超過 max_chars 字的片段（每批附欄位名稱列）。回傳 [{資料表, 起, 迄, 字數}]。"""
    out = []
    for t, df in TABLES.items():
        head = len(_csv(df.head(0)))
        if df.empty:
            out.append({"資料表": t, "起": 0, "迄": 0, "字數": head})
            continue
        lens = [len(line) + 1 for line in _csv(df).split("\n")[1:-1]]
        if len(lens) != len(df):  # 儲存格內含換行：逐列計算
            lens = [len(_csv(df.iloc[[i]]).split("\n", 1)[1]) for i in range(len(df))]
        start, size = 0, head
        for i, n in enumerate(lens):
            if size + n > max_chars and i > start:
                out.append({"資料表": t, "起": start, "迄": i, "字數": size})
                start, size = i, head
            size += n
        out.append({"資料表": t, "起": start, "迄": len(df), "字數": size})
    return out


def batch_text(table, start, end):
    df = TABLES[table].iloc[start:end]
    return f"資料表 {table!r} 第 {start + 1}–{end} 筆（共 {len(TABLES[table])} 筆）：\n{_csv(df)}"


DOC_WORDS = re.compile(r"控制|作業程序|作業流程|條文|條次|規定|規範|辦法|權責|風險|控制點|稽核")
LONG_CELL = 25        # 平均每格字數超過這個值，視為文字型（規範、控制矩陣）而不是資料
DOC_ROWS_MAX = 2000   # 列數多於此一律當報表


def _looks_like_doc(df):
    """試算表是內控規範（控制矩陣、作業程序表）還是資料報表：看列數、儲存格平均長度與欄名用語。"""
    if df.empty or len(df) > DOC_ROWS_MAX:
        return False, "列數多，判斷為資料"
    vals = [str(v) for v in df.to_numpy().ravel() if str(v).strip()]
    avg = sum(len(v) for v in vals) / len(vals) if vals else 0
    hits = [c for c in df.columns if DOC_WORDS.search(str(c))]
    if avg >= LONG_CELL:
        return True, f"儲存格多為長文字（平均 {avg:.0f} 字）"
    if len(hits) >= 2 and avg >= 12:
        return True, f"欄名像規範（{'、'.join(map(str, hits[:3]))}）"
    return False, f"{len(df)} 筆資料"


def detect(files):
    """files：[(檔名, bytes)]。判斷每個檔案是報表還是內控規範。回傳 [{檔名, 種類: 報表|內控規範|不支援, 理由}]。"""
    out = []
    for filename, data in files:
        ext = Path(filename).suffix.lower()
        if ext in DOC_EXT:
            out.append({"檔名": filename, "種類": "內控規範", "理由": "文件檔"})
        elif ext in REPORT_EXT:
            try:
                df, _ = read_table(data, filename)
            except Exception as e:  # noqa: BLE001
                out.append({"檔名": filename, "種類": "不支援", "理由": f"無法讀取：{e}"})
                continue
            doc, why = _looks_like_doc(df)
            out.append({"檔名": filename, "種類": "內控規範" if doc else "報表", "理由": why})
        else:
            out.append({"檔名": filename, "種類": "不支援", "理由": "不支援的格式"})
    return out


def _sheet_text(data, filename):
    """試算表形式的規範（控制矩陣等）轉成文字：每列一段「欄名：內容」。"""
    df, info = read_table(data, filename)
    lines = [info.get("標題", "")] if info.get("標題") else []
    for i, row in enumerate(df.itertuples(index=False), 1):
        parts = [f"{c}：{v}" for c, v in zip(df.columns, row) if str(v).strip()]
        if parts:
            lines.append(f"[第 {i} 列] " + "；".join(parts))
    return "\n".join(lines)


def docs_text(files):
    """files：[(檔名, bytes)]。回傳 [{檔名, 文字 或 錯誤}]。"""
    out = []
    for filename, data in files:
        if Path(filename).suffix.lower() in REPORT_EXT:
            try:
                text = _sheet_text(data, filename).strip()
            except Exception as e:  # noqa: BLE001
                out.append({"檔名": filename, "錯誤": f"無法讀取：{e}"})
                continue
            out.append({"檔名": filename, "文字": text} if text else {"檔名": filename, "錯誤": "沒有內容"})
            continue
        if Path(filename).suffix.lower() not in DOC_EXT:
            out.append({"檔名": filename, "錯誤": "不支援的格式（內控規則限 PDF、Word、Markdown、純文字）"})
            continue
        try:
            text = to_text(data, filename).strip()
        except Exception as e:  # noqa: BLE001
            out.append({"檔名": filename, "錯誤": f"無法讀取：{e}"})
            continue
        if not text:
            out.append({"檔名": filename, "錯誤": "取不出文字（可能是掃描影像 PDF，請改用有文字層的檔案或 Word）"})
        else:
            out.append({"檔名": filename, "文字": text})
    return out
