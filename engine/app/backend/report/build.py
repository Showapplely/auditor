"""組裝建議報告的內容（網頁預覽與 Word 共用）。

章節依模式取捨：
    模式 1：執行摘要、法規設計分析、改善建議、方法與限制
    模式 2：執行摘要、報表風險分析、高風險對象、改善建議、方法與限制
    模式 3：以上全部，另加法規 × 報表交叉比對
摘要句與改善建議皆由分析結果以固定句型產生，不是語言模型撰寫。
"""
from datetime import datetime

import pandas as pd

from dashboard import ITEM_BY_NO, PARTS, aggregate, item_weight
from guardian.meta import RULES
from guardian.report_word import SYSTEM_FIX
from items import ITEMS
from settings import DEFAULTS
from version import VERSION, ruleset_text

FIX = {**SYSTEM_FIX,
       "R16": "建立合約資料時登錄到期日與金額上限，到期前或累計下單達上限 90% 時系統提醒，合約到期後就不能再用它下單。",
       "R17": "供應商資料加上 ESG（環保、勞工、社會責任）風險等級，向高風險供應商下新單要經採購經理核准，並註明改善進度。"}


def _w(n):
    """金額以萬元表示（1 萬元以上）或元表示。"""
    return f"{n / 1e4:g} 萬元" if n >= 1e4 else f"{n:,.0f} 元"


def system_fix(cfg):
    """系統面改善建議；含門檻者依本次稽核設定產生。"""
    c = cfg
    return {**FIX,
            "R04": f"單價比標準進價高 {c['單價說明門檻']:g}% 以上要填寫價格說明，高 {c['單價經理門檻']:g}% 以上自動改由更高層主管核准。",
            "R06a": f"系統自動加總同一廠商、同一品項 {c['拆單天數']:g} 天內的採購金額，加總後達到上一級門檻，就自動改由更高層主管核准。",
            "R06c": f"月底最後 {c['月底營業日']:g} 個營業日提出的請購，如果需要日期在 {c['月底需求間隔']:g} 天以後，系統提示退回。",
            "R12": f"付款單依金額自動指定核准層級，超過 {_w(c['付款總經理門檻'])}一定要送總經理核准。",
            "R14": f"系統限制訂金最多 {c['預付比率上限']:g}%；預付款還沒扣抵前，同一張採購單不能再全額付款。",
            "R15": f"零用金系統設定單筆上限 {_w(c['零用金上限'])}，同一人同一天付給同一對象的金額合併計算。"}


# 白話化（2026-12-06）：給沒學過會計、稽核的讀者。章節說明放在各章標題下；名詞解釋為獨立一章（網頁與 Word 共用）。
SECTION_NOTE = {
    "範圍": "這次查了哪些資料、哪一段期間。SHA-256 是檔案的「指紋」：檔案只要被改過一個字，指紋就會不同，可用來證明分析的資料沒有被換掉。",
    "摘要": "整份報告的重點，看這一段就能掌握結論。",
    "名詞": "報告中用到的專業用語，以白話說明。",
    "法規": "檢查公司自己訂的作業規定（內控法規），有沒有寫到採購付款流程應該有的管控重點（標準控制點）。",
    "交叉": "把「規定有沒有寫」和「實際有沒有出問題」放在一起看：規定沒寫、實際也出了問題，叫「設計缺失」，要補規定；"
            "規定有寫、卻還是出問題，叫「執行缺失」，代表沒有照規定做。",
    "報表": "系統逐項檢查交易資料的結果。風險分數 0～100 分：70 分以上為高風險、40 分以上未滿 70 分為中風險、未滿 40 分為低風險。"
            "「異常」是可能有問題、需要人工確認的交易，不等於一定有錯。",
    "對象": "最常出現在異常中的廠商與員工。出現次數多不代表一定有錯，但值得優先了解。",
    "流程": "把問題依採購付款的步驟分組（請購 → 比價 → 核准 → 驗收付款；另有「供應商」「稽核治理」兩類，貫穿整個流程），看哪一個步驟最該先改善。",
    "建議": "每則建議用稽核報告的「五要素」說明：現況（發現了什麼）、準則（依據公司哪一條規定）、原因（可能為什麼會發生）、"
            "影響（不改會有什麼後果）、建議（該怎麼做）。原因是常見的成因，查核時還要再確認。",
    "設定": "以下門檻由稽核人員調整過，和系統預設值不同；其餘門檻採用系統預設。",
    "限制": "這份報告怎麼產生、有哪些限制；解讀結果時請一併參考。",
}
GLOSSARY = [
    ("內部控制（內控）", "公司為了防止出錯與舞弊所訂的規定和做法，例如付款前要主管核准。"),
    ("稽核", "由獨立的人員檢查大家有沒有照規定做，以及規定本身夠不夠好。"),
    ("異常", "系統依檢查規則找出「可能有問題」的交易，需要稽核人員調閱單據確認，不等於一定有錯。"),
    ("風險分數／風險等級", "0～100 分，分數越高越需要注意：70 分以上為高風險、40 分以上未滿 70 分為中風險、未滿 40 分為低風險。"),
    ("請購／採購／驗收", "請購＝使用單位提出要買什麼；採購＝採購人員找廠商下單；驗收＝貨到時點收數量和品質。"),
    ("詢價／比價／議價", "向多家廠商要報價、比較價格、再談價格，確保買得合理。"),
    ("核決權限（核決層級）", "每位主管可以核准的金額上限；金額越大，要越高層的主管核准。超過上限還自己核准，就是「越權核准」。"),
    ("職能分工", "同一筆交易的關鍵步驟（下單、核准、點收、付款）由不同的人負責，互相牽制，避免一個人包辦而舞弊。"),
    ("拆單", "把一筆大採購拆成幾張小單，讓每張金額都低於需要高層主管核准的門檻。"),
    ("關係廠商／圍標（陪標）", "關係廠商＝負責人、電話、地址等相同，彼此有關係的廠商；圍標＝這些廠商串通報價，假裝在競爭。"),
    ("標準進價", "公司內部設定某個品項「正常」的進貨價格，用來判斷是不是買貴了。"),
    ("安全存量／在途量", "安全存量＝倉庫最少要留的數量；在途量＝已經下單、但還沒到貨的數量。"),
    ("應付憑單／應付帳款", "記錄公司欠廠商多少錢、準備付款的單據與帳目；「立帳」就是記上這筆欠款。"),
    ("三單比對", "核對採購單、驗收單、發票三份文件的數量與金額是否一致，一致才付款。"),
    ("預付款／沖抵（沖減）", "預付款＝貨還沒到就先付的錢（例如訂金）；沖抵＝之後從應付金額中扣掉已付或退貨的部分。"),
    ("重大性門檻", "金額太小、影響不大的異常，先不列為報告重點的門檻。"),
    ("內控條次（準則）", "公司內控規定中對應的條文編號，例如「五、採購單開立 2（2）」，代表這件事違反了哪一條規定。"),
    ("稽核發現五要素", "稽核報告描述問題的標準格式：現況、準則、原因、影響、建議。"),
    ("受查單位", "被稽核的部門。報告中的「受查單位回應」由他們填寫。"),
    ("ERP", "企業資源規劃系統，公司用來處理請購、採購、庫存、付款的電腦系統。"),
    ("資訊一般控制（ITGC）", "對電腦系統本身的管控，例如帳號權限、離職員工的帳號是否停用。"),
    ("ESG", "環境（Environment）、社會（Social）、公司治理（Governance），用來評估企業在環保與社會責任方面的表現。"),
    ("誤報／漏報", "誤報＝系統標出、但其實沒有問題；漏報＝真的有問題、但系統沒有抓到。"),
    ("設計缺失／執行缺失", "設計缺失＝規定本身沒寫或寫得不完整；執行缺失＝規定有寫，但實際沒有照做。"),
]


LEVEL_RANK = {"高": 0, "中": 1, "低": 2}
TOP_FINDINGS = 3


def _money(n):
    if n is None:
        return "—"
    return f"{n / 1e4:,.1f} 萬元" if abs(n) >= 1e4 else f"{n:,.0f} 元"


def _period(tables):
    po = tables.get("採購單")
    if po is None or po.empty:
        return None
    d = pd.to_datetime(po["採購日期"], format="%Y/%m/%d", errors="coerce").dropna()
    return f"{d.min():%Y/%m/%d}～{d.max():%Y/%m/%d}" if len(d) else None


def _level(score):
    return "高" if score >= 70 else "中" if score >= 40 else "低"


# 採購付款流程的作業階段（與 frontend/js/ui.js 的 ITEM_STAGE 相同）：前四個依交易先後，後兩個貫穿全流程
FLOW = ["請購", "詢比議價", "採購核准", "驗收付款"]
SUPPORT = ["供應商", "稽核治理"]
ITEM_STAGE = {1: "請購", 2: "供應商", 3: "詢比議價", 4: "詢比議價", 5: "供應商", 6: "採購核准", 7: "採購核准",
              8: "驗收付款", 9: "供應商", 10: "供應商", 11: "稽核治理", 12: "稽核治理", 13: "稽核治理", 0: "驗收付款"}


def _flow(items, allowed=None):
    """各作業階段的風險（2026-12-05）：階段分數＝階段內已執行項目分數的加權平均（權重與整體風險相同）。
    優先順序依階段分數由高到低，同分再比高風險異常筆數、涉及金額。各項目的規則互不重疊，筆數與金額可直接相加。
    allowed：本報告可含的項次（職位可檢視者）；階段內沒有任何可檢視的項目時標為「範圍外」，與「未執行」區分。"""
    out = []
    for st in FLOW + SUPPORT:
        its = [i for i in items if ITEM_STAGE.get(i["項次"]) == st and i["等級"] != "未執行"]
        tw = sum(i["權重"] for i in its)
        score = round(sum(i["權重"] * i["分數"] for i in its) / tw, 1) if tw else None
        rules = sorted(((LEVEL_RANK[x["風險等級"]], -x["筆數"], x["代碼"], x["筆數"], i["項次"]) for i in its for x in i["規則"]))
        outside = score is None and allowed is not None and not any(ITEM_STAGE.get(n) == st for n in allowed)
        out.append({"階段": st, "流程": st in FLOW, "分數": score,
                    "等級": _level(score) if score is not None else "範圍外" if outside else "未執行",
                    "項目": [i["項次"] for i in its], "異常筆數": sum(i["異常筆數"] for i in its),
                    "高風險筆數": sum(x[3] == "高" for i in its for x in i["計分明細"]),
                    # 階段內項目都沒有金額（如帳號權限類）時為 None，顯示「—（無金額）」而非 0 元
                    "涉及金額": sum(i["涉及金額"] or 0 for i in its) if any(i["有金額"] for i in its) or not sum(i["異常筆數"] for i in its) else None,
                    "主要問題": [{"代碼": k, "名稱": RULES[k]["name"], "筆數": n, "風險等級": "高中低"[lr], "項次": no,
                              "建議": RULES[k]["advice"], "白話": RULES[k]["plain"]} for lr, _, k, n, no in rules[:3]]})
    ranked = sorted((s for s in out if s["分數"] is not None and s["異常筆數"]),
                    key=lambda s: (-s["分數"], -s["高風險筆數"], -(s["涉及金額"] or 0)))
    for i, s in enumerate(ranked, 1):
        s["優先"] = i
    return out


def _flow_text(flow):
    """流程風險熱點的結論句（網頁與 Word 共用）。"""
    ranked = sorted((s for s in flow if s.get("優先")), key=lambda s: s["優先"])
    if not ranked:
        return ["這次執行的檢查都沒有找到異常，各作業步驟目前不需要優先改善。"]
    top = ranked[0]
    rules = "、".join(f"{x['代碼']} {x['名稱']}（{x['筆數']} 筆）" for x in top["主要問題"])
    out = [f"最建議先改善「{top['階段']}」{'這個步驟' if top['流程'] else '（整個流程都會用到的管控）'}：風險分數 {top['分數']} 分（{top['等級']}風險）。"
           f"這裡有 {top['異常筆數']:,} 筆異常，其中 {top['高風險筆數']:,} 筆是高風險，"
           f"{'涉及金額 ' + _money(top['涉及金額']) if top['涉及金額'] is not None else '這類問題不涉及金額（例如帳號權限）'}。"
           + (f"最主要的問題是 {rules}。" if rules else "")]
    if top["主要問題"]:
        x = top["主要問題"][0]
        out.append(f"「{x['名稱']}」的意思是：{x['白話']}第一步可以這樣做：{x['建議']}")
    if len(ranked) > 1:
        out.append("接下來依風險高低是：" + "、".join(f"{s['階段']}（{s['分數']} 分）" for s in ranked[1:]) + "。")
    out.append("怎麼排的：每個步驟的分數，是該步驟各檢查項目風險分數的加權平均（重要的項目佔比較重，算法和整體風險分數相同）；"
               "分數相同時，高風險異常較多、金額較大的排前面。「供應商」「稽核治理」不是某一個交易步驟，而是整個流程都會用到的管控。")
    return out


def _report_part(session, nos, allowed=None):
    """nos：報告涵蓋的項次。全部項目都在範圍內且執行過第 12 項時，沿用第 12 項的結果（含非規則探勘）；
    否則只彙整 nos 中已執行的項目（2026-11-25：報告不再自動執行全部項目）。"""
    res = session.results
    agent = res[12] if 12 in res and set(PARTS) <= set(nos) else aggregate(session, nos)
    if agent is None:
        return None
    parts = sorted(agent["各項"], key=lambda p: (p["項次"] == 0, p["項次"]))
    items = []
    for p in parts:
        r = res.get(p["項次"], {})
        items.append({"項次": p["項次"], "名稱": p["名稱"], "狀態": p["狀態"], "分數": p["分數"], "等級": p["等級"],
                      "異常筆數": p["異常筆數"], "涉及金額": p["涉及金額"],
                      "重點發現": [{**{k: x[k] for k in ("異常代碼", "異常類型", "主要單號", "廠商名稱", "相關人員", "金額", "說明", "風險等級", "風險分數")},
                                "內控條次": RULES.get(x["異常代碼"], {}).get("clause", ""), "權責單位": RULES.get(x["異常代碼"], {}).get("unit", "")}
                               for x in [x for x in r.get("明細", []) if not x.get("未達重大性")][:TOP_FINDINGS]],
                      "規則": [{"代碼": x["代碼"], "名稱": x["名稱"], "筆數": x["筆數"], "風險等級": x.get("風險等級") or RULES[x["代碼"]]["level"]}
                             for x in r.get("規則", []) if x["筆數"]],
                      "略過": r.get("略過", {}),
                      # 權重敏感度與排除誤報後參考分數（報告頁在瀏覽器重算）所需：項目權重與計分異常的單筆分數
                      "權重": item_weight(ITEM_BY_NO[p["項次"]]["codes"]) if p["項次"] in ITEM_BY_NO else 1,
                      # 第 4 欄：單筆風險等級（定稿條件「高風險異常須有結論」用，2026-11-26 第十二輪）
                      "計分明細": [[x["異常代碼"], x["主要單號"], x["風險分數"], x["風險等級"]] for x in r.get("明細", []) if not x.get("未達重大性")],
                      "計分總數": p["異常筆數"],
                      "有金額": any(x.get("金額") is not None for x in r.get("明細", []))})
    ev = agent.get("驗證") or []
    verify = None
    if ev:
        hit, ans, fp = (sum(x[k] or 0 for x in ev) for k in ("命中", "答案筆數", "誤報"))
        verify = {"命中": hit, "答案筆數": ans, "誤報": fp, "偵測率": hit / ans if ans else None}
    # 報告圖表用（2026-11-20）：每月趨勢與各風險等級的異常筆數
    dist = agent.get("等級分布") or {"高": 0, "中": 0, "低": 0}
    return {"風險": agent["風險"], "指標": agent["指標"], "各項": items, "流程": (flow := _flow(items, allowed)), "流程結論": _flow_text(flow), "高風險廠商": agent["高風險廠商"][:8],
            "趨勢": agent.get("趨勢", []), "等級分布": dist,
            "高風險人員": agent["高風險人員"][:8], "驗證": verify,
            "第11項": {"目前總成本": res[11]["模擬"]["目前"]["總成本"]} if 11 in res and res[11].get("模擬") else None}


def _five(code, situation):
    """稽核發現五要素：現況、準則、原因、影響（建議另列）。"""
    m = RULES.get(code, {})
    return {"現況": situation, "準則": m.get("clause", ""), "原因": m.get("cause", ""), "影響": m.get("effect", ""),
            "受查單位回應": "", "異常代碼": code, "權責單位": m.get("unit", "")}


def _recommendations(rep, reg, cross, cfg=None):
    fix = system_fix(cfg or DEFAULTS)
    recs = []
    if cross is not None:  # 模式 3：交叉比對只列報告範圍內項目的規則；範圍內沒有設計缺失時不改列全部缺漏控制點
        for x in cross:
            if x["分類"].startswith("設計缺失"):
                recs.append({"優先": "高", "類別": "增訂法規", "對象": f"{x['異常代碼']} {x['異常類型']}",
                             "建議": "增訂控制點：" + "；".join(x["缺少的控制點"]) if x["缺少的控制點"] else "增訂相關控制點",
                             "系統面": fix.get(x["異常代碼"], ""), "依據": f"實際資料已發生 {x['異常筆數']} 筆，規定{x['法規狀態']}",
                             **_five(x["異常代碼"], f"實際資料已經發生 {x['異常筆數']} 筆，公司的內控規定對這件事{x['法規狀態']}")})
                recs[-1]["權責單位"] = f"內控制度管理單位、{recs[-1]['權責單位']}" if recs[-1]["權責單位"] else "內控制度管理單位"
    elif reg:
        for c in reg["控制點"]:
            if c["狀態"] != "列為控制重點" and c["風險等級"] in ("高", "中"):
                recs.append({"優先": c["風險等級"], "類別": "增訂法規", "對象": f"{c['作業']}：{c['控制點']}",
                             "建議": f"增訂控制重點：{c['檢核方式']}", "系統面": "",
                             "依據": f"應有的管控重點{c['狀態']}（用來防範 {'、'.join(c['異常代碼'])}）",
                             **_five(c["異常代碼"][0] if c["異常代碼"] else "", f"公司的內控規定對這個管控重點{c['狀態']}")})
                recs[-1]["權責單位"] = "內控制度管理單位"
    if rep:
        done = {r["對象"].split()[0] for r in recs}
        rows = []
        for it in rep["各項"]:
            if it["等級"] not in ("高", "中"):
                continue
            for x in it["規則"]:
                if x["代碼"] not in done:
                    rows.append((LEVEL_RANK[x.get("風險等級") or RULES[x["代碼"]]["level"]], -x["筆數"], x["代碼"], x["筆數"], it))
        for lr, _, k, n, it in sorted(rows, key=lambda r: r[:2])[:10]:
            done.add(k)
            recs.append({"優先": "高中低"[lr], "類別": "查核與系統改善", "對象": f"{k} {RULES[k]['name']}",
                         "建議": RULES[k]["advice"], "系統面": fix.get(k, ""), "白話": RULES[k]["plain"],
                         "依據": f"{it['名稱']}：{n} 筆異常（項目風險分數 {it['分數']}）",
                         **_five(k, f"{it['名稱']}找到 {n} 筆「{RULES[k]['name']}」：{RULES[k]['plain']}")})
    if reg:
        for v in reg["模糊條文"][:5]:
            recs.append({"優先": "低", "類別": "修訂條文", "對象": f"{v['作業']}：「{v['用語']}」", "建議": v["建議"],
                         "系統面": "", "依據": v["條文"], "現況": f"條文寫得不明確：{v['條文']}", "準則": "規定應寫明具體的數字、期限或負責的人",
                         "原因": "撰寫時沒有訂出具體數值、期限或由哪一級負責", "影響": "承辦人員可以自己解釋，每個人做法不一致",
                         "受查單位回應": "", "異常代碼": "", "權責單位": "內控制度管理單位"})
    recs.sort(key=lambda r: LEVEL_RANK[r["優先"]])
    return recs


def _summary(mode, rep, reg, cross, period):
    out = []
    if reg:
        m = reg["指標"]
        out.append(f"上傳的 {m['法規份數']} 份內控規定（公司自己訂的作業規則），寫到了採購付款流程應有管控重點（標準控制點）的 {m['涵蓋率'] * 100:.1f}%；"
                   f"完全沒寫到的有 {m['缺漏']} 個、只在說明中順帶提到的有 {m['僅提及']} 個，另有 {m['模糊條文']} 條寫得不夠明確（模糊條文）。"
                   f"規定本身的設計風險分數為 {reg['風險']['分數']} 分（{reg['風險']['等級']}風險）。")
    if rep:
        m = rep["指標"]
        top = sorted((i for i in rep["各項"] if i["項次"]), key=lambda i: -i["分數"])[:3]
        out.append(f"這次檢查了{(' ' + period + ' 的') if period else ''}交易資料，共找到 {m['異常筆數']:,} 筆異常"
                   f"（可能有問題、需要人工確認的交易），涉及金額 {_money(m['涉及金額'])}，牽涉 {m['涉及廠商數']} 家廠商、{m['涉及人員數']} 位員工。"
                   f"風險最高的檢查項目是 " + "、".join(f"{i['名稱']}（{i['分數']} 分）" for i in top) + "（滿分 100 分，分數越高越需要注意）。")
        if rep["高風險廠商"]:
            v = rep["高風險廠商"][:3]
            out.append("最常出現在異常中的廠商是" + "、".join(f"{x['廠商名稱']}（{x['筆數']} 筆）" for x in v) + "，建議優先查核。")
    if cross:
        d = [x for x in cross if x["分類"].startswith("設計缺失")]
        if d:
            out.append(f"把公司規定和實際資料對照後，有 {len(d)} 種異常屬於「設計缺失」：規定沒寫或寫得不完整，而且實際已經發生，"
                       + "、".join(f"{x['異常代碼']} {x['異常類型']}" for x in d) + "，應優先補上相關規定。")
    return out


LIMITS = [
    "本系統用固定的檢查規則與統計方法模擬 AI 判讀，沒有使用大型語言模型（如 ChatGPT）。",
    "我們另外用一份沒有放入任何異常的同規模資料（5,000 張採購單）測試，系統仍標出 7 筆（正常交易剛好符合規則條件，也就是「誤報」）；"
    "實際使用時會誤報多少，要先用公司資料試行後再調整門檻。",
    "目前只用系統內建的範例資料確認規則抓得到異常；範例中的異常是設計者安排的，不能代表真實資料會漏掉多少（漏報）或多抓多少（誤報）。"
    "正式使用前，應拿公司實際資料，和人工查核的結果同時比對一段時間（平行測試），確認各規則的效果後再調整門檻。",
    "是否為上班日，依行政院人事行政總處公布的「政府行政機關辦公日曆表」判斷，再加上稽核設定中公司自訂的休假日與補班日；日曆沒有涵蓋的年度只看週末。",
    "Benford 首位數字分析（檢查金額開頭數字的分布是否自然）與離群分數（和多數交易差很多的程度）只是不依規則的探索線索，不計入風險分數。",
    "報告中的銀行帳號、電話與地址門牌已部分遮蔽。",
    "系統標出的異常只是預警；要由稽核人員調閱原始單據確認後，才能認定真的有缺失。",
    "「權責單位」是依各規則所屬作業，預設應負責的單位（公司規定原文沒有逐條寫明），屬於展示用的預設值，正式使用應依公司組織調整；"
    "「負責人」是稽核人員在「異常處理」中填寫的負責人。",
    "法規分析是用文字比對來判斷規定裡有沒有寫到某個管控重點，不是真正理解文意；格式和範本差異很大的規定可能判斷錯誤，請參考所附的依據原文。",
    "風險分數、供應商信用評分與數位雙生模擬（模擬改規定後的效果）的權重與假設是展示用設定，正式使用前應依公司實際情況調整。",
    "範例資料中的公司、人員與金額全部是虛構的。",
    "異常處理狀態、工作底稿簽核、抽樣紀錄、ERP 控制總數與匯出紀錄：本機完整版存在伺服器上（誤報核准與簽核覆核須由不同人負責，由伺服器檢查）；"
    "網頁版存在使用者自己的瀏覽器，換電腦或清除網站資料就會消失。",
]
# 資訊一般控制（ITGC）的查核範圍聲明
ITGC_SCOPE = ("已查：誰能使用系統（存取控制）：離職人員帳號是否停用、是否多人共用帳號、一個帳號是否權限過大、長期沒用的帳號。"
              "沒有查：系統程式修改的管理、電腦日常作業（備份、自動批次作業）、系統管理帳號實際做了什麼，需另外取得系統紀錄（日誌）查核。")


def _show(v):
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, (int, float)):
        return f"{v:,.0f}" if abs(v) >= 1000 else f"{v:g}"
    if isinstance(v, list):
        return "、".join(map(str, v)) or "（無）"
    if isinstance(v, dict):
        return "；".join(f"{k}：" + ("、".join(f"{kk} {_show(vv)}" for kk, vv in d.items()) if isinstance(d, dict) else _show(d))
                        for k, d in v.items()) or "（無）"
    return str(v)


def changed_settings(cfg):
    """與預設值不同的稽核設定，供報告列出。"""
    return [{"項目": k, "本次": _show(v), "預設": _show(DEFAULTS[k])} for k, v in cfg.items() if v != DEFAULTS[k]]


def _scope(session, period, nos=None):
    files = [{"檔名": f["檔名"], "作為": f.get("作為") or f.get("報表") or "—", "筆數": f.get("資料筆數"),
              "狀態": f.get("狀態"), "SHA256": f.get("SHA256")} for f in session.files
             if f.get("狀態") != "標註答案"]  # 異常標註答案只供開發核對，不是稽核證據（2026-11-25）
    regs = [{"檔名": r["檔名"], "作業": r["作業"], "SHA256": r.get("SHA256")} for r in session.regulations]
    done = sorted(nos) if nos is not None else sorted(n for n in session.results if n not in (11, 12))
    return {"查核期間": period, "查核範圍": {1: "內控法規設計", 2: "報表交易資料", 3: "內控法規設計與報表交易資料"}[session.mode],
            "執行項目": done, "報表檔案": files, "法規檔案": regs, "資料指紋": session.fingerprint(), "系統版本": VERSION, "規則集": ruleset_text(),
            "資訊一般控制範圍": ITGC_SCOPE if 13 in done else "沒有執行第 13 項；這次不檢查資訊系統的管控（資訊一般控制）。"}


def build_report(session, items=None):
    """items：可列入報告的項次（職位可檢視的項目；None＝全部）。報告只涵蓋其中已執行的項目（2026-11-25）。"""
    mode = session.mode
    allowed = set(PARTS) if items is None else {int(n) for n in items} & set(PARTS)
    if 12 in session.results and set(PARTS) <= allowed:
        nos = sorted(n for n in PARTS if n in session.results)
    else:
        nos = sorted(n for n in PARTS if n in allowed and n in session.results)
    reg = session.analyze_regulations() if mode in (1, 3) and session.regulations else None
    rep = _report_part(session, nos, allowed) if mode in (2, 3) and session.tables and nos else None
    cross = reg.get("交叉比對") if reg else None
    if cross is not None:
        cross = [x for x in cross if x.get("項次") in nos] if rep else None
    period = _period(session.tables)
    scores = [x["風險"]["分數"] for x in (reg, rep) if x]
    overall = max(scores) if scores else 0.0
    return {
        "標題": "AI 智慧內控稽核員　內控建議報告",
        "模式": mode, "模式名稱": {1: "內控法規設計分析", 2: "內部報表風險分析", 3: "法規＋報表綜合分析"}[mode],
        "產生時間": datetime.now().strftime("%Y/%m/%d %H:%M"),
        "資料": {"報表檔數": sum(f.get("狀態") == "可使用" for f in session.files), "標準表": sorted(session.tables),
               "資料期間": period, "法規份數": len(session.regulations),
               "採購單數": int(session.tables["採購單"]["採購單號"].nunique()) if "採購單" in session.tables else None},
        "總評": {"分數": overall, "等級": _level(overall),
               "設計風險": reg["風險"] if reg else None, "報表風險": rep["風險"] if rep else None},
        "摘要": _summary(mode, rep, reg, cross, period),
        "法規": {k: reg[k] for k in ("指標", "風險", "各作業", "制度要素", "模糊條文", "參數")} | {
            "缺漏": [c for c in reg["控制點"] if c["狀態"] != "列為控制重點"]} if reg else None,
        "交叉": cross,
        "報表": rep,
        "建議": _recommendations(rep, reg, cross, session.cfg),
        "設定": changed_settings(session.cfg),
        "限制": LIMITS + ([f"重大性門檻 {session.cfg['重大性門檻']:,.0f} 元（金額太小、影響不大的異常先不列入重點）：金額低於門檻的異常仍列在各項明細並標示「未達重大性」，"
                          "但不計入風險分數、異常筆數、涉及金額與本報告的重點發現；沒有金額的異常（例如供應商關聯）不受影響。"]
                         if session.cfg["重大性門檻"] else []),
        "章節說明": SECTION_NOTE, "名詞解釋": [{"名詞": k, "說明": v} for k, v in GLOSSARY],
        "項目名稱": {it["no"]: it["name"] for it in ITEMS},
        "範圍": _scope(session, period, nos),
        "報告項目": nos, "全部項目": set(PARTS) <= set(nos),
    }
