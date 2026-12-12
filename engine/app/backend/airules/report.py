"""雲端版 AI 量身規則的 Word 報告：由網頁主執行緒的分析引擎產生（不在執行 AI 程式的隔離環境中），
內容只來自瀏覽器整理好的結果 JSON。版面沿用 report/word.py。"""
import io

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH

from report.word import _note, _setup, _table

DETAIL_MAX = 300
ORDER = {"高": 0, "中": 1, "低": 2}


def to_docx(d) -> bytes:
    doc = Document()
    _setup(doc)
    t = doc.add_heading(d.get("標題") or "內部控制稽核報告（AI 量身檢查規則）", 0)
    t.alignment = WD_ALIGN_PARAGRAPH.CENTER
    status = d.get("狀態", "草稿")
    _note(doc, f"報告狀態：{status}　產生時間：{d.get('產生時間', '')}　產生者：{d.get('產生者', '')}"
               + (f"　報告錨點：{d['錨點']}" if d.get("錨點") else ""))

    rs = d.get("規則集") or {}
    rules = sorted(d.get("規則") or [], key=lambda r: (ORDER.get(r.get("等級"), 9), r.get("編號", "")))
    doc.add_heading("一、查核範圍與方法", 1)
    doc.add_paragraph(
        "本次檢查規則由 AI 依公司上傳的內控規則與 ERP 報表量身產生，經稽核主管審查核准後，"
        "以核准版本的程式對全部資料執行。規則程式與核准紀錄保存於系統，執行結果可重現。")
    _table(doc, ["項目", "內容"], [
        ["規則集版本", f"第 {rs.get('版本', '—')} 版（共 {len(rules)} 條）"],
        ["規則集雜湊", rs.get("雜湊", "—")],
        ["核准", f"{rs.get('核准者姓名') or rs.get('核准者', '—')}　{rs.get('核准時間', '')}"],
        ["資料指紋", d.get("指紋", "—")],
    ], widths=[1, 3])
    doc.add_paragraph()
    _table(doc, ["報表檔", "資料表", "筆數"],
           [[x.get("檔名"), x.get("名稱"), f"{x.get('筆數', 0):,}"] for x in d.get("報表") or []], widths=[3, 3, 1])

    doc.add_heading("二、檢查結果摘要", 1)
    total = sum(r.get("筆數") or 0 for r in rules)
    high = sum(r.get("筆數") or 0 for r in rules if r.get("等級") == "高")
    doc.add_paragraph(f"共執行 {len(rules)} 條規則，發現異常 {total:,} 筆，其中高風險 {high:,} 筆。")
    _table(doc, ["編號", "規則", "等級", "異常筆數", "處理情形"],
           [[r.get("編號"), r.get("名稱"), r.get("等級"), "執行失敗" if r.get("錯誤") else f"{r.get('筆數', 0):,}",
             "；".join(f"{k} {v}" for k, v in (r.get("處理統計") or {}).items())] for r in rules],
           widths=[1, 5, 1, 1.4, 3], level_col=2)

    doc.add_heading("三、各規則檢查明細", 1)
    for i, r in enumerate(rules, 1):
        doc.add_heading(f"{i}. {r.get('編號')} {r.get('名稱')}（{r.get('等級')}風險）", 2)
        if r.get("依據"):
            doc.add_paragraph(f"依據：{r['依據']}")
        if r.get("說明"):
            doc.add_paragraph(f"判斷方式：{r['說明']}")
        if r.get("錯誤"):
            _note(doc, f"本規則執行失敗：{r['錯誤']}")
            continue
        rows = r.get("明細") or []
        if not rows:
            doc.add_paragraph("未發現異常。")
            continue
        doc.add_paragraph(f"異常 {r.get('筆數', len(rows)):,} 筆" + (f"（以下列出前 {DETAIL_MAX} 筆，完整清單見系統匯出）" if len(rows) > DETAIL_MAX else "") + "。")
        _table(doc, ["主要單號", "說明", "處理狀態", "處理說明"],
               [[x.get("主要單號"), x.get("說明"), x.get("狀態", "待查"), x.get("處理說明", "")] for x in rows[:DETAIL_MAX]],
               widths=[1.6, 5, 1.2, 2.6])

    if d.get("遮蔽"):
        _note(doc, "本報告已遮蔽人員姓名。")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
