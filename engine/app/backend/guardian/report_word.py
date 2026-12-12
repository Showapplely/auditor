"""Word 稽核建議報告：查核概要、異常彙總、主要發現、高風險對象、AI 統計分析、改善建議。"""
import io
from datetime import datetime

import numpy as np
import pandas as pd
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from .meta import RULES
from .report_excel import summary_table

FONT = "微軟正黑體"
NUM = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二", "十三", "十四", "十五", "十六",
       "十七", "十八", "十九", "二十", "二十一", "二十二", "二十三", "二十四"]
# 依偵測到的異常，提出系統面（制度面）改善建議
SYSTEM_FIX = {
    "R05a": "ERP 系統依含稅總額自動指定由哪一級主管核准（核決層級），主管權限不夠時系統不讓他核准。",
    "R10": "採購單修改後，系統依修改後的金額重新判斷該由哪一級主管核准。",
    "R12": "付款單依金額自動指定核准層級，超過 50 萬元一定要送總經理核准。",
    "R05b": "系統不允許開單的人和核准的人是同一個帳號。",
    "R05c": "只有倉管人員的帳號可以做驗收，採購人員的帳號不能驗收。",
    "R06a": "系統自動加總同一廠商、同一品項 7 天內的採購金額，加總後達到上一級門檻，就自動改由更高層主管核准。",
    "R07b": "建立應付帳款時，系統檢查發票號碼是否用過，用過的不能存檔。",
    "R07a": "產生付款單前，系統檢查貨品是否已經驗收；需要先付款的，要走預付款手續。",
    "R07c": "三單比對（採購單、驗收單、發票互相核對）由系統自動做：數量、單價或金額對不上時，應付帳款無法確認。",
    "R08": "廠商改收款帳戶時，申請、電話確認、核准由三個不同的人負責，並設 30 天觀察期，觀察期內付款要再打電話確認。",
    "R11": "退貨確認後，系統自動扣減應付給廠商的金額；沒扣減的列入月底結帳檢查清單。",
    "R14": "系統限制訂金最多 30%；預付款還沒扣抵前，同一張採購單不能再全額付款。",
    "R13": "開支票時，受款人由系統自動帶出廠商的正式全名，並預設「禁止背書轉讓」（只能由受款人本人兌領）。",
    "R15": "零用金系統設定單筆上限 1 萬元，同一人同一天付給同一對象的金額合併計算。",
    "R02a": "新增供應商時，系統自動比對員工的地址、電話、銀行帳號。",
    "R02b": "在供應商資料標記彼此有關係的廠商，有關係的廠商不能同時被找來報價。",
    "R03": "找哪些廠商報價改由系統從合格供應商中隨機抽選，並排除彼此有關係的廠商。",
    "R04": "單價比標準進價高 10% 以上要填寫價格說明，高 20% 以上自動改由更高層主管核准。",
    "R06b": "急件要寫明理由，而且一樣要比價；每季統計急件所占比例。",
    "R06c": "月底最後 2 個營業日提出的請購，如果需要日期在 60 天以後，系統提示退回。",
    "R01a": "請購時系統顯示同一品項已下單、還沒到貨的數量（在途量），前一次還沒到貨時提醒確認。",
    "R01b": "請購時系統帶出目前庫存與安全存量（最少要留的數量），庫存高於安全存量時要填寫理由。",
    "R05d": "採購單一定要引用已核准的請購單，系統不允許沒有來源就開單。",
    "R09": "供應商評分由系統依每季實際表現自動計算，人工不能修改。",
}


def _font(doc):
    st = doc.styles["Normal"]
    st.font.name, st.font.size = FONT, Pt(11)
    st.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
    for name in ("Title", "Heading 1", "Heading 2", "Heading 3"):
        s = doc.styles[name]
        s.font.name = FONT
        s.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
        s.font.color.rgb = RGBColor(0x10, 0x42, 0x81)


WIDE = {"說明": 3.2, "主要偏離特徵": 3.2, "內控條次": 2.4, "異常類型": 2.4, "採購單號": 2.2, "主要單號": 2.2,
        "廠商名稱": 2.2, "涉及金額（元）": 1.6, "涉及金額": 1.6}


def _shade(cell, color):
    tc = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:fill"), color)
    tc.append(shd)


def _table(doc, df):
    t = doc.add_table(rows=1, cols=len(df.columns))
    t.style = "Table Grid"
    t.autofit = False
    w = [WIDE.get(c, 1.2) for c in df.columns]
    widths = [Cm(16 * x / sum(w)) for x in w]
    for i, c in enumerate(df.columns):
        t.rows[0].cells[i].text = str(c)
        _shade(t.rows[0].cells[i], "DCE8F7")
        t.rows[0].cells[i].paragraphs[0].runs[0].font.bold = True
    for row in df.itertuples(index=False):
        cells = t.add_row().cells
        for i, v in enumerate(row):
            if isinstance(v, (int, np.integer)) and not isinstance(v, bool):
                v = f"{v:,}"
            elif isinstance(v, float):
                v = f"{v:,.0f}" if abs(v) >= 1 or v == 0 else f"{v:.1%}"
            elif isinstance(v, pd.Timestamp):
                v = v.strftime("%Y/%m/%d")
            cells[i].text = "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v)
    for r in t.rows:
        for i, c in enumerate(r.cells):
            c.width = widths[i]
            for p in c.paragraphs:
                for run in p.runs:
                    run.font.size = Pt(9.5)
    return t


def build(res):
    f = res.findings
    doc = Document()
    _font(doc)
    t = doc.add_heading("採購及付款循環內部稽核報告", 0)
    t.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p = doc.add_paragraph("AI 智慧內控稽核員 自動產出　｜　" + datetime.now().strftime("%Y/%m/%d"))
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER

    hi = f[f["風險等級"] == "高"]
    doc.add_heading("一、查核概要", 1)
    period = f"{res.period[0]:%Y/%m/%d}～{res.period[1]:%Y/%m/%d}" if res.period[0] is not None else "—"
    ai_new = int((res.ai["規則關聯"] == "規則未涵蓋").sum()) if len(res.ai) else 0
    for line in [
        f"查核期間：{period}（資料截止日 {res.cutoff:%Y/%m/%d}）",
        f"查核範圍：採購單 {res.n_po:,} 張，依《買賣業內部控制規則－採購及付款循環》執行 {24 - len(res.skipped)} 項自動檢核。",
        f"規則偵測：異常 {len(f):,} 筆，其中高風險 {len(hi):,} 筆；異常涉及金額合計 {f['金額'].sum():,.0f} 元。",
        f"AI 統計偵測：Isolation Forest 標示行為異常之採購單 {len(res.ai):,} 張，其中 {ai_new:,} 張未被任何規則涵蓋。",
    ]:
        doc.add_paragraph(line, style="List Bullet")
    if res.skipped:
        doc.add_paragraph("因資料表不足而未執行的檢核：" + "、".join(f"{k} {RULES[k]['name']}" for k in res.skipped))

    doc.add_heading("二、異常彙總", 1)
    s = summary_table(f)
    _table(doc, s.rename(columns={"涉及金額": "涉及金額（元）"}))

    doc.add_heading("三、主要發現與查核建議", 1)
    for i, code in enumerate(s["異常代碼"]):
        m, sub = RULES[code], f[f["異常代碼"] == code]
        doc.add_heading(f"（{NUM[i]}）{code} {m['name']}（{m['level']}風險）", 2)
        amt = sub["金額"].sum()
        doc.add_paragraph(f"違反規定：{m['clause']}。共 {len(sub):,} 筆" + (f"，涉及金額 {amt:,.0f} 元。" if amt else "。"))
        doc.add_paragraph("代表案例：")
        for _, r in sub.head(3).iterrows():
            doc.add_paragraph(f"{r['主要單號']}：{r['說明']}", style="List Bullet")
        doc.add_paragraph(f"查核建議：{m['advice']}")

    doc.add_heading("四、高風險對象", 1)
    for col, title in (("廠商名稱", "廠商"), ("相關人員", "人員")):
        g = (f[f[col] != ""].groupby(col).agg(異常筆數=("主要單號", "size"), 異常種類=("異常代碼", "nunique"),
                                              風險分數合計=("風險分數", "sum"), 涉及金額=("金額", "sum"))
             .sort_values("風險分數合計", ascending=False).head(10).reset_index())
        if len(g):
            doc.add_heading(f"風險最高之{title}（前 10 名）", 3)
            g["風險分數合計"] = g["風險分數合計"].round(0)
            _table(doc, g)
    doc.add_paragraph("同一對象出現多種異常時風險分數較高，建議優先查核。")

    doc.add_heading("五、AI 統計異常分析", 1)
    doc.add_paragraph("系統以每張採購單的行為特徵（單價偏離、金額占核准權限比例、交期與延遲、驗退率、急件、"
                      "未詢價、月底下單、先付後驗、廠商集中度）建立 Isolation Forest 模型，"
                      "找出與多數交易模式差異最大的採購單。模型不需事先定義規則，可發現規則尚未涵蓋的新型態風險。")
    if len(res.ai):
        cnt = res.ai["規則關聯"].value_counts()
        doc.add_paragraph("；".join(f"{k} {v} 張" for k, v in cnt.items()) + "。")
        new = res.ai[res.ai["規則關聯"] == "規則未涵蓋"].head(5)
        if len(new):
            doc.add_paragraph("規則未涵蓋之高分案例（建議人工查核）：")
            _table(doc, new[["採購單號", "異常分數", "主要偏離特徵", "廠商代號", "採購人員", "金額"]])

    doc.add_heading("六、制度面改善建議", 1)
    for code in s["異常代碼"]:
        if code in SYSTEM_FIX:
            doc.add_paragraph(f"{SYSTEM_FIX[code]}（{code}）", style="List Number")

    if res.evaluation is not None:
        doc.add_heading("附錄：偵測準確度驗證", 1)
        ev = res.evaluation
        tot_hit, tot_ans = ev["命中"].sum(), ev["答案筆數"].sum()
        doc.add_paragraph(f"以標註答案驗證：答案 {tot_ans:,} 筆，命中 {tot_hit:,} 筆，整體偵測率 "
                          f"{tot_hit / tot_ans:.1%}；誤報 {ev['誤報'].sum():,} 筆。")
        _table(doc, ev[["異常代碼", "異常類型", "答案筆數", "偵測筆數", "命中", "漏報", "誤報"]])

    doc.add_paragraph()
    note = doc.add_paragraph("本報告由系統依交易資料自動產生。所列預警均應由稽核人員調閱原始憑證確認後，"
                             "始得認定為缺失（買賣業內控規則 十六、2（1））。")
    note.runs[0].font.size = Pt(9)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
