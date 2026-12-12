"""從內控法規擷取檢測參數，並與系統檢測採用的數值比較。

系統值取自稽核設定（settings.py；cfg 欄位為設定名稱與換算倍數，None 表示不在設定中、固定為 system）；
sim 欄位表示可帶入第 11 項模擬的「目前制度」。
"""
import re

from guardian.meta import RULES
from items import ITEMS, OTHER_CODES
from settings import merge

from .parse import line_view

ITEM_OF = {c: it["no"] for it in ITEMS for c in it["codes"]} | {c: 0 for c in OTHER_CODES}

PARAMS = [
    dict(key="比價門檻", label="三家比價門檻", unit="萬元", cfg=("比價門檻", 1e4), system=10, sim=("比價門檻", 1e4),
         pats=[r"(\d+(?:\.\d+)?)\s*萬元以上須三家", r"是否達\s*(\d+(?:\.\d+)?)\s*萬元", r"(\d+(?:\.\d+)?)\s*萬元以上.{0,20}三家"]),
    dict(key="課長核決上限", label="採購課長核決上限", unit="萬元", cfg=("核決上限", 1e4), system=10, sim=("核決上限", 1e4),
         pats=[r"採購單核准\s*\|\s*(\d+(?:\.\d+)?)\s*萬元以下"]),
    dict(key="核價說明門檻", label="單價高於標準進價須附核價說明", unit="%", cfg=("單價說明門檻", 1), system=10, sim=("單價容忍度", 1),
         pats=[r"高於標準進價\s*(\d+)%\s*以上\s*(?:→|\|)\s*須(?:附|於採購單備註)核價說明"]),
    dict(key="經理核准門檻", label="單價高於標準進價須採購經理以上核准", unit="%", cfg=("單價經理門檻", 1), system=20, sim=None,
         pats=[r"高於標準進價\s*(\d+)%\s*以上\s*→\s*須經採購經理"]),
    dict(key="付款總經理門檻", label="付款超過此金額須總經理核准", unit="萬元", cfg=("付款總經理門檻", 1e4), system=50, sim=None,
         pats=[r"付款單核准\s*\|\s*財務經理：\s*(\d+)\s*萬元以下"]),
    dict(key="預付比率上限", label="預付貨款比率上限", unit="%", cfg=("預付比率上限", 1), system=30, sim=None,
         pats=[r"不超過採購金額\s*(\d+)%", r"訂金比率」逾\s*(\d+)%"]),
    dict(key="零用金上限", label="零用金單筆上限", unit="萬元", cfg=("零用金上限", 1e4), system=1, sim=None,
         pats=[r"零用金支付不得超過\s*(\d+(?:\.\d+)?)\s*萬元", r"單筆「金額」逾\s*(\d+(?:\.\d+)?)\s*萬元"]),
    dict(key="急件定義", label="急件：預交日距採購日幾個營業日內", unit="營業日", cfg=None, system=3, sim=None,
         pats=[r"(\d+)\s*個營業日以內"]),
]


def system_value(p, cfg):
    if not p["cfg"]:
        return p["system"]
    v = cfg[p["cfg"][0]] / p["cfg"][1]
    v = round(v, 4)
    return int(v) if float(v).is_integer() else v


# 各參數影響哪些檢測規則、在稽核設定中的名稱（細項用，2026-11-19）
USED_BY = {"比價門檻": ["R06b"], "課長核決上限": ["R05a", "R06a"], "核價說明門檻": ["R04"], "經理核准門檻": ["R04"],
           "付款總經理門檻": ["R12"], "預付比率上限": ["R14"], "零用金上限": ["R15"], "急件定義": ["R06b"]}


def extract(regs, cfg=None):
    cfg = cfg or merge()[0]
    out = []
    for p in PARAMS:
        val, ev, src = None, None, None
        for pat in p["pats"]:
            for r in regs:
                m = re.search(pat, r["全文"])
                if m:
                    val = float(m.group(1))
                    val = int(val) if val.is_integer() else val
                    full = r["全文"]
                    ev = full[max(0, m.start() - 10): m.end() + 15].replace("\n", " ").strip()
                    lv = line_view(full, full.count("\n", 0, m.start()))
                    src = {"檔名": r["檔名"], "作業": r["作業"], "原文": lv["文字"][:300], "表格": lv.get("表格")}
                    break
            if val is not None:
                break
        sv = system_value(p, cfg)
        status = "法規未訂明" if val is None else "一致" if val == sv else "不一致"
        out.append({"參數": p["key"], "說明": p["label"], "單位": p["unit"], "法規值": val, "系統值": sv,
                    "狀態": status, "依據": ev, "來源": src, "設定項目": p["cfg"][0] if p["cfg"] else None,
                    "預設值": p["system"], "可帶入模擬": bool(p["sim"]),
                    "使用規則": [{"代碼": c, "名稱": RULES[c]["name"], "項次": ITEM_OF.get(c)} for c in USED_BY.get(p["key"], [])],
                    "搜尋樣式": len(p["pats"])})
    return out


def sim_current(params):
    """擷取到的參數轉成第 11 項模擬的「目前制度」；未擷取到者不覆寫。"""
    by = {p["參數"]: p for p in params}
    cur = {}
    for p in PARAMS:
        v = by.get(p["key"], {}).get("法規值")
        if p["sim"] and v is not None:
            cur[p["sim"][0]] = v * p["sim"][1]
    return cur
