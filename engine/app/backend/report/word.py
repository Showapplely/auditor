"""把 build_report 的內容輸出成 Word（.docx）。只用表格與文字，不嵌入圖表。"""
import io

from pii import mask

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

FONT = "微軟正黑體"
BRAND = RGBColor(0x0F, 0x4A, 0x63)
LEVEL_FILL = {"高": "FBECEB", "中": "FDF3E1", "低": "E7F5EE"}
HEAD_FILL = "E6F0F5"
SECTION = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二", "十三"]


def _setup(doc):
    for s in doc.sections:
        s.left_margin = s.right_margin = Cm(2)
        s.top_margin = s.bottom_margin = Cm(2)
    st = doc.styles["Normal"]
    st.font.name, st.font.size = FONT, Pt(10.5)
    st.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)
    for name in ("Title", "Heading 1", "Heading 2"):
        s = doc.styles[name]
        s.font.name, s.font.color.rgb = FONT, BRAND
        s.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)


def _shade(cell, color):
    pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:fill"), color)
    pr.append(shd)


def _table(doc, headers, rows, widths=None, level_col=None):
    t = doc.add_table(rows=1, cols=len(headers))
    t.style = "Table Grid"
    widths = widths or [1] * len(headers)
    cm = [Cm(17 * w / sum(widths)) for w in widths]
    for i, h in enumerate(headers):
        c = t.rows[0].cells[i]
        c.text = h
        c.paragraphs[0].runs[0].font.bold = True
        _shade(c, HEAD_FILL)
    for r in rows:
        cells = t.add_row().cells
        for i, v in enumerate(r):
            cells[i].text = "" if v is None else mask(str(v))
            if level_col is not None and i == level_col and v in LEVEL_FILL:
                _shade(cells[i], LEVEL_FILL[v])
    for row in t.rows:
        for i, c in enumerate(row.cells):
            c.width = cm[i]
            for p in c.paragraphs:
                for run in p.runs:
                    run.font.size = Pt(9.5)
    doc.add_paragraph()
    return t


def _money(n):
    return "—" if n is None else f"{n:,.0f}"


def _note(doc, text):
    """章節標題下的白話說明（灰色小字，2026-12-06）。"""
    if not text:
        return
    p = doc.add_paragraph()
    run = p.add_run(text)
    run.font.size, run.font.color.rgb = Pt(9.5), RGBColor(0x55, 0x60, 0x6B)


def to_docx(r, owners=None) -> bytes:
    """owners：{「異常代碼|主要單號」: 負責人}，取自異常處理（本機完整版由伺服器讀工作底稿，網頁版由瀏覽器傳入）。"""
    owners = owners or {}
    by_rule = {}
    for k, v in owners.items():
        if v:
            by_rule.setdefault(k.split("|")[0], [])
            if v not in by_rule[k.split("|")[0]]:
                by_rule[k.split("|")[0]].append(v)
    doc = Document()
    _setup(doc)
    title = doc.add_heading(r["標題"], 0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    d = r["資料"]
    info = [("分析模式", f"模式 {r['模式']}｜{r['模式名稱']}"), ("產生時間", r["產生時間"])]
    if r["模式"] != 1:  # 報告範圍（2026-11-25）：只含已執行的項目
        nos = r.get("報告項目") or []
        info.append(("報告範圍", "全部檢查項目" if r.get("全部項目") else
                     "、".join(f"第 {n} 項" if n else "其他（付款控管）" for n in nos) + "（只含已執行的項目）" if nos
                     else "尚未執行檢查項目，只含法規分析"))
    if d["法規份數"]:
        info.append(("內控法規", f"{d['法規份數']} 份"))
    if d["採購單數"]:
        info.append(("報表資料", f"{d['報表檔數']} 個檔案，採購單 {d['採購單數']:,} 張，期間 {d['資料期間'] or '—'}"))
    ov = r["總評"]
    info.append(("整體風險", f"{ov['等級']}風險（{ov['分數']} 分）"))
    _table(doc, ["項目", "內容"], info, [1, 4])

    n = iter(SECTION)
    note = r.get("章節說明") or {}
    sc = r.get("範圍")
    if sc:
        doc.add_heading(f"{next(n)}、稽核範圍與資料來源", 1)
        _note(doc, note.get("範圍"))
        _table(doc, ["項目", "內容"], [("查核範圍", sc["查核範圍"]), ("查核期間", sc["查核期間"] or "—"),
                                     ("執行項目", "、".join(f"第 {x} 項" if x else "其他" for x in sc["執行項目"]) or "—"),
                                     ("資料指紋（整批資料的識別碼）", sc["資料指紋"] or "—"), ("系統版本", sc["系統版本"]), ("規則集（檢查規則的版本）", sc.get("規則集") or "—"),
                                     ("資訊系統管控範圍（資訊一般控制）", sc.get("資訊一般控制範圍") or "—")], [1.3, 4])
        if sc["報表檔案"]:
            _table(doc, ["報表檔案", "辨識為", "筆數", "檔案指紋 SHA-256（前 16 碼）"],
                   [(f["檔名"], f["作為"], f["筆數"], (f["SHA256"] or "")[:16]) for f in sc["報表檔案"]], [2.6, 1.6, 0.8, 2])
        if sc["法規檔案"]:
            _table(doc, ["法規檔案", "作業", "檔案指紋 SHA-256（前 16 碼）"],
                   [(f["檔名"], f["作業"], (f["SHA256"] or "")[:16]) for f in sc["法規檔案"]], [2.6, 2.4, 2])
    doc.add_heading(f"{next(n)}、執行摘要", 1)
    _note(doc, note.get("摘要"))
    for s in r["摘要"]:
        doc.add_paragraph(s, style="List Bullet")
    if r.get("名詞解釋"):
        doc.add_heading(f"{next(n)}、名詞解釋", 1)
        _note(doc, note.get("名詞"))
        _table(doc, ["名詞", "白話說明"], [(g["名詞"], g["說明"]) for g in r["名詞解釋"]], [1.4, 4])

    if r["法規"]:
        g = r["法規"]
        doc.add_heading(f"{next(n)}、內控法規設計分析", 1)
        _note(doc, note.get("法規"))
        m = g["指標"]
        doc.add_paragraph(f"規定的設計風險 {g['風險']['分數']} 分（{g['風險']['等級']}風險）。應有的管控重點（標準控制點）共 {m['標準控制點']} 個，"
                          f"規定寫到了 {m['涵蓋率'] * 100:.1f}%；完全沒寫到的 {m['缺漏']} 個、只在說明中順帶提到的 {m['僅提及']} 個，"
                          f"寫得不夠明確的條文（模糊條文）{m['模糊條文']} 條。")
        if g["缺漏"]:
            doc.add_heading("規定沒寫到或只順帶提到的管控重點", 2)
            _table(doc, ["狀態", "風險", "作業／控制點", "建議增訂的控制重點"],
                   [(c["狀態"], c["風險等級"], f"{c['作業']}：{c['控制點']}", c["檢核方式"]) for c in g["缺漏"]],
                   [1.1, 0.7, 2.4, 4], level_col=1)
        doc.add_heading("制度要素（一套完整規定應具備的基本內容）", 2)
        _table(doc, ["要素", "狀態", "依據或建議"], [(e["要素"], e["狀態"], e["依據"] or e["建議"]) for e in g["制度要素"]],
               [1.3, 0.8, 5])
        doc.add_heading("規定中的數字門檻 vs. 系統檢查用的門檻", 2)
        _table(doc, ["參數", "法規", "系統", "比對"],
               [(p["說明"], "—" if p["法規值"] is None else f"{p['法規值']} {p['單位']}", f"{p['系統值']} {p['單位']}", p["狀態"])
                for p in g["參數"]], [4, 1.2, 1.2, 1.2])
        if g["模糊條文"]:
            doc.add_heading("模糊條文（寫得不夠明確、容易各自解讀的條文）", 2)
            _table(doc, ["作業", "用語", "條文", "建議"],
                   [(v["作業"], v["用語"], v["條文"], v["建議"]) for v in g["模糊條文"]], [1.5, 0.8, 3.5, 3])

    if r["交叉"]:
        doc.add_heading(f"{next(n)}、法規 × 報表交叉比對", 1)
        _note(doc, note.get("交叉"))
        order = ["設計缺失", "執行缺失", "潛在風險", "控制有效", "無資料"]
        rows = sorted(r["交叉"], key=lambda x: order.index(x["分類"].split("（")[0]))
        _table(doc, ["分類", "異常", "風險", "法規規範", "缺少的控制點", "異常筆數"],
               [(x["分類"].split("（")[0], f"{x['異常代碼']} {x['異常類型']}", x["風險等級"], x["法規狀態"],
                 "；".join(x["缺少的控制點"]) or "—", x["異常筆數"]) for x in rows],
               [1, 2, 0.7, 1, 3.5, 0.9], level_col=2)

    if r["報表"]:
        p = r["報表"]
        doc.add_heading(f"{next(n)}、報表風險分析（AI 檢查項目）", 1)
        _note(doc, note.get("報表"))
        _table(doc, ["項次", "檢查項目", "風險", "分數", "異常筆數", "涉及金額"],
               [(i["項次"] or "其他", i["名稱"], i["等級"], "—" if i["等級"] == "未執行" else i["分數"],
                 "—" if i["等級"] == "未執行" else i["異常筆數"], "—" if i["等級"] == "未執行" else _money(i["涉及金額"])) for i in p["各項"]],
               [0.6, 3, 0.7, 0.7, 0.9, 1.4], level_col=2)
        doc.add_heading("各項重點發現（每個檢查項目列出風險最高的 3 筆）", 2)
        _table(doc, ["檢查項目", "風險", "異常類型", "單號", "說明（系統找到的情況）", "權責單位", "負責人"],
               [(f"{i['項次'] or '其他'}｜{i['名稱']}", f["風險等級"], f["異常類型"], f["主要單號"], f["說明"], f.get("權責單位") or "—",
                 owners.get(f"{f.get('異常代碼', '')}|{f['主要單號']}") or "—")
                for i in p["各項"] for f in i["重點發現"]],
               [1.4, 0.6, 1.1, 1.3, 3.0, 1.1, 0.9], level_col=1)
        doc.add_heading(f"{next(n)}、高風險對象", 1)
        _note(doc, note.get("對象"))
        _table(doc, ["廠商", "異常筆數"], [(v["廠商名稱"], v["筆數"]) for v in p["高風險廠商"]], [3, 1])
        _table(doc, ["人員", "異常筆數"], [(v["人員"], v["筆數"]) for v in p["高風險人員"]]
               or [("沒有涉及人員的異常，或依職位權限（個資保護）不顯示人員姓名", "—")], [3, 1])
        if p.get("流程"):
            doc.add_heading(f"{next(n)}、採購付款流程風險熱點", 1)
            _note(doc, note.get("流程"))
            for line in p.get("流程結論", []):
                doc.add_paragraph(line)
            _table(doc, ["優先", "作業階段", "風險", "分數", "異常筆數", "高風險", "涉及金額", "主要問題"],
                   [(s.get("優先") or "—", s["階段"] + ("" if s["流程"] else "（貫穿全流程）"),
                     "不在本報告範圍" if s["等級"] == "範圍外" else "未執行" if s["等級"] == "未執行" else s["等級"],
                     "—" if s["分數"] is None else s["分數"], s["異常筆數"], s["高風險筆數"], "—（無金額）" if s["分數"] is not None and s["涉及金額"] is None else _money(s["涉及金額"]),
                     "、".join(f"{x['代碼']} {x['名稱']} {x['筆數']} 筆" for x in s["主要問題"]) or "—")
                    for s in sorted(p["流程"], key=lambda s: s.get("優先") or 99)],
                   [0.5, 1.2, 0.6, 0.6, 0.8, 0.7, 1.2, 3.2], level_col=2)

    doc.add_heading(f"{next(n)}、優先改善建議", 1)
    _note(doc, (note.get("建議") or "") + "「受查單位回應」留空，由被稽核的部門填寫後回覆。")
    for i, x in enumerate(r["建議"], 1):
        doc.add_heading(f"建議 {i}（{x['優先']}風險）{x['類別']}：{x['對象']}", 3)
        rows = [("現況（發現了什麼）", x.get("現況") or x["依據"]), ("準則（依據的規定條次）", x.get("準則") or "—"),
                ("原因（可能為什麼發生）", x.get("原因") or "—"), ("影響（不改的後果）", x.get("影響") or "—"), ("建議（該怎麼做）", x["建議"])]
        if x["系統面"]:
            rows.append(("系統面改善（系統可以怎麼改）", x["系統面"]))
        rows.append(("權責單位", x.get("權責單位") or "—"))
        rows.append(("負責人", "、".join(by_rule.get(x.get("異常代碼") or "", [])) or "—"))
        rows.append(("受查單位回應", ""))
        _table(doc, ["要素", "內容"], rows, [1.4, 5])

    if r.get("設定"):
        doc.add_heading(f"{next(n)}、本次採用的稽核設定", 1)
        _note(doc, note.get("設定") or "以下門檻由稽核人員調整過，和系統預設值不同；其餘門檻採用系統預設。")
        _table(doc, ["設定項目", "本次採用", "系統預設"], [(x["項目"], x["本次"], x["預設"]) for x in r["設定"]], [2.5, 4, 3])

    doc.add_heading(f"{next(n)}、方法與限制", 1)
    _note(doc, note.get("限制"))
    for s in r["限制"]:
        doc.add_paragraph(s, style="List Bullet")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
