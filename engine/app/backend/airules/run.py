"""執行 AI 產生的檢查程式。

只在「執行」Worker 中呼叫：Worker 在執行前已停用所有網路功能，且每次執行完就關閉，
所以程式讀不到網頁與登入憑證，也無法把資料送出。每條規則拿到資料表的副本，不會改到其他規則用的資料。

介面：def check(tables: dict[str, pd.DataFrame]) -> pd.DataFrame
回傳的每一列是一筆異常；必要欄位「主要單號」「說明」，可選「相關單號」「金額」「人員」「廠商」「日期」。
主要單號重複的列合併為一筆。其他欄位放在每筆的「其他」（儀表板點單號時顯示）。

圖表（2026-12-13）：def chart(tables, findings) -> dict，findings 是 check 回傳的 DataFrame（合併前、含全部欄位）。
回傳固定格式的圖表規格（見 normalize_chart），不是任意前端程式；前端只依規格畫圖。
"""
import traceback

import numpy as np
import pandas as pd

from . import data

REQUIRED = ("主要單號", "說明")
OPTIONAL = ("相關單號", "金額", "人員", "廠商", "日期")
MAX_ROWS = 20000
CELL_MAX = 500
EXTRA_COLS = 12          # 每筆異常另外保留的欄位數（儀表板細項）
CHART_TYPES = ("bar", "hbar", "line", "pie", "scatter")
MAX_CATS, MAX_SERIES, MAX_POINTS, MAX_IDS = 400, 8, 3000, 300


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


def _txt(v, n=100):
    return _cell(v)[:n]


def _numv(v):
    try:
        f = float(str(v).replace(",", "")) if not isinstance(v, (int, float, np.number)) else float(v)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(f) or np.isinf(f) else round(f, 4)


def _ids(v):
    if v is None:
        return []
    if isinstance(v, (str, int, float)):
        v = [v]
    return [_txt(x, 80) for x in list(v)[:MAX_IDS] if _txt(x, 80)]


def normalize_chart(spec):
    """檢查 AI 圖表程式回傳的規格，轉成前端可直接使用的安全格式；格式不對就丟出說明清楚的錯誤（給 AI 修正）。
    {"類型": "bar|hbar|line|pie|scatter", "標題": str, "說明": str, "x軸": str, "y軸": str,
     bar／hbar／line／pie："類別": [str…], "數列": [{"名稱": str, "數值": [數字…], "單號": [[單號…]…]（可選，與類別等長）}]
     scatter："數列": [{"名稱": str, "點": [{"x": 數字或YYYY/MM/DD, "y": 數字, "單號": str（可選）, "標籤": str（可選）}…]}]}"""
    if not isinstance(spec, dict):
        raise ValueError(f"chart 須回傳 dict（目前回傳 {type(spec).__name__}）")
    kind = str(spec.get("類型", "")).strip()
    if kind not in CHART_TYPES:
        raise ValueError(f"「類型」須為 {'、'.join(CHART_TYPES)} 之一（目前為 {kind or '空白'}）")
    series = spec.get("數列")
    if not isinstance(series, list) or not series:
        raise ValueError("「數列」須為非空的 list")
    out = {"類型": kind, "標題": _txt(spec.get("標題"), 80), "說明": _txt(spec.get("說明"), 300),
           "x軸": _txt(spec.get("x軸"), 40), "y軸": _txt(spec.get("y軸"), 40), "數列": []}
    if kind == "scatter":
        date_x = None
        for s in series[:MAX_SERIES]:
            pts = []
            for p in list((s or {}).get("點") or [])[:MAX_POINTS]:
                if not isinstance(p, dict):
                    continue
                y = _numv(p.get("y"))
                xr = p.get("x")
                x = _numv(xr)
                if x is None and isinstance(xr, (str, pd.Timestamp)):
                    t = pd.to_datetime(str(xr).replace("-", "/"), format="%Y/%m/%d", errors="coerce")
                    if pd.notna(t):
                        x, date_x = t.strftime("%Y/%m/%d"), True
                if x is None or y is None:
                    continue
                pts.append({"x": x, "y": y, "單號": _txt(p.get("單號"), 80), "標籤": _txt(p.get("標籤"), 80)})
            out["數列"].append({"名稱": _txt(s.get("名稱"), 40) or "資料", "點": pts})
        if not any(s["點"] for s in out["數列"]):
            raise ValueError("散布圖沒有任何有效的點（x、y 須為數字，或 x 為 YYYY/MM/DD 日期）")
        out["x日期"] = bool(date_x)
        return out
    cats = spec.get("類別")
    if not isinstance(cats, list) or not cats:
        raise ValueError("「類別」須為非空的 list")
    cats = [_txt(c, 60) for c in cats[:MAX_CATS]]
    out["類別"] = cats
    for s in series[:(1 if kind == "pie" else MAX_SERIES)]:
        vals = list((s or {}).get("數值") or [])
        if len(vals) < len(cats):
            raise ValueError(f"數列「{_txt((s or {}).get('名稱'), 40)}」的「數值」有 {len(vals)} 個，少於類別的 {len(cats)} 個")
        ids = (s or {}).get("單號")
        ids = [_ids(x) for x in list(ids)[:len(cats)]] if isinstance(ids, list) else []
        out["數列"].append({"名稱": _txt(s.get("名稱"), 40) or "數值", "數值": [_numv(v) or 0 for v in vals[:len(cats)]], "單號": ids})
    return out


def _chart(code, findings):
    tables = {k: v.copy() for k, v in data.TABLES.items()}
    ns = {"pd": pd, "np": np, "__name__": "chart"}
    try:
        exec(compile(code, "<規則>", "exec"), ns)  # noqa: S102  已核准且在隔離 Worker 中執行
        fn = ns.get("chart")
        if not callable(fn):
            return None, "圖表程式沒有定義 chart(tables, findings) 函式"
        return normalize_chart(fn(tables, findings.copy())), ""
    except Exception as e:  # noqa: BLE001
        return None, _where(e, code)


def run_rule(code, chart_code=""):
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
    extra = [c for c in out.columns if c not in cols][:EXTRA_COLS]
    # 主要單號重複時合併成一筆（工作底稿以「規則|主要單號」記錄處理狀態，重複會互相覆蓋）：說明以「；」串接，其他欄位取第一個非空白值
    merged, order = {}, []
    for r in out[cols + extra].itertuples(index=False, name=None):
        row = {c: _cell(v) for c, v in zip(cols, r[:len(cols)])}
        if extra:
            row["其他"] = {str(c): _cell(v) for c, v in zip(extra, r[len(cols):]) if _cell(v)}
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
    res = {"筆數": len(rows), "明細": rows[:MAX_ROWS], "截斷": len(rows) > MAX_ROWS, "合併": int(len(out)) - len(rows),
           "欄位": [str(c) for c in out.columns][:40]}
    if chart_code and chart_code.strip():
        res["圖表"], res["圖表錯誤"] = _chart(chart_code, out)
    return res
