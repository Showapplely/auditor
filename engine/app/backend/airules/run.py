"""執行 AI 產生的檢查程式。

只在「執行」Worker 中呼叫：Worker 在執行前已停用所有網路功能，且每次執行完就關閉，
所以程式讀不到網頁與登入憑證，也無法把資料送出。每條規則拿到資料表的副本，不會改到其他規則用的資料。

介面：def check(tables: dict[str, pd.DataFrame]) -> pd.DataFrame
回傳的每一列是一筆異常；必要欄位「主要單號」「說明」，可選「相關單號」「金額」「人員」「廠商」「日期」。
主要單號重複的列合併為一筆。
"""
import traceback

import numpy as np
import pandas as pd

from . import data

REQUIRED = ("主要單號", "說明")
OPTIONAL = ("相關單號", "金額", "人員", "廠商", "日期")
MAX_ROWS = 20000
CELL_MAX = 500


def _cell(v):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return ""
    if isinstance(v, (pd.Timestamp,)):
        return v.strftime("%Y/%m/%d")
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)[:CELL_MAX]


def _where(exc, code):
    """只留 AI 程式本身的錯誤位置與訊息（給 AI 修正、給主管看），不含系統內部路徑。"""
    lines = code.split("\n")
    no = getattr(exc, "lineno", None) if isinstance(exc, SyntaxError) else None
    if no is None:
        frames = [f for f in traceback.extract_tb(exc.__traceback__) if f.filename == "<規則>"]
        no = frames[-1].lineno if frames else None
    at = f"第 {no} 行：{lines[no - 1].strip()}\n" if no and 0 < no <= len(lines) else ""
    return f"{at}{type(exc).__name__}: {exc}"


def run_rule(code):
    tables = {k: v.copy() for k, v in data.TABLES.items()}
    ns = {"pd": pd, "np": np, "__name__": "rule"}
    try:
        exec(compile(code, "<規則>", "exec"), ns)  # noqa: S102  已核准且在隔離 Worker 中執行
        fn = ns.get("check")
        if not callable(fn):
            return {"錯誤": "程式沒有定義 check(tables) 函式"}
        out = fn(tables)
    except Exception as e:  # noqa: BLE001
        return {"錯誤": _where(e, code)}
    if out is None:
        out = pd.DataFrame(columns=list(REQUIRED))
    if isinstance(out, list):
        out = pd.DataFrame(out)
    if not isinstance(out, pd.DataFrame):
        return {"錯誤": f"check 須回傳 DataFrame（目前回傳 {type(out).__name__}）"}
    miss = [c for c in REQUIRED if c not in out.columns]
    if miss:
        return {"錯誤": f"回傳的 DataFrame 缺少必要欄位：{'、'.join(miss)}（目前欄位：{'、'.join(map(str, out.columns)) or '無'}）"}
    out = out.reset_index(drop=True)
    cols = list(REQUIRED) + [c for c in OPTIONAL if c in out.columns]
    # 主要單號重複時合併成一筆（工作底稿以「規則|主要單號」記錄處理狀態，重複會互相覆蓋）：說明以「；」串接，其他欄位取第一個非空白值
    merged, order = {}, []
    for r in out[cols].itertuples(index=False, name=None):
        row = {c: _cell(v) for c, v in zip(cols, r)}
        key = row["主要單號"]
        if key not in merged:
            merged[key] = row
            order.append(key)
            continue
        m = merged[key]
        if row["說明"] and row["說明"] not in m["說明"].split("；"):
            m["說明"] = (m["說明"] + "；" + row["說明"])[:CELL_MAX * 4]
        for c in cols[2:]:
            if not m.get(c) and row.get(c):
                m[c] = row[c]
    rows = [merged[k] for k in order]
    return {"筆數": len(rows), "明細": rows[:MAX_ROWS], "截斷": len(rows) > MAX_ROWS, "合併": int(len(out)) - len(rows)}
