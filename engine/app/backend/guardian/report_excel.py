"""Excel 異常報告：摘要、異常明細、各類異常分頁、AI 統計異常、驗證結果。"""
import io
from datetime import datetime

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .meta import RULES

DETAIL_COLS = ["風險分數", "風險等級", "異常代碼", "異常類型", "主要單號", "相關單號", "廠商代號", "廠商名稱", "相關人員",
               "發生日期", "金額", "說明", "內控條次", "建議查核方向", "稽核確認", "稽核備註"]
LEVEL_FILL = {"高": "F8D7D7", "中": "FBE5D6", "低": "FFF4CC"}
HEAD_FILL = PatternFill("solid", fgColor="1C5CAB")
WIDTH = {"說明": 60, "建議查核方向": 45, "相關單號": 30, "內控條次": 22, "主要偏離特徵": 60, "廠商名稱": 20,
         "異常類型": 22}


def summary_table(f):
    g = f.groupby("異常代碼").agg(筆數=("主要單號", "size"), 涉及金額=("金額", "sum")).reset_index()
    g["異常類型"] = g["異常代碼"].map(lambda c: RULES[c]["name"])
    g["風險等級"] = g["異常代碼"].map(lambda c: RULES[c]["level"])
    g["內控條次"] = g["異常代碼"].map(lambda c: RULES[c]["clause"])
    order = {"高": 0, "中": 1, "低": 2}
    g = g.sort_values(["風險等級", "筆數"], key=lambda s: s.map(order) if s.name == "風險等級" else -s)
    return g[["異常代碼", "異常類型", "風險等級", "筆數", "涉及金額", "內控條次"]]


def _style(ws, df, level_col=None):
    for i, c in enumerate(df.columns, 1):
        cell = ws.cell(row=1, column=i)
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), HEAD_FILL
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.column_dimensions[get_column_letter(i)].width = WIDTH.get(c, 14)
        if c in ("金額", "涉及金額"):
            for row in ws.iter_rows(min_row=2, min_col=i, max_col=i):
                row[0].number_format = "#,##0"
        if c in ("發生日期", "採購日期"):
            for row in ws.iter_rows(min_row=2, min_col=i, max_col=i):
                row[0].number_format = "yyyy/mm/dd"
    if level_col and level_col in df.columns:
        j = list(df.columns).index(level_col) + 1
        for row in ws.iter_rows(min_row=2, min_col=j, max_col=j):
            if row[0].value in LEVEL_FILL:
                row[0].fill = PatternFill("solid", fgColor=LEVEL_FILL[row[0].value])
    ws.freeze_panes = "A2"
    if ws.max_row > 1:
        ws.auto_filter.ref = ws.dimensions


def build(res):
    f = res.findings.copy()
    for c in ("稽核確認", "稽核備註"):
        f[c] = ""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        info = pd.DataFrame({"項目": ["報告產出時間", "查核期間", "資料截止日", "採購單張數", "規則異常筆數", "高風險筆數",
                                     "涉及金額合計", "AI 統計異常筆數", "AI 發現規則未涵蓋筆數"],
                             "內容": [datetime.now().strftime("%Y/%m/%d %H:%M"),
                                    f"{res.period[0]:%Y/%m/%d}～{res.period[1]:%Y/%m/%d}" if res.period[0] is not None else "",
                                    f"{res.cutoff:%Y/%m/%d}", res.n_po, len(f), int((f["風險等級"] == "高").sum()),
                                    f"{f['金額'].sum():,.0f}", len(res.ai),
                                    int((res.ai["規則關聯"] == "規則未涵蓋").sum()) if len(res.ai) else 0]})
        info.to_excel(xw, sheet_name="摘要", index=False)
        s = summary_table(f)
        s.to_excel(xw, sheet_name="摘要", index=False, startrow=len(info) + 2)
        f[DETAIL_COLS].to_excel(xw, sheet_name="異常明細", index=False)
        for code in s["異常代碼"]:
            sub = f[f["異常代碼"] == code][DETAIL_COLS]
            sub.to_excel(xw, sheet_name=f"{code} {RULES[code]['name']}"[:31].replace("／", "、"), index=False)
        if len(res.ai):
            res.ai.to_excel(xw, sheet_name="AI統計異常", index=False)
        if res.evaluation is not None:
            res.evaluation.to_excel(xw, sheet_name="驗證結果", index=False)
        if res.skipped:
            pd.DataFrame([{"異常代碼": k, "異常類型": RULES[k]["name"], "原因": v} for k, v in res.skipped.items()]
                         ).to_excel(xw, sheet_name="略過規則", index=False)
        wb = xw.book
        ws = wb["摘要"]
        ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 22, 30
        for c in ("C", "D", "E", "F"):
            ws.column_dimensions[c].width = 16
        for cell in (ws[1][0], ws[1][1], *ws[len(info) + 3]):
            cell.font, cell.fill = Font(bold=True, color="FFFFFF"), HEAD_FILL
        for row in ws.iter_rows(min_row=len(info) + 4, min_col=5, max_col=5):
            row[0].number_format = "#,##0"
        for name in wb.sheetnames[1:]:
            df = {"AI統計異常": res.ai, "驗證結果": res.evaluation}.get(name)
            if df is None:
                df = f[DETAIL_COLS] if name != "略過規則" else pd.DataFrame(columns=["異常代碼", "異常類型", "原因"])
            _style(wb[name], df, "風險等級")
        if "驗證結果" in wb.sheetnames:
            ws = wb["驗證結果"]
            for col in ("H", "I"):
                for row in ws.iter_rows(min_row=2, min_col=ord(col) - 64, max_col=ord(col) - 64):
                    row[0].number_format = "0.0%"
    return buf.getvalue()
