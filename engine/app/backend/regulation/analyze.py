"""模式 1、3：內控法規設計分析。

1. 控制點涵蓋：以 baseline.json 的標準控制點（由範例內控規則解析）逐一比對上傳法規。
   比對方式為「控制點名稱的二字詞，有多少比例出現在法規某一段文字中」：
   - 列為控制重點：法規「控制重點」表格中有相符的控制點（重疊率 ≥ 0.75）
   - 僅於說明提及：表格中沒有，但流程或說明文字提到（重疊率 ≥ 0.6），未訂檢核方式
   - 缺漏：都找不到
2. 制度要素：核決權限、職能分工、例外管理等是否有規定。
3. 模糊條文：「適當」「必要時」「過高」等未訂明確標準的用語。
4. 模式 3 另依報表偵測結果，把每種異常分成設計缺失、執行缺失、潛在風險、控制有效四類。
這是展示版的文字比對，不是語意理解；判斷依據（相符的原文）一併列出，供人工確認。
"""
import json
import re
from collections import defaultdict
from pathlib import Path

from guardian.meta import RULES
from items import ITEMS, OTHER_CODES

BASELINE = json.loads((Path(__file__).with_name("baseline.json")).read_text(encoding="utf-8"))
COVER, MENTION = 0.75, 0.6
# 「僅提及」另要求原文與檢核方式內容也有部分重疊：控制點名稱很短時（如「付款條件一致」），
# 只靠名稱比對容易被不相干的句子（「依付款條件計算付款日」）誤判為有提及
MENTION_CHECK = 0.25
WEIGHT = {"高": 3, "中": 2, "低": 1}
# 依稽核設定新增的規則 → 借用其控制點的原有規則
SETTING_RULES = {"R04b": "R04", "R18": "R05a"}
ITEM_OF = {c: it["no"] for it in ITEMS for c in it["codes"]} | {c: 0 for c in OTHER_CODES}

ELEMENTS = [
    ("核決權限表", r"核決權限", "訂定核決權限表，依金額區分各層級主管的核准權限。"),
    ("不相容職務分工", r"不相容|職能分工|不得由同一人|不得為同一人|不得為採購人員", "列出不得由同一人兼任的職務（請購、採購、驗收、付款等）。"),
    ("例外管理", r"例外管理|事後.{0,8}補正", "規定無法依程序辦理時的事後補正與核准方式。"),
    ("法令依據", r"法令依據", "於各作業載明所依據的法令與公司辦法。"),
    ("定期稽核", r"定期.{0,6}(稽核|查核)|每(季|年).{0,10}(稽核|查核)", "規定稽核單位查核的頻率與範圍。"),
    ("缺失追蹤改善", r"追蹤.{0,10}改善|限期改善", "規定缺失的改善期限與追蹤方式。"),
]

# 制度要素細項（2026-11-19）：為什麼重要、搜尋的關鍵字
ELEMENT_INFO = {
    "核決權限表": ("各層級主管能核准多少金額，是判斷越權核准、拆單的基準；沒有核決權限表，就無法認定誰有權核准。",
              "「核決權限」"),
    "不相容職務分工": ("同一人不能同時負責請購、採購、驗收、付款等相互牽制的工作，否則一人即可完成整筆交易而無人察覺。",
                "「不相容」「職能分工」「不得由同一人」「不得為同一人」「不得為採購人員」"),
    "例外管理": ("急件、系統故障等無法依程序辦理的情形一定會發生；沒有規定事後補正與核准方式，例外就會變成常態。",
             "「例外管理」，或「事後」與「補正」相距 8 字以內"),
    "法令依據": ("載明依據的法令與公司辦法，制度修訂時才知道要對照哪些規定，也是內控聲明書的基礎。", "「法令依據」"),
    "定期稽核": ("規定稽核單位多久查核一次、查哪些範圍，才能確保控制持續有效（公開發行公司建立內部控制制度處理準則第 13 條要求訂定年度稽核計畫）。",
             "「定期」後 6 字內有「稽核／查核」，或「每季／每年」後 10 字內有「稽核／查核」"),
    "缺失追蹤改善": ("查核發現缺失後，要訂出改善期限並追蹤到完成，否則同樣的缺失會一再發生（處理準則第 14 條要求追蹤改善）。",
                "「追蹤」後 10 字內有「改善」，或「限期改善」"),
}
# 模糊用語的改寫範例
VAGUE_EXAMPLE = {
    r"適當": "「應經適當層級核准」→「金額逾 10 萬元者，應經採購經理核准」",
    r"必要時": "「必要時得要求廠商提供擔保」→「預付金額逾 30 萬元者，應要求廠商提供履約保證」",
    r"視情況|酌情": "「視情況決定是否重新詢價」→「報價廠商少於三家或價差逾 20% 時，應重新詢價」",
    r"原則上|為原則": "「原則上應三家比價」→「應三家比價；未達三家者，應敘明理由並經採購經理核准」",
    r"過高|偏高|較大|小額|大額|鉅額": "「價格過高者應議價」→「單價高於標準進價 10% 以上者應議價」",
    r"相關(人員|主管|單位)|權責主管": "「交由相關人員處理」→「交由財務課長處理」",
    r"儘速|盡速|及時|即時": "「應儘速通知」→「應於 2 個營業日內通知」",
}

VAGUE = [
    (r"適當", "「適當」沒有判斷標準，建議訂出具體數值或比例。"),
    (r"必要時", "沒有說明哪些情形屬於「必要」，建議列舉觸發條件或金額門檻。"),
    (r"視情況|酌情", "由經辦人自行判斷，建議改為明確條件。"),
    (r"原則上|為原則", "只訂原則、未訂例外的核准方式，建議補充例外時由誰核准。"),
    (r"過高|偏高|較大|小額|大額|鉅額", "未訂金額或比例門檻，建議改為具體數字（例如「逾 1 萬元」）。"),
    (r"相關(人員|主管|單位)|權責主管", "未指定由哪一層級負責，建議寫明職稱。"),
    (r"儘速|盡速|及時|即時", "未訂期限，建議改為「幾個營業日內」。"),
]


def _norm(s):
    return re.sub(r"[\s|｜`、，。；：:（）()「」『』\-—→＋+／/*#>]", "", s)


def _plain(s):
    """顯示用：去除 Markdown 標記，表格列改以「；」分隔。"""
    s = re.sub(r"^\s*[-*]\s+", "", s.strip())
    s = re.sub(r"#+\s*|\*\*|`", "", s)
    s = re.sub(r"\s*\|\s*", "；", s.strip().strip("|").strip())
    return re.sub(r"\s+", " ", s).strip("；")


def _bigrams(s):
    s = _norm(s)
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _units(regs):
    """把法規切成可比對的文字單位：控制重點表格列，以及其他各行文字。"""
    ctrl, text = [], []
    for r in regs:
        for p in r["控制點"]:
            ctrl.append({"檔名": r["檔名"], "作業": r["作業"], "文字": f"{p['控制點']}：{p['檢核方式']}",
                         "bi": _bigrams(p["控制點"]) | _bigrams(p["檢核方式"])})
        body = [v for k, v in r["章節"].items() if "控制重點" not in k] if r["章節"] else [r["全文"]]
        for block in body:
            for ln in block.splitlines():
                ln = ln.strip()
                if len(_norm(ln)) >= 4 and not set(ln) <= set("-|: "):
                    text.append({"檔名": r["檔名"], "作業": r["作業"], "文字": ln, "bi": _bigrams(ln)})
    return ctrl, text


def _best(name_bi, units, check_bi=None):
    """名稱二字詞重疊率最高的單位；給 check_bi 時，只考慮與檢核方式重疊率達 MENTION_CHECK 的單位。"""
    best, hit = 0.0, None
    for u in units:
        if check_bi and len(check_bi & u["bi"]) / len(check_bi) < MENTION_CHECK:
            continue
        s = len(name_bi & u["bi"]) / len(name_bi)
        if s > best:
            best, hit = s, u
    return best, hit


def _level(codes):
    lv = [RULES[c]["level"] for c in codes if c in RULES]
    return max(lv, key=lambda x: WEIGHT[x]) if lv else "低"


def coverage(regs):
    ctrl, text = _units(regs)
    out = []
    for bp in BASELINE:
        nb = _bigrams(bp["控制點"])
        sc, hc = _best(nb, ctrl)
        st, ht = _best(nb, text, _bigrams(bp["檢核方式"]))
        if sc >= COVER:
            status, hit, score = "列為控制重點", hc, sc
        elif st >= MENTION:
            status, hit, score = "僅於說明提及", ht, st
        else:
            status, hit, score = "缺漏", None, max(sc, st)
        sn, hn = _best(nb, text)  # 不限檢核方式的最相近說明文字（缺漏時供參考）
        near = lambda u, s: {"檔名": u["檔名"], "作業": u["作業"], "文字": _plain(u["文字"])[:200], "相似度": round(s, 2)} if u else None
        out.append({"作業": bp["作業"], "控制點": bp["控制點"], "檢核方式": bp["檢核方式"], "異常代碼": bp["異常代碼"],
                    "風險等級": _level(bp["異常代碼"]), "影響項目": sorted({ITEM_OF[c] for c in bp["異常代碼"] if c in ITEM_OF}),
                    "狀態": status, "相似度": round(score, 2),
                    "依據": {"檔名": hit["檔名"], "文字": _plain(hit["文字"])[:160]} if hit else None,
                    # 細項（2026-11-19）：比對過程、最相近的原文、範本條文、防範的異常
                    "比對": {"表格": near(hc, sc), "說明": near(ht, st), "說明不限檢核": near(hn, sn) if status == "缺漏" else None,
                           "門檻": {"列為控制重點": COVER, "僅於說明提及": MENTION, "檢核方式重疊": MENTION_CHECK}},
                    "範本條文": bp.get("範本條文", ""), "範本檔名": bp.get("範本檔名", ""),
                    "防範異常": [{"代碼": c, "名稱": RULES[c]["name"], "風險等級": RULES[c]["level"], "項次": ITEM_OF.get(c)}
                             for c in bp["異常代碼"] if c in RULES]})
    return out


def _view(text, i):
    from .parse import line_view
    v = line_view(text, i)
    return {**v, "文字": v["文字"][:200]}


def elements(regs):
    out = []
    for name, pat, advice in ELEMENTS:
        hits = [(r, i, ln) for r in regs for i, ln in enumerate(r["全文"].splitlines()) if re.search(pat, ln)]  # 以「行」為單位找依據
        hit = hits[0] if hits else None
        why, kw = ELEMENT_INFO.get(name, ("", ""))
        out.append({"要素": name, "狀態": "已規定" if hit else "未規定", "建議": advice,
                    "依據": f"{hit[0]['作業']}：{_plain(hit[2])[:100]}" if hit else None,
                    "說明": why, "關鍵字": kw, "命中數": len(hits),
                    "依據清單": [{"檔名": r["檔名"], "作業": r["作業"], **_view(r["全文"], i)} for r, i, _ in hits[:10]]})
    return out


def vague(regs):
    out, seen = [], set()
    for r in regs:
        for ln in r["全文"].splitlines():
            s = ln.strip().strip("|").strip()
            # 同一句已有數字（如「小額支出（每筆 1 萬元以下）」）表示已訂明標準，不視為模糊
            bare = re.sub(r"（\d+）|\(\d+\)|R\d{2}[a-z]?|^\s*[-*]?\s*\d+\.", "", s)  # 去除條文編號與異常代碼
            if len(_norm(s)) < 6 or s.startswith("#") or re.search(r"\d", bare):
                continue
            for pat, advice in VAGUE:
                m = re.search(pat, s)
                if m and (r["檔名"], s) not in seen:
                    seen.add((r["檔名"], s))
                    out.append({"檔名": r["檔名"], "作業": r["作業"], "用語": m.group(), "條文": _plain(s)[:160],
                                "建議": advice, "完整條文": _plain(s)[:600],
                                "改寫範例": VAGUE_EXAMPLE.get(pat, "")})
                    break
    return out


def score(cov, elem, vag):
    total = sum(WEIGHT[c["風險等級"]] for c in cov) + 2 * len(elem)
    pen = sum(WEIGHT[c["風險等級"]] * (1 if c["狀態"] == "缺漏" else 0.5 if c["狀態"] == "僅於說明提及" else 0) for c in cov)
    pen += 2 * sum(e["狀態"] == "未規定" for e in elem)
    s = min(100.0, 300 * pen / total + 2 * len(vag)) if total else 0.0
    return round(s, 1)


def cross(cov, findings, skipped, params=None):
    """模式 3：依法規對該異常的規範程度 × 報表是否發生異常，分成四類。

    一種異常可對應多個控制點（例如 R08 有 6 個）。全部列為控制重點才算「完整規範」；
    缺一部分即「部分規範」，此時已發生的異常仍歸為設計缺失，並列出缺少的控制點。
    params（參數擷取結果）：規則依據的門檻「法規未訂明」時，也不算完整規範（2026-11-25，
    例如預付貨款只寫「應適當控制」而未訂比率上限，R14 應為部分規範，與「法規參數」表一致）。
    """
    from .params import USED_BY
    vague_param = defaultdict(list)
    for p in params or []:
        if p["狀態"] == "法規未訂明":
            for code in USED_BY.get(p["參數"], []):
                vague_param[code].append(f"門檻未訂明：{p['說明']}")
    pts = defaultdict(list)
    for c in cov:
        for code in c["異常代碼"]:
            pts[code].append(c)
    counts = findings["異常代碼"].value_counts().to_dict()
    rows = []
    for code, m in RULES.items():
        ps = pts.get(code) or pts.get(SETTING_RULES.get(code), [])
        ok = [p for p in ps if p["狀態"] == "列為控制重點"]
        status = "完整規範" if ps and len(ok) == len(ps) else "部分規範" if ok else "未規範"
        if status == "完整規範" and vague_param.get(code):
            status = "部分規範"
        n = None if code in skipped else int(counts.get(code, 0))
        if code in SETTING_RULES and not n:
            continue  # 依稽核設定新增的規則沒有對應的標準控制點，只在發生異常時列入
        if n is None:
            cat = "無資料"
        elif n and status != "完整規範":
            cat = "設計缺失（規範不足且已發生）"
        elif n:
            cat = "執行缺失（有規範但未落實）"
        elif status != "完整規範":
            cat = "潛在風險（規範不足、尚未發生）"
        else:
            cat = "控制有效"
        lv = m["level"]  # 有單筆指定較高等級時取最高（2026-11-26 第十二輪）
        if n and "風險等級" in findings:
            lv = min([lv, *findings.loc[findings["異常代碼"] == code, "風險等級"].dropna().tolist()], key="高中低".index)
        rng = [k for k in "高中低" if n and "風險等級" in findings
               and k in set(findings.loc[findings["異常代碼"] == code, "風險等級"].dropna())]
        rows.append({"異常代碼": code, "異常類型": m["name"], "風險等級": lv, "等級範圍": rng, "法規狀態": status,
                     "缺少的控制點": [f"{p['作業']}：{p['控制點']}" for p in ps if p["狀態"] != "列為控制重點"]
                     + vague_param.get(code, []),
                     "控制點數": len(ps), "異常筆數": n, "分類": cat, "項次": ITEM_OF.get(code)})
    return rows


def analyze(regs, findings=None, skipped=None, cfg=None):
    from .params import extract
    cov, elem, vag = coverage(regs), elements(regs), vague(regs)
    s = score(cov, elem, vag)
    by_op = defaultdict(lambda: {"列為控制重點": 0, "僅於說明提及": 0, "缺漏": 0})
    for c in cov:
        by_op[c["作業"]][c["狀態"]] += 1
    n = len(cov)
    out = {
        "風險": {"分數": s, "等級": "高" if s >= 70 else "中" if s >= 40 else "低"},
        "指標": {"法規份數": len(regs), "標準控制點": n,
               "涵蓋率": round(sum(c["狀態"] == "列為控制重點" for c in cov) / n, 3) if n else 0,
               "缺漏": sum(c["狀態"] == "缺漏" for c in cov), "僅提及": sum(c["狀態"] == "僅於說明提及" for c in cov),
               "模糊條文": len(vag), "制度要素未規定": sum(e["狀態"] == "未規定" for e in elem)},
        "各作業": [{"作業": k, **v} for k, v in by_op.items()],
        "控制點": cov, "制度要素": elem, "模糊條文": vag, "參數": extract(regs, cfg),
        "評分說明": "設計風險分數＝缺漏與僅提及控制點、未規定的制度要素的加權比例 × 300（控制點依風險高 3、中 2、低 1，僅提及計一半；制度要素每項 2），"
                "加上每條模糊條文 2 分，上限 100（展示用公式）。簡單說：規定漏寫越多、越重要、寫得越不明確，分數越高。",
    }
    if findings is not None:
        out["交叉比對"] = cross(cov, findings, skipped or {}, out["參數"])
    return out
