"""資料完整性核對：分析前先確認資料是否完整，否則後續結論都不可靠。

每張標準表計算：筆數、單據張數、金額合計、日期起訖、重號（同一單號＋序號出現兩次以上）、
斷號（單號格式為「單別-年月流水號」時，同一單別同一月份流水號中缺少的號碼）、
遺漏值（關鍵欄位空白的筆數，見 KEY_FIELDS）、逐日筆數（供瀏覽器端和稽核人員設定的查核期間比對，2026-12-10）。
稽核人員可在網頁輸入 ERP 帳上的控制總數（筆數、金額）比對差異（比對在瀏覽器端進行）。
"""
import re
from collections import defaultdict

import pandas as pd

# 標準表 → (單號欄, 唯一鍵的其他欄位, 金額欄或 None, 日期欄)；單號欄為參照他表的單號時不檢查斷號（見 NO_GAP）
SPEC = {
    "請購單": ("請購單號", ["序號"], None, "請購日期"),
    "採購單": ("採購單號", ["序號"], "採購金額", "採購日期"),
    "進貨驗收單": ("驗收/退貨單號", ["序號"], "原幣未稅金額", "驗收/退貨日"),
    "應付憑單": ("憑單單號", ["憑證號碼"], "本幣應付總計", "憑單日期"),
    "付款單": ("付款單號", ["借/貸"], "本幣金額", "付款日期"),
    "退貨單": ("退貨單號", ["序號"], "原幣合計", "退貨日期"),
    "採購變更單": ("採購單號", ["變更版次", "序號"], None, "變更日期"),
    "零用金明細": ("零用金單號", [], "金額", "支付日期"),
    "詢價報價紀錄": ("詢價單號", ["廠商代號", "品號"], None, "詢價日期"),  # 含落標廠商的報價，加總沒有意義（2026-11-25）
    "採購合約": ("合約編號", [], "合約金額上限", "生效日"),
    "供應廠商資料": ("廠商代號", [], None, None),
    "員工資料": ("員工代號", [], None, None),
    "品號資料": ("品號", [], None, None),
    "ERP使用者帳號權限": ("使用者帳號", [], None, None),
}
NO_GAP = {"採購變更單"}
# 遺漏值只看「每筆都應該有值」的關鍵欄位（單號、日期、對象、數量、金額）；備註、急件、停用日期等本來就可以空白，
# 採購單的請購單號空白是 R05d 要抓的異常，也不列在這裡（2026-12-10）
KEY_FIELDS = {
    "請購單": ["請購單號", "請購日期", "請購人員", "品號", "請購數量"],
    "採購單": ["採購單號", "採購日期", "廠商代號", "採購人員", "品號", "採購數量", "採購單價", "採購金額"],
    "進貨驗收單": ["驗收/退貨單號", "驗收/退貨日", "採購單號", "驗收數量", "單價"],
    "應付憑單": ["憑單單號", "憑單日期", "原幣未稅金額"],
    "付款單": ["付款單號", "付款日期", "廠商代號", "本幣金額"],
    "退貨單": ["退貨單號", "退貨日期", "廠商代號"],
    "採購變更單": ["採購單號"],
    "零用金明細": ["零用金單號", "支付日期", "受款人", "金額"],
    "詢價報價紀錄": ["詢價單號", "廠商代號"],
    "採購合約": ["合約編號", "廠商代號", "生效日", "到期日"],
    "供應廠商資料": ["廠商代號", "公司全名", "負責人"],
    "員工資料": ["員工代號", "姓名"],
    "品號資料": ["品號"],
    "ERP使用者帳號權限": ["使用者帳號", "帳號狀態"],  # 員工代號空白是 R20（共用或系統帳號）要抓的異常
}
NO_PAT = re.compile(r"^([A-Z]\d{3})-(\d{6})(\d{4})$")
MAX_LIST = 10
# 付款單金額只加總借方（沖帳）列，避免借貸重複計算
DEBIT_ONLY = {"付款單"}


def _gaps(nos):
    """單號格式為 A331-2025010001（單別-年月-四碼流水號）時，找出各單別各月流水號的缺號與流水號總數。"""
    seq = defaultdict(set)
    for no in nos:
        m = NO_PAT.match(str(no))
        if m:
            seq[(m.group(1), m.group(2))].add(int(m.group(3)))
    missing = []
    for (kind, ym), s in sorted(seq.items()):
        missing += [f"{kind}-{ym}{n:04d}" for n in range(1, max(s) + 1) if n not in s]
    return seq, missing


def check(tables):
    rows = []
    for name, df in tables.items():
        spec = SPEC.get(name)
        if not spec:
            rows.append({"資料表": name, "筆數": len(df)})
            continue
        no_col, line_cols, amt_col, date_col = spec
        r = {"資料表": name, "筆數": int(len(df))}
        if no_col in df:
            nos = df[no_col].astype(str)
            r["單據數"] = int(nos.nunique())
            key = [no_col] + [c for c in line_cols if c in df]
            dup = df[df.duplicated(key, keep=False)]
            r["重號"] = int(dup.drop_duplicates(key).shape[0])
            r["重號例"] = sorted(set(dup[no_col].astype(str)))[:MAX_LIST]
            seq, missing = _gaps(nos.unique()) if name not in NO_GAP else ({}, [])
            if seq:
                r["斷號"] = len(missing)
                r["斷號例"] = missing[:MAX_LIST]
        if amt_col and amt_col in df:
            amt = pd.to_numeric(df[amt_col], errors="coerce")
            if name in DEBIT_ONLY and "借/貸" in df:
                amt = amt[df["借/貸"] == "借"]
            r["金額欄"] = amt_col + ("（借方）" if name in DEBIT_ONLY else "")
            r["金額合計"] = float(amt.fillna(0).sum())
            r["金額無法辨識"] = int(amt.isna().sum())
        if date_col and date_col in df:
            d = pd.to_datetime(df[date_col], format="%Y/%m/%d", errors="coerce")
            r["日期起"] = d.min().strftime("%Y/%m/%d") if d.notna().any() else None
            r["日期迄"] = d.max().strftime("%Y/%m/%d") if d.notna().any() else None
            r["日期無法辨識"] = int(d.isna().sum())
            r["日期欄"] = date_col
            r["逐日筆數"] = {k.strftime("%Y/%m/%d"): int(v) for k, v in d.dropna().value_counts().sort_index().items()}
        blank = {}
        for c in KEY_FIELDS.get(name, []):
            if c in df:
                n = int((df[c].isna() | (df[c].astype(str).str.strip().isin(["", "nan", "NaN", "None"]))).sum())
                if n:
                    blank[c] = n
        r["遺漏值"] = blank
        issues = []
        if r.get("重號"):
            issues.append(f"重號 {r['重號']} 組")
        if r.get("斷號"):
            issues.append(f"斷號 {r['斷號']} 個")
        if blank:
            issues.append("關鍵欄位空白 " + "、".join(f"{c} {n} 筆" for c, n in blank.items()))
        if r.get("金額無法辨識"):
            issues.append(f"金額空白或非數字 {r['金額無法辨識']} 筆")
        if r.get("日期無法辨識"):
            issues.append(f"日期空白或格式不符 {r['日期無法辨識']} 筆")
        r["結果"] = "；".join(issues) if issues else "未發現問題"
        rows.append(r)
    order = list(SPEC)
    rows.sort(key=lambda x: order.index(x["資料表"]) if x["資料表"] in order else 99)
    return rows
