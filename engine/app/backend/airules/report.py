"""雲端版 AI 量身規則的 Word 報告：由網頁主執行緒的分析引擎產生（不在執行 AI 程式的隔離環境中），
內容只來自瀏覽器整理好的結果 JSON。版面沿用 report/word.py。"""
import io

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH

from report.word import _note, _setup, _table

DETAIL_MAX = 300
ORDER = {"高": 0, "中": 1, "低": 2}


def _sorted(rules):
    return sorted(rules or [], key=lambda r: (ORDER.get(r.get("等級"), 9), r.get("編號", "")))


def _cn(n):
    return "一二三四五六七八九十"[n - 1]


def _rules_section(doc, rules):
    if not rules:
        doc.add_paragraph("尚未執行。")
        return
    _table(doc, ["編號", "規則", "等級", "異常筆數", "處理情形"],
           [[r.get("編號"), r.get("名稱"), r.get("等級"), "執行失敗" if r.get("錯誤") else f"{r.get('筆數', 0):,}",
             "；".join(f"{k} {v}" for k, v in (r.get("處理統計") or {}).items())] for r in rules],
           widths=[1, 5, 1, 1.4, 3], level_col=2)
    for r in rules:
        doc.add_heading(f"{r.get('編號')} {r.get('名稱')}（{r.get('等級')}風險）", 2)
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
        doc.add_paragraph(f"異常 {r.get('筆數', len(rows)):,} 筆" + (f"（以下列出前 {DETAIL_MAX} 筆，完整清單見系統匯出）" if len(rows) >= DETAIL_MAX else "") + "。")
        _table(doc, ["主要單號", "說明", "處理狀態", "處理說明"],
               [[x.get("主要單號"), x.get("說明"), x.get("狀態", "待查"), x.get("處理說明", "")] for x in rows[:DETAIL_MAX]],
               widths=[1.6, 5, 1.2, 2.6])


def to_docx(d) -> bytes:
    doc = Document()
    _setup(doc)
    t = doc.add_heading(d.get("標題") or "內部控制稽核報告（AI 量身檢查）", 0)
    t.alignment = WD_ALIGN_PARAGRAPH.CENTER
    status = d.get("狀態", "草稿")
    _note(doc, f"報告狀態：{status}　產生時間：{d.get('產生時間', '')}　產生者：{d.get('產生者', '')}"
               + (f"　報告錨點：{d['錨點']}" if d.get("錨點") else ""))

    # 2026-12-13 統一匯入：依匯入內容分三區——① 內控規範審查、② 規範遵循檢查（核准的規則）、③ 資料異常分析；沒有的區不列
    rs = d.get("規則集")
    rules = _sorted(d.get("規則"))
    ds = d.get("資料規則集")
    drules = _sorted(d.get("資料規則"))
    kr = d.get("規範審查")
    doc.add_heading("一、查核範圍與方法", 1)
    doc.add_paragraph(
        "本次依匯入的資料進行下列檢查：" + "、".join(x for x in [
            kr and "① 審查內控規範本身的設計（AI 審查，主管覆核）",
            rs and "② 依公司內控規範檢查資料是否遵守（AI 撰寫、主管核准的檢查程式）",
            ds and "③ 不依規範、分析資料本身的異常樣態（AI 撰寫的檢查程式，主管覆核）"] if x) + "。"
        "檢查程式與核准、覆核紀錄保存於系統，對全部資料執行，結果可重現。")
    meta = [["資料指紋", d.get("指紋", "—")]]
    if kr:
        meta.append(["① 內控規範審查", f"第 {kr.get('版本', '—')} 版；{kr.get('產生方式', '')}；覆核：{kr.get('覆核') or '尚未覆核'}"])
    if rs:
        meta.append(["② 規則集", f"第 {rs.get('版本', '—')} 版（{len(rules)} 條已執行）；核准：{rs.get('核准者姓名') or rs.get('核准者', '—')} {rs.get('核准時間', '')}；雜湊 {rs.get('雜湊', '—')}"])
    if ds:
        meta.append(["③ 資料異常檢查", f"第 {ds.get('版本', '—')} 版（{len(drules)} 條已執行）；覆核：{ds.get('覆核') or '尚未覆核'}；雜湊 {ds.get('雜湊', '—')}"])
    _table(doc, ["項目", "內容"], meta, widths=[1.4, 5])
    if d.get("報表"):
        doc.add_paragraph()
        _table(doc, ["報表檔", "資料表", "筆數"],
               [[x.get("檔名"), x.get("名稱"), f"{x.get('筆數', 0):,}"] for x in d.get("報表") or []], widths=[3, 3, 1])
    if d.get("規範文件"):
        doc.add_paragraph("內控規範文件：" + "、".join(d["規範文件"]))

    doc.add_heading("二、檢查結果摘要", 1)
    summary = []
    if kr:
        items = kr.get("項目") or []
        summary.append(["① 內控規範問題", f"{len(items)} 項", f"{sum(1 for x in items if x.get('等級') == '高')} 項",
                        "；".join(f"{k} {v}" for k, v in (kr.get("處理統計") or {}).items())])
    for label, rr in (("② 規範遵循", rules if rs else None), ("③ 資料異常", drules if ds else None)):
        if rr is None:
            continue
        summary.append([label, f"{sum(r.get('筆數') or 0 for r in rr):,} 筆（{len(rr)} 條規則）",
                        f"{sum(r.get('筆數') or 0 for r in rr if r.get('等級') == '高'):,} 筆", ""])
    _table(doc, ["區", "發現", "高風險", "處理情形"], summary, widths=[1.6, 2.4, 1.2, 3])

    n = 3
    if kr:
        doc.add_heading(f"{_cn(n)}、內控規範設計問題（①）", 1)
        n += 1
        items = sorted(kr.get("項目") or [], key=lambda x: (ORDER.get(x.get("等級"), 9), x.get("編號", "")))
        if not items:
            doc.add_paragraph("未發現問題。")
        _table(doc, ["編號", "問題", "類型", "等級", "處理狀態"],
               [[x.get("編號"), x.get("標題"), x.get("類型"), x.get("等級"), x.get("狀態", "待查")] for x in items],
               widths=[1, 5, 2, 1, 1.4], level_col=3)
        for x in items:
            doc.add_heading(f"{x.get('編號')} {x.get('標題')}（{x.get('類型')}，{x.get('等級')}風險）", 2)
            doc.add_paragraph(f"問題：{x.get('問題', '')}")
            if x.get("原文"):
                doc.add_paragraph(f"規範原文：{x['原文']}")
            if x.get("建議"):
                doc.add_paragraph(f"改善建議：{x['建議']}")
            doc.add_paragraph(f"處理狀態：{x.get('狀態', '待查')}" + (f"；{x['處理說明']}" if x.get("處理說明") else ""))
    for title, rr, show in (("規範遵循檢查（②）", rules, rs), ("資料異常分析（③）", drules, ds)):
        if not show:
            continue
        doc.add_heading(f"{_cn(n)}、{title}", 1)
        n += 1
        _rules_section(doc, rr)

    if d.get("遮蔽"):
        _note(doc, "本報告已遮蔽人員姓名。")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
