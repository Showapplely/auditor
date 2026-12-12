"""內建 AI 檢查項目（第 1–12 項，以及 2026-11-17 新增的第 13 項資訊系統帳號權限稽核），以及各項使用的異常規則。

規則代碼與所需資料表定義於 guardian/meta.py 的 RULES。第 11、12 項不直接檢核資料，
而是使用第 1–10 項的結果，因此 codes 為空、depends 標示所依賴的項目。
"""
from guardian.meta import RULES, missing_tables

ITEMS = [
    dict(no=1, name="AI 採購必要性審查", desc="判斷請購是否重複申請、倉庫存貨是否其實還夠", codes=["R01a", "R01b", "R05d"]),
    dict(no=2, name="AI 供應商關係圖譜", desc="找出供應商與員工、或供應商彼此之間的可疑關係（例如同一負責人、同一個收款帳戶）", codes=["R02a", "R02b"]),
    dict(no=3, name="AI 圍標與異常報價分析", desc="檢查同一次比價中，報價的廠商彼此是否有關係（陪標：假裝競爭、其實串通）", codes=["R03"]),
    dict(no=4, name="AI 採購價格合理性評估", desc="把採購價格和公司平常的進價（標準進價）、市場行情比較，找出買貴或價格異常的交易", codes=["R04", "R04b", "R30"]),
    dict(no=5, name="AI 採購契約風險審查", desc="檢查合約是否過期或超過金額上限、有沒有罰則與保固，以及先付款（預付款）是否過多", codes=["R16", "R14"]),
    dict(no=6, name="AI 採購權限動態控管", desc="檢查核准主管的權限夠不夠（越權核准）、有沒有自己核准自己、下單和點收是否由不同人負責（職能分工）",
         codes=["R05a", "R05b", "R05c", "R10", "R12", "R18"]),
    dict(no=7, name="AI 異常採購行為預警", desc="找出把大單拆小單、亂用急件、月底集中採購、假日交易與先交貨後補單等異常行為", codes=["R06a", "R06b", "R06c", "R23", "R27"]),
    dict(no=8, name="AI 智慧驗收與履約稽核", desc="核對採購、驗收、請款與付款資料是否一致，找出重複付款、沒驗收就付款等問題", codes=["R07a", "R07b", "R07c", "R11", "R24", "R25", "R29"]),
    dict(no=9, name="AI 供應商風險信用評分", desc="依交貨、品質、異常與合約履行紀錄，評估每家供應商的風險", codes=["R09", "R26", "R28"]),
    dict(no=10, name="AI 採購碳足跡與 ESG 風險", desc="把環保、勞工與社會責任（ESG）要求納入供應商評估", codes=["R17"]),
    dict(no=11, name="AI 內控數位雙生模擬", desc="模擬調整採購規定（例如核准門檻）後，風險與成本會怎麼變化", codes=[], depends=list(range(1, 11)),
         needs=["採購單"]),
    dict(no=12, name="AI 自主稽核代理人", desc="一次執行全部檢查、整理所有警示，並提出改善建議", codes=[],
         depends=[*range(1, 12), 13]),
    dict(no=13, name="AI 資訊系統帳號權限稽核", desc="檢查公司系統（ERP）帳號：離職沒停用、多人共用、一人權限過大、長期沒用的帳號",
         codes=["R19", "R20", "R21", "R22"]),
]
# 不屬於 12 項、歸入「其他」的付款控管規則
OTHER_CODES = ["R08", "R13", "R15"]


def tables_for(codes):
    return sorted({t for c in codes for t in RULES[c]["tables"] + RULES[c].get("any_of", [])})


def coverage(available):
    """依目前可用的資料表，回傳每一項的可執行狀態。

    available：可作為標準表使用的名稱集合。
    每項回傳：可執行的規則、因缺表略過的規則及缺少的資料表。
    """
    out, runnable = [], set()
    for it in ITEMS + [dict(no=0, name="其他（付款控管）", desc="廠商收款帳戶變更、支票、零用金（小額現金）", codes=OTHER_CODES)]:
        ok = [c for c in it["codes"] if not missing_tables(c, available)]
        skip = {c: missing_tables(c, available) for c in it["codes"] if c not in ok}
        if it.get("depends"):
            need = set(it.get("needs", []))  # 第 11 項模擬另需採購單
            status = "可執行" if runnable & set(it["depends"]) and need <= available else "資料不足"
            skip = {"模擬": sorted(need - available)} if need - available else {}
        elif len(ok) == len(it["codes"]):
            status = "可執行"
        elif ok:
            status = "部分可執行"
        else:
            status = "資料不足"
        if status != "資料不足":
            runnable.add(it["no"])
        out.append({"項次": it["no"], "名稱": it["name"], "狀態": status, "可執行規則": ok, "略過規則": skip})
    return out
